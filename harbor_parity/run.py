"""Run one independent Terminus 2 attempt and score it on native DCP or Harbor."""
import argparse
from contextlib import nullcontext
from datetime import datetime, timezone
import json
import os
from pathlib import Path, PurePosixPath
import platform
import re
import resource
import shutil
import subprocess
import sys
import time
from urllib.parse import urlsplit
from uuid import uuid4

from parity_replay import replay_endpoint

ROOT = Path(__file__).resolve().parents[1]
from dcp_bench_open.adapter import HARBOR_COMMIT, PACKAGE, UPSTREAM_COMMIT, sha256, write_json

PUBLIC = ("instruction.md", "task.toml", "environment/Dockerfile", "environment/example.json",
          "environment/INPUT.md", "environment/CPMPY_SKILL.md")
SOLVER_IMAGE = "dcp-eval/cpmpy_python:v1"
SOLVER_ID = "sha256:e2a8e21ab8dec3f58e0345e0f5419f89f40c5dd55641b83eeef760c3f4aab67a"
OPENROUTER_BASE = "https://openrouter.ai/api/v1"
OPENROUTER_MODEL = "deepseek/deepseek-v4.1-flash-1017"
OPENROUTER_PROVIDER = "deepinfra/fp8"
OPENROUTER_MAX_PRICE = {"prompt": 0.098, "completion": 0.294, "request": 0}
TOOLS = {"tmux": "/usr/local/bin/tmux", "libevent_core-2.1.so.7": "/usr/lib/x86_64-linux-gnu/libevent_core-2.1.so.7",
         "libutempter.so.0": "/usr/lib/x86_64-linux-gnu/libutempter.so.0"}
INFRA = {"invalid_request", "infrastructure_error", "reference_error", "not_evaluated", "unsupported_capability"}
LIMITS = {"execution_timeout": 60, "reference_timeout": 60, "compilation_timeout": 120,
          "memory_mb": 2048, "cpus": 1}


def now():
    return datetime.now(timezone.utc).isoformat()


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def command_output(*args, cwd=None):
    return subprocess.check_output(args, cwd=cwd, text=True).strip()


def live_endpoint(value):
    url = urlsplit(value)
    if url.scheme != "https" or not url.hostname or url.username or url.password or url.query or url.fragment:
        raise argparse.ArgumentTypeError("Supply a credential-free HTTPS endpoint. Set DCP_MODEL_API_KEY separately.")
    return value


def git_info(path):
    return {"commit": command_output("git", "rev-parse", "HEAD", cwd=path),
            "status": command_output("git", "status", "--porcelain", cwd=path)}


def copy_task(args, out, record):
    """Stage only verified files. The native generation task has no verifier or solution."""
    problem = args.task.name.replace("-", "_")
    if not re.fullmatch(r"[a-z0-9_]+", problem):
        raise ValueError("Expected a generated task directory named for one benchmark problem")
    pins = read_json(PACKAGE / "source-pins.json")
    problem_source = f"dataset/{problem}/{problem}.cpmpy.py"
    if problem_source not in pins:
        raise ValueError(f"Unknown v0.3.0 problem: {problem}")
    checked = {p: h for p, h in pins.items() if p.startswith(("evaluation/", f"dataset/{problem}/", "solvers/cpmpy_python/"))}
    for p, h in checked.items():
        if sha256(args.source_dir / p) != h:
            raise ValueError(f"Native source differs from v0.3.0: {p}")
    sys.path.insert(0, str(args.source_dir))
    from evaluation.reference import available_instances
    from evaluation.results import digest
    src = (args.source_dir / problem_source).read_text(encoding="utf-8-sig")
    rows = read_json(args.source_dir / f"dataset/{problem}/{problem}.json")
    selected = available_instances(src, rows)
    record.update(problem=problem, instance_ids=[i for i, _ in selected],
                  instance_sha256={i: digest(row) for i, row in selected},
                  native_source_sha256=checked)
    target = out / "task" / args.task.name
    with (Path(__file__).with_name("measured-task-files.sha256")).open() as stream:
        expected = {}
        for line in stream:
            digest, relative = line.rstrip("\n").split("  ", 1)
            path = PurePosixPath(relative)
            if path.parts[0] == args.task.name:
                expected[str(PurePosixPath(*path.parts[1:]))] = digest
    if not set(PUBLIC).issubset(expected):
        raise ValueError(f"Missing public task manifest for {problem}")
    for name in PUBLIC if args.arm == "native" else expected:
        source = args.task / name
        if source.is_symlink() or sha256(source) != expected[name]:
            raise ValueError(f"Generated task differs from the verified release: {name}")
        dest = target / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, dest)
        shutil.copymode(source, dest)
    record["public_sha256"] = {p: expected[p] for p in PUBLIC}
    return target


