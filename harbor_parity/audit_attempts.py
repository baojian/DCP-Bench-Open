"""Build a public attempt ledger from the original measured trials."""
import argparse
from collections import Counter
from datetime import datetime, timezone
from fractions import Fraction
import hashlib
import json
from pathlib import Path


def read(path):
    return json.loads(path.read_text())


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def finished(phase):
    return bool(phase and phase.get("started_at") and phase.get("finished_at"))


def audit(path):
    run = read(path)
    run_dir = path.parent
    trial_file, = (run_dir / "trials").glob("*/result.json")
    trial = read(trial_file)
    verifier = trial_file.parent / "verifier"
    candidate = trial_file.parent / "artifacts/workspace/model.py"
    arm = run["arm"]
    assert run["mode"] == "live_generation"
    assert finished(trial["environment_setup"]) and finished(trial["agent_setup"]) and finished(trial["agent_execution"])
    assert trial["agent_info"]["name"] == "terminus-2" and trial["agent_info"]["version"] == "2.0.0"
    exception = (trial["exception_info"] or {}).get("exception_type")
    assert exception is None or exception == "AgentTimeoutError"
    assert (exception == "AgentTimeoutError") == (run.get("generation_stop_reason") == "agent_timeout")
    if arm == "harbor":
        assert finished(trial["verifier"]) and trial["verifier_environment_mode"] == "separate"
        assert (verifier / "docker-load.log").read_text().strip() == "Loaded image: dcp-eval/cpmpy_python:v1"
        assert read(verifier / "case.json")["instance_ids"] == run["instance_ids"]
        native_path = verifier / "native-result.json"
        harbor_reward = trial["verifier_result"]["rewards"]["reward"]
        assert trial["reward_valid"] and float((verifier / "reward.txt").read_text()) == harbor_reward
    else:
        assert arm == "native" and trial["verifier_result"] is None
        native_path = run_dir / "native/aggregate.json"
        harbor_reward = None
    native = read(native_path)
    if run["status"] == "no_submission":
        assert not candidate.exists() and run["reason"] == "missing_model" and exception == "AgentTimeoutError"
        assert native["reason"] == "invalid_request" and native["instances_checked"] == 0
        assert native["detail"] == "[Errno 2] No such file or directory: '/workspace/model.py'"
        assert harbor_reward == 0 and native.get("image") is None
    else:
        assert run["status"] == "evaluated" and candidate.is_file()
        assert native["model_hash"] == run["candidate_sha256"] == sha(candidate)
        assert native["reason"] in {"accepted", "no_solution", "invalid_solution", "execution_timeout", "execution_error"}
        assert native["reason"] == run["reason"] and native["accepted"] == run["accepted"]
        assert native["requested"]["instance_ids"] == run["instance_ids"]
        assert native["image"]["id"] == "sha256:e2a8e21ab8dec3f58e0345e0f5419f89f40c5dd55641b83eeef760c3f4aab67a"
        assert arm == "native" or harbor_reward == int(native["accepted"])
    return {
        "run": int(run_dir.parent.parent.name.removeprefix("run-")), "arm": arm, "problem": run["problem"],
        "environment_setup_finished_at": trial["environment_setup"]["finished_at"],
        "agent_setup_finished_at": trial["agent_setup"]["finished_at"],
        "agent_finished_at": trial["agent_execution"]["finished_at"], "agent_exception": exception,
        "candidate_present": candidate.is_file(), "instance_count": len(run["instance_ids"]),
        "separate_verifier_finished_at": trial["verifier"]["finished_at"] if arm == "harbor" else None,
        "solver_archive_load_confirmed": True if arm == "harbor" else None,
        "native_result_reason": native["reason"], "native_instances_passed_before_stop": native["instances_checked"],
        "solver_image_id_confirmed_in_native_result": "image" in native,
        "outcome": run["reason"], "strict_pass": bool(run.get("accepted")), "harbor_reward": harbor_reward,
        "source_run_sha256": sha(path), "trial_result_sha256": sha(trial_file), "native_result_sha256": sha(native_path),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("campaign", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    attempts = [audit(path) for path in sorted(args.campaign.glob("run-?/*/*/run.json"))]
    assert len(attempts) == len({(r["run"], r["arm"], r["problem"]) for r in attempts}) == 72
    comparison = []
    for problem in sorted({r["problem"] for r in attempts}):
        rows = [r for r in attempts if r["problem"] == problem]
        by_arm = {a: [int(r["strict_pass"]) for r in rows if r["arm"] == a] for a in ("native", "harbor")}
        assert all(len(scores) == 3 for scores in by_arm.values())
        comparison.append(dict(problem=problem, primary=rows[0]["instance_count"] > 1, **by_arm))
    diffs = [Fraction(sum(p["native"]) - sum(p["harbor"]), 3)**2 for p in comparison if p["primary"]]
    assert len(diffs) == 11 and sum(diffs) / len(diffs) == Fraction(5, 99)
    report = {
        "audited_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "benchmark": "DCP-Bench-Open v0.3.0", "harbor_revision": "96c86af3bc6d7e92f21fc771d21273be4714c8e9",
        "agent": "terminus-2@2.0.0", "model": "deepseek/deepseek-v4.1-flash-1017",
        "measurement": "Three fixed passes per arm. Smoke attempts are excluded.",
        "timeout_treatment": "Both agent timeouts completed setup. A submitted program was evaluated normally. "
            "The Harbor attempt without a program counted as a failed task and had zero evaluated instances. "
            "The original wrapper recorded invalid_request for the missing file. Execution timeouts retain the strict native verdict.",
        "attempt_counts": dict(Counter(r["arm"] for r in attempts)),
        "outcomes": dict(Counter(r["outcome"] for r in attempts)), "strict_multi_instance_mse": float(sum(diffs)/len(diffs)),
        "per_problem_in_run_order": comparison, "attempts": attempts,
    }
    args.output.write_text(json.dumps(report, indent=2) + "\n")
    print(len(attempts), "audited attempts;", report["outcomes"], "MSE", report["strict_multi_instance_mse"])


if __name__ == "__main__":
    main()
