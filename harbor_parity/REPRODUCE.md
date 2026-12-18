# Reproduce the DCP-Bench-Open parity study

The reference comparison uses DCP-Bench-Open v0.3.0, Harbor 0.27.0 and an independent Terminus 2 v2.0.0 session for each problem, arm and repetition. The native arm stages six public files, saves the generated program, and calls the tagged benchmark's `evaluation.check`. The Harbor arm stages the same public files and runs the separate verifier. The driver verifies both arms against the file hashes from the measured 12-task sample. The ten preflight smoke trials are excluded from the scores. [Adapter and measured results](https://github.com/harbor-index/adapters/pull/48)

## Install on Linux/amd64

Use a Linux/amd64 Docker engine with Docker Compose, Python 3.12 and uv. Run from this benchmark fork's `harbor-parity-v0.3.0` branch. Keep generated experiments outside the three checkouts.

```sh
export DCP_RUNNER="$PWD"
export DCP_WORK="$(mktemp -d)"
git clone --branch v0.3.0 --depth 1 https://github.com/DCP-Bench/DCP-Bench-Open.git "$DCP_WORK/benchmark"
export DCP_SOURCE="$DCP_WORK/benchmark"
git clone https://github.com/baojian/adapters.git "$DCP_WORK/adapters"
git -C "$DCP_WORK/adapters" checkout 784edffbc457c88b57b4a26f0744d6713472e38c
export DCP_ADAPTER="$DCP_WORK/adapters/src/dcp-bench-open"
git clone https://github.com/harbor-framework/harbor.git "$DCP_WORK/harbor"
git -C "$DCP_WORK/harbor" checkout 96c86af3bc6d7e92f21fc771d21273be4714c8e9
uv sync --project "$DCP_WORK/harbor" --frozen
uv sync --project "$DCP_ADAPTER" --frozen
uv venv --python 3.12 "$DCP_WORK/native-venv"
uv pip install --python "$DCP_WORK/native-venv/bin/python" -r "$DCP_SOURCE/runner/requirements.txt"
```

Download the measured Docker archives from the benchmark fork. The native evaluator checks the restored solver's configuration digest. The compressed release checksum and the inner solver archive checksum are different quantities.

```sh
export DCP_RELEASE=https://github.com/baojian/DCP-Bench-Open/releases/download/harbor-runtime-v0.3.0-1
for file in SHA256SUMS solver.docker.tar.gz verifier.docker.tar.gz; do
  curl --fail --location "$DCP_RELEASE/$file" --output "$DCP_WORK/$file" || exit 1
done
(cd "$DCP_WORK" && grep -E '  (solver|verifier)\.docker\.tar\.gz$' SHA256SUMS | sha256sum --check -)
docker load --input "$DCP_WORK/solver.docker.tar.gz"
docker load --input "$DCP_WORK/verifier.docker.tar.gz"

uv run --project "$DCP_ADAPTER" --frozen dcp-bench-open --source-dir "$DCP_SOURCE" \
  --split parity --output-dir "$DCP_WORK/tasks" \
  --solver-image-id sha256:e2a8e21ab8dec3f58e0345e0f5419f89f40c5dd55641b83eeef760c3f4aab67a \
  --verifier-image dcp-bench-open/verifier:b14c2eb56dd5c8516cdbb50d \
  --solver-archive-sha256 c7d22d0f757e71329602732d041feaf7406ab8371cea250e4d25ef9c3f976be2

mkdir -p "$DCP_WORK/terminal-tools"
cp -L /usr/bin/tmux /usr/lib/x86_64-linux-gnu/libevent_core-2.1.so.7 \
  /usr/lib/x86_64-linux-gnu/libutempter.so.0 "$DCP_WORK/terminal-tools/"
```

The recorded SHA-256 values for the mounted tools are `6684c9b0bd4af08461f9e476e0abee9c3f08daa5d55ed6fb7c663c000e09f83d` (tmux), `2d04f8e4a4cd0cf3dfe214f655298b6819cf7b1ce5677c461b904830bcdb2f8f` (libevent) and `d55f4fd318d57f674c2572cb45cd93f7b6f964409421e03a6186a340919f4c39` (libutempter).

## Check a saved program

The fixture uses local model responses and makes zero provider calls. It exercises the same agent tools and graders. Each call needs a fresh output directory.

```sh
for arm in native harbor; do
  uv run --project "$DCP_ADAPTER" --frozen python "$DCP_RUNNER/harbor_parity/run.py" \
    --arm "$arm" --task "$DCP_WORK/tasks/sudoku" --source-dir "$DCP_SOURCE" \
    --harbor-root "$DCP_WORK/harbor" --native-python "$DCP_WORK/native-venv/bin/python" \
    --terminal-tools "$DCP_WORK/terminal-tools" --output-dir "$DCP_WORK/smoke-$arm" \
    --openrouter --replay-model "$DCP_WORK/tasks/sudoku/solution/model.py"
done
```

## Collect live scores

Provide `OPENROUTER_API_KEY` in the environment. Use `--openrouter` alone for live inference. The fixed route requests DeepSeek-V4.1-Flash-1017 from DeepInfra FP8, with reasoning off, temperature 0.2, 20 maximum turns and 600 seconds per attempt. The provider must still serve that model and meet the recorded price limits. Each trial writes `run.json` in its output directory. Exit status 0 means accepted, 1 means a scored failure, and 2 means an experiment error. Retain the failed attempts.

```sh
for run in 1 2 3; do
  for task in "$DCP_WORK/tasks/"*; do
    for arm in native harbor; do
      uv run --project "$DCP_ADAPTER" --frozen python "$DCP_RUNNER/harbor_parity/run.py" \
        --arm "$arm" --task "$task" --source-dir "$DCP_SOURCE" --harbor-root "$DCP_WORK/harbor" \
        --native-python "$DCP_WORK/native-venv/bin/python" --terminal-tools "$DCP_WORK/terminal-tools" \
        --output-dir "$DCP_WORK/results/run-$run/$(basename "$task")/$arm" --openrouter || [ "$?" -eq 1 ] || exit 2
    done
  done
done
```

Strict multi-instance accuracy counts a problem as passed only when every selected instance passes. Its denominator is the 11 multi-instance problems per run. The embedded-example and strict-task metrics each have 12 problems per run. The published error bars use sample standard error across the three runs.

## Measured attempt audit

The [attempt ledger](results/attempt-ledger.json) records the setup timestamps, solver checks, outcomes and source SHA-256 values for all 72 measured trials. The per-problem native and Harbor pass indicators are in run order. Their mean squared difference over the 11 multi-instance problems is 5/99.

All 72 attempts finished environment and agent setup. All 36 Harbor verifiers loaded the pinned solver archive. In one native attempt the agent timed out after writing a program, which the evaluator scored. In one Harbor attempt the agent timed out without writing a program. The original verifier logged the missing file and the attempt counted as a failed task with zero evaluated instances. The other 71 attempts have a native evaluator result with the expected solver image and candidate hash.

With access to the original campaign directories, run `uv run --no-project python harbor_parity/audit_attempts.py CAMPAIGN OUTPUT.json` to repeat the checks. The ledger can also be joined to the published per-attempt results by matching `source_run_sha256` to `source_record_sha256`.

The subsequent public Docker package passed all 164 oracle tasks and 634 distinct instances after task-specific build inputs were pinned by checksum. The dataset and adapter revisions, both earlier unscored cases and each final trial are recorded alongside the model evidence. [Public package verification](results/oracle/public-package-oracle.json) · [Results directory guide](results/README.md)