def verify_result(result, selected, record):
    if (result["reason"] in INFRA or result["problem_id"] != record["problem"]
            or result["solver_id"] != "cpmpy_python" or result["requested"]["instance_ids"] != selected
            or result["requested"]["solution_limit"] != 1 or result["requested"]["tolerate_inconclusive"]
            or result["limits"] != LIMITS or result.get("image", {}).get("id") != SOLVER_ID
            or result.get("model_hash") != record["candidate_sha256"]):
        raise RuntimeError(f"Inconsistent native evaluator result: {result['reason']}")
    if any(c["instance_hash"] != record["instance_sha256"][c["id"]] for c in result["instances"]):
        raise RuntimeError("Evaluated instance differs from the tagged native input")
    if [c["id"] for c in result["instances"]] + result["unperformed_instances"] != selected:
        raise RuntimeError("Unexpected native instance ordering or coverage")


def grade_native(args, out, model, record):
    """Preserve the official whole-task verdict and complete any early-stopped diagnostics."""
    ids = record["instance_ids"]
    records = out / "native"
    records.mkdir()
    def evaluate(name, selected):
        command = [str(args.native_python), "-m", "evaluation.check", str(model), "--problem",
                   record["problem"], "--solver", "cpmpy_python", "--instance-ids", *selected]
        record["native_commands"].append(command)
        with (records / f"{name}.json").open("w") as stdout, (records / f"{name}.stderr").open("w") as stderr:
            proc = subprocess.run(command, cwd=args.source_dir, stdout=stdout, stderr=stderr)
        result = read_json(records / f"{name}.json")
        verify_result(result, selected, record)
        if proc.returncode != int(not result["accepted"]):
            raise RuntimeError(f"Unexpected native evaluator exit code for {name}: {proc.returncode}")
        return result

    record["native_commands"] = []
    aggregate = evaluate("aggregate", ids)
    cases = list(aggregate["instances"])
    for i in aggregate["unperformed_instances"]:
        diagnostic = evaluate("instance-" + str(ids.index(i)), [i])
        cases.extend(diagnostic["instances"])
    if [c["id"] for c in cases] != ids:
        raise RuntimeError("Native evaluator did not return the selected instance IDs")
    return aggregate, cases


def agent_timed_out(trial):
    exception = trial.get("exception_info") or {}
    return exception.get("exception_type") == "AgentTimeoutError"


def harbor_verdict(trial, selected, record, *, allow_agent_timeout=False, trial_result=None):
    tr = read_json(trial / "result.json") if trial_result is None else trial_result
    unexpected_error = tr["exception_info"] and not (allow_agent_timeout and agent_timed_out(tr))
    if unexpected_error or not tr["reward_valid"] or tr["verifier_environment_mode"] != "separate":
        raise RuntimeError(f"Harbor verifier error in {trial.name}")
    result = read_json(trial / "verifier/native-result.json")
    verify_result(result, selected, record)
    reward = int(result["accepted"])
    if tr["verifier_result"]["rewards"]["reward"] != reward or float((trial / "verifier/reward.txt").read_text()) != reward:
        raise RuntimeError("Harbor reward differs from its native verdict")
    return result


