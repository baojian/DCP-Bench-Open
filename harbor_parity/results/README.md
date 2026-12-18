---
language:
  - en
pretty_name: DCP-Bench-Open parity results
---

# DCP-Bench-Open parity results

This folder contains the December 18, 2026 model comparison for DCP-Bench-Open v0.3.0 (Python/CPMpy). Both arms used `terminus-2@2.0.0` and `deepseek/deepseek-v4.1-flash-1017` on the same 12 problems and 46 distinct instances per run. Each arm completed three runs. The ten preliminary smoke attempts are excluded. [Adapter PR](https://github.com/harbor-index/adapters/pull/48) · [Reproduction instructions](https://github.com/baojian/DCP-Bench-Open/blob/9228401facbbfe55e613ef690b93db335e34a97e/harbor_parity/REPRODUCE.md)

| File or directory | Contents |
| --- | --- |
| `config.yaml` | Harbor, agent and provider settings used in the measured trials. |
| `parity-sample.json` | Problem and instance IDs and the pre-run public-file checksums. |
| `original_parity/`, `harbor_parity/` | One record per attempted problem, arm and run, including failures. |
| `results_collection/` | Three run summaries per arm, with their metrics and underlying record hashes. |
| `attempt-ledger.json` | Setup completion, submission presence, native reason and source checksums for all 72 attempts. The per-problem pass indicators are ordered by run. |
| `measured-task-identities.json` | Independent check of original problem IDs, Harbor case manifests, submitted program hashes, native references and selected instances. |
| `oracle/` | The original full-release oracle, public-runtime Sudoku check, verifier controls and subsequent packaging validation. The packaging record retains both unscored attempts from the earlier public package. |
| `experiment.json` | Aggregate metric arrays, versions and sample information. |

The primary metric counts a multi-instance problem as passed when all its selected instances pass. Its denominator is 11 problems per run. Native scored 81.82% ± 5.25 percentage points and Harbor scored 84.85% ± 3.03. Error bars are sample standard errors over three runs. The MSE between the per-problem three-run pass rates is 5/99. The separate single-instance problem passed in all six attempts.

Of two agent timeouts, the native attempt produced a program that reached the evaluator’s execution limit. The Harbor attempt produced no program and counts as a failed task with zero evaluated instances. Every other measured program received its native verdict under the strict limits. The subsequent public packaging and offline-agent changes are recorded separately from the model measurement. [Task release](https://github.com/harbor-framework/harbor-datasets/pull/378) · [Public runtime](https://github.com/baojian/DCP-Bench-Open/releases/tag/harbor-runtime-v0.3.0-1)