def regrade_verdict(trial, source_result, selected, record, exit_code):
    fresh = read_json(trial / "result.json")
    origin = fresh["config"]["source_trial"]
    if (origin["action"] != "regrade" or origin["trial_id"] != source_result["id"]
            or fresh["agent_execution"] is not None):
        raise RuntimeError(f"Unexpected source or agent execution in {trial.name}")
    # Harbor carries the source agent exception into a successful verifier-only regrade.
    inherited = (agent_timed_out(source_result) and agent_timed_out(fresh)
                 and fresh["exception_info"]["occurred_at"] == source_result["exception_info"]["occurred_at"])
    if exit_code and not (exit_code == 1 and inherited):
        raise RuntimeError(f"Harbor regrade exited {exit_code} in {trial.name}")
    return harbor_verdict(trial, selected, record, allow_agent_timeout=inherited, trial_result=fresh)


def grade_harbor(task, trial, out, cli, env, record):
    """Regrade only skipped inputs on the stored artifact in real verifier-only trials."""
    ids = record["instance_ids"]
    source_result = read_json(trial / "result.json")
    aggregate = harbor_verdict(trial, ids, record, allow_agent_timeout=True, trial_result=source_result)
    cases = list(aggregate["instances"])
    record["harbor_reward"] = int(aggregate["accepted"])
    record["regrade_commands"] = []
    record["regrade_exit_codes"] = []
    for instance_id in aggregate["unperformed_instances"]:
        directory = out / "diagnostics" / str(ids.index(instance_id))
        diagnostic_task = directory / task.name
        shutil.copytree(task, diagnostic_task)
        case_path = diagnostic_task / "tests/case.json"
        case = read_json(case_path)
        case["instance_ids"] = [instance_id]
        write_json(case_path, case)
        name = f"dcp-regrade-{uuid4().hex[:12]}"
        command = [*cli, "trial", "regrade", str(trial), "-p", str(diagnostic_task),
                   "--trials-dir", str(directory / "trials"), "--trial-name", name]
        record["regrade_commands"].append(command)
        with (directory / "console.log").open("w") as log:
            process = subprocess.run(command, env=env, stdout=log, stderr=subprocess.STDOUT)
        record["regrade_exit_codes"].append(process.returncode)
        result = regrade_verdict(directory / "trials" / name, source_result, [instance_id], record, process.returncode)
        cases.extend(result["instances"])
    return aggregate, cases


def run(args, out, record):
    framework = git_info(args.harbor_root)
    record["framework"] = framework
    if framework["commit"] != HARBOR_COMMIT or framework["status"]:
        raise ValueError(f"Expected the clean pinned Harbor checkout {HARBOR_COMMIT}")
    record["docker_version"] = command_output("docker", "version", "--format", "{{.Server.Version}}")
    record["solver_image"] = command_output("docker", "image", "inspect", SOLVER_IMAGE, "--format", "{{.Id}}")
    if record["solver_image"] != SOLVER_ID:
        raise ValueError("Native solver image identity differs from the verified full run")
    task = copy_task(args, out, record)
    run_name = f"dcp-{args.arm}-{uuid4().hex[:12]}"
    trial = out / "trials" / run_name
    environment = {"type": "docker", "delete": True, "force_build": True}
    if args.terminal_tools:
        environment["mounts"] = []
        record["terminal_tools_sha256"] = {}
        for name, target in TOOLS.items():
            file = args.terminal_tools / name
            record["terminal_tools_sha256"][name] = sha256(file)
            environment["mounts"].append({"type": "bind", "source": str(file), "target": target, "read_only": True})
    env = os.environ.copy()
    key_name = "OPENROUTER_API_KEY" if args.openrouter else "DCP_MODEL_API_KEY"
    extra_body = {"thinking": {"type": "disabled"}}
    if args.openrouter:
        extra_body = {
            "reasoning": {"enabled": False},
            "provider": {
                "order": [OPENROUTER_PROVIDER],
                "allow_fallbacks": False,
                "require_parameters": True,
                "max_price": OPENROUTER_MAX_PRICE,
            },
        }
        record["requested_route"] = {"model": OPENROUTER_MODEL, **extra_body}
    if args.replay_model:
        record.update(fixture_sha256=sha256(args.replay_model), model_api_cost_usd=0)
        endpoint = replay_endpoint(args.replay_model, out / "replay-requests.json", (task / "instruction.md").read_text())
        key_name = "DCP_LOCAL_REPLAY_KEY"
        env.update(DCP_LOCAL_REPLAY_KEY="local-unbilled-fixture", LITELLM_LOCAL_MODEL_COST_MAP="True",
                   NO_PROXY="localhost,127.0.0.1", no_proxy="localhost,127.0.0.1")
    else:
        if not env.get(key_name):
            raise ValueError(f"Missing {key_name}")
        endpoint = nullcontext(args.endpoint)
    with endpoint as base_url:
        config = {"task": {"path": str(task)}, "trial_name": run_name, "trials_dir": str(out / "trials"),
                  "agent": {"name": "terminus-2", "model_name": "openai/" + args.model_id, "base_url": base_url,
                            "model_api_format": "openai_chat_completions", "model_api_key_name": key_name,
                            "override_timeout_sec": 600, "kwargs": {"max_turns": 20, "temperature": 0.2,
                            "record_terminal_session": False, "llm_call_kwargs": {"extra_body": extra_body},
                            "model_info": {"max_input_tokens": 1048576, "max_output_tokens": 393216}}},
                  "environment": environment, "verifier": {"disable": args.arm == "native"}}
        path = out / "trial-config.json"
        write_json(path, config)
        cli = ["uv", "run", "--project", str(args.harbor_root), "--offline", "--no-sync", "harbor"]
        record["agent_command"] = [*cli, "trial", "start", "-c", str(path)]
        record["trial_directory"] = str(trial.relative_to(out))
        write_json(out / "run.json", record)
        with (out / "agent-console.log").open("w") as console:
            result = subprocess.run(record["agent_command"], env=env, stdout=console, stderr=subprocess.STDOUT)
    record["agent_exit_code"] = result.returncode
    return score_saved_trial(args, out, record, task, trial, cli, env)


def score_saved_trial(args, out, record, task, trial, cli, env):
    """Grade the saved candidate, including one captured at the agent time limit."""
    if not (trial / "result.json").is_file():
        raise RuntimeError("Harbor produced no trial record; see agent-console.log")
    tr = read_json(trial / "result.json")
    record["agent_result"] = tr.get("agent_result")
    record["agent_info"] = tr["agent_info"]
    if tr["agent_info"]["name"] != "terminus-2" or tr["agent_info"]["version"] != "2.0.0":
        raise RuntimeError("Unexpected terminal agent version")
    if tr.get("exception_info"):
        record["agent_exception"] = tr.get("exception_info")
    if record["agent_exit_code"] or (tr.get("exception_info") and not agent_timed_out(tr)):
        raise RuntimeError("Agent or trial error; inspect the saved trial record")
    if agent_timed_out(tr):
        record["generation_stop_reason"] = "agent_timeout"
    artifact = trial / "artifacts/workspace/model.py"
    if not artifact.is_file():
        record.update(status="no_submission", reason="missing_model")
        return 1
    if artifact.resolve() != artifact:
        raise RuntimeError("Submission artifact is a symlink")
    model = out / "model.py"
    shutil.copyfile(artifact, model)
    record["candidate_sha256"] = sha256(model)
    if args.replay_model and record["candidate_sha256"] != record["fixture_sha256"]:
        raise RuntimeError("Replayed artifact differs from the saved candidate")
    if args.arm == "native":
        if tr["verifier_result"] is not None:
            raise RuntimeError("Native generation unexpectedly ran a Harbor verifier")
        aggregate, cases = grade_native(args, out, model, record)
    else:
        aggregate, cases = grade_harbor(task, trial, out, cli, env, record)
    if [c["id"] for c in cases] != record["instance_ids"]:
        raise RuntimeError("Incomplete per-instance evidence")
    record.update(status="evaluated", accepted=aggregate["accepted"], reason=aggregate["reason"],
                  instances=[{"id": i["id"], "accepted": i["accepted"], "reason": i["reason"],
                              "instance_hash": i["instance_hash"]} for i in cases],
                  aggregate_unperformed_ids=aggregate["unperformed_instances"], limits=aggregate["limits"],
                  native_reference_runtime=aggregate["reference_runtime"])
    return int(not aggregate["accepted"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--arm", choices=["native", "harbor"], required=True)
    for name in ("task", "source-dir", "harbor-root", "output-dir"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--native-python", type=Path, default=Path(sys.executable))
    parser.add_argument("--terminal-tools", type=Path, help="Optional offline tmux binary and its two runtime libraries")
    parser.add_argument("--model-id", help="Team endpoint's confirmed Chat Completions model ID (default: deepseek-flash)")
    parser.add_argument("--openrouter", action="store_true",
                        help="Use the fixed OpenRouter 1017 model and DeepInfra FP8 route with OPENROUTER_API_KEY. "
                             "Combine with --replay-model for an unbilled loopback test.")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--replay-model", type=Path, help="Use a loopback fixture to write a saved model without inference")
    mode.add_argument("--endpoint", type=live_endpoint,
                      help="Use the agreed live endpoint and DCP_MODEL_API_KEY for a single attempt")
    args = parser.parse_args()
    if args.openrouter:
        if args.endpoint or args.model_id not in (None, OPENROUTER_MODEL):
            parser.error("--openrouter selects its own endpoint and the fixed 1017 model ID")
        args.endpoint = OPENROUTER_BASE
        args.model_id = OPENROUTER_MODEL
    elif args.endpoint or args.replay_model:
        args.model_id = args.model_id or "deepseek-flash"
    else:
        parser.error("select --openrouter, --endpoint, or --replay-model")
    # Keep the explicit virtualenv Python path even when it is a symlink.
    for name, value in vars(args).items():
        if isinstance(value, Path):
            setattr(args, name, value.absolute() if name == "native_python" else value.resolve())
    out = args.output_dir
    out.mkdir(parents=True, exist_ok=False)
    start = time.monotonic()
    record = {"status": "started", "started_at": now(), "command": sys.argv, "host": platform.node(),
              "platform": platform.platform(), "python": sys.version.split()[0], "workspace": git_info(ROOT),
              "driver_sha256": sha256(Path(__file__)), "release": "v0.3.0", "upstream_commit": UPSTREAM_COMMIT,
              "arm": args.arm, "mode": "saved_model_replay" if args.replay_model else "live_generation",
              "seed": None, "slurm_job_id": os.getenv("SLURM_JOB_ID")}
    try:
        return run(args, out, record)
    except Exception as exc:
        record.update(status="error", error=f"{type(exc).__name__}: {exc}")
        print(record["error"], file=sys.stderr)
        return 2
    finally:
        usage = resource.getrusage(resource.RUSAGE_CHILDREN)
        record.update(finished_at=now(), wall_seconds=time.monotonic()-start,
                      child_cpu_seconds=usage.ru_utime+usage.ru_stime,
                      child_maxrss_kib=usage.ru_maxrss / 1024 if sys.platform == "darwin" else usage.ru_maxrss)
        write_json(out / "run.json", record)
        print(out / "run.json", record["status"], record.get("reason", ""))


if __name__ == "__main__":
    sys.exit(main())
