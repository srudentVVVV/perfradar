# PerfRadar — Iteration Log

A chronological log of what was implemented in each iteration, how the tests and experiments turned out, and which decisions were made along the way. Exact numbers come from `experiments/results/`. Deviations from the spec are listed with their reasons in `DEVIATIONS.md`.

---

## Iteration 0 — Setup (2026-11-24)

**Implemented**
- `CLAUDE.md` and a Ukrainian `README.md` derived from `PerfRadar_TECH_PLAN.md`.
- Decisions agreed with the author: the CI demo lives in `demo/` (not in a separate repo); the agent downloads the Mozilla data itself; a commit after every milestone, no pushes.
- Environment: system Python 3.12 is externally managed (PEP 668), so all work goes through the project venv `.venv/`. SQLite 3.45 is available.

**Checks**: all data sources were reachable (PyPI, Zenodo, GitHub, Treeherder, Bugzilla, hg.mozilla.org).

---

## Iteration 1 — M0: project skeleton

**Implemented**
- `pyproject.toml` (hatchling), package `src/perfradar/`, domain models, pydantic config, SQLite schema plus a CRUD layer, `perfradar init-db`, ruff, pytest, GitHub Actions CI, MIT `LICENSE`.

**Tests**: 4/4 passed (storage round-trip, config, CLI `init-db`).

**Issue found**: ruff 0.17 also reformats Python code blocks inside Markdown files and changed whitespace in the plan. Fix: `*.md` is now excluded from ruff.

---

## Iteration 2 — M1: detector, metrics, synthetic data

**Implemented**
- `RobustCusumDetector`: median/MAD baseline, one-sided CUSUM, noise-adaptive threshold `h_t = h0·(1 + λ·noise)`, confirmation by Mann–Whitney U plus a minimum effect size, a streaming `update()` and a batch `detect()`, and a trace for plots.
- Metrics: P/R/F1, delay, FP per 1000 points, annotator consensus, TCPDBench-style F1, Top-k and MRR.
- Synthetic series generator and the naive threshold baseline.

**Tests, first run: 4 of 9 detector tests failed.**
- On stationary noise (3 %), a false alarm fired on 100 % of series. The spec requires ≤ 5 %.
- Root cause: the spec's baseline update rule ("add x[t] if S == 0 or z < k") only admits values below `m + k·σ`. The baseline median therefore drifts down and the MAD shrinks.

**Fix 1 (spec deviation #1)**: points of an unresolved CUSUM excursion are held back. They are added to the baseline only if S returns to 0 without an alert. False alarms fell from 100 % to ~73 %.

**Fix 2 (spec deviation #2)**: a parameter grid on separate synthetic seeds. The spec defaults (W = 20, λ = 10, δ = 2·noise) were too noisy. New defaults: W = 40, min_history = 20, λ = 20, δ = 3·noise.

| Setting | False-alarm rate (stationary, 3 %) | Detection of +10 % shift at 2 % noise |
|---|---|---|
| Spec rule + spec defaults | 100 % | — |
| Fixed rule + spec defaults | ~70 % | 97 % |
| Fixed rule + new defaults | **~2 %** | **100 %** |

**Tests**: 20/20 passed, including batch == streaming, outlier robustness and the "lower is worse" series.

**Trade-off**: shifts smaller than about 3× the noise level are deliberately not reported.

---

## Iteration 3 — M2: Mozilla data and baselines

**Implemented**
- Data was inspected before any adapter was written:
  - Zenodo 20382322: 174 series in TCPDBench JSON format, annotations from 4–7 annotators per series, `variance` annotations dropped;
  - Zenodo 15465568: alerts, bugs and nested time-series zips (543 MB).
- Parameters of Perfherder's t-test taken from `mozilla/REALISE-Performance`: 12/24/12, t = 7, threshold 2 %, plus the REALISE tuning grid.
- Baselines: Perfherder (ported), PELT, and E-Divisive (MongoDB `signal-processing-algorithms`; works with numpy 2 when installed with `--no-deps`).
- Performance issue: `ruptures` PELT needs 1–2 s per series, which is too slow for online evaluation on prefixes. I wrote my own vectorised PELT with L2 cost: identical output on 40/40 random cases and ~50× faster.

**Sanity check on all 174 series (before tuning)**: our detector F1 = 0.30; Perfherder F1 = 0.01 with defaults. Perfherder needs 12 future points, so every alert lands outside the M = 5 margin. Its tuning grid includes shorter forward windows.

---

## Iteration 4 — M3: detection experiments E1–E3

**Protocol**: 50/50 split by series (seed 42); every method tuned on the training half only (micro-F1); evaluated once on the test half (87 series, 389 consensus change points). All methods run two-sided, because annotators marked improvements too.

**Run 1 (initial grids)**

| Method | Mode | Precision | Recall | F1 | Median delay | FP/1000 |
|---|---|---|---|---|---|---|
| Robust CUSUM (proposed) | online | 0.331 | 0.434 | 0.376 | 3 | 2.38 |
| CUSUM, fixed threshold | online | 0.437 | 0.463 | 0.449 | 3 | 1.61 |
| Threshold rule | online | 0.054 | 0.144 | 0.079 | 0 | 6.77 |
| Perfherder t-test | online | 0.511 | 0.560 | **0.534** | 5 | 1.45 |
| PELT (prefixes) | online | 0.113 | 0.452 | 0.181 | 4 | 9.59 |
| PELT | offline | 0.449 | 0.524 | 0.484 | 0 | 1.74 |
| E-Divisive | offline | 0.433 | 0.638 | 0.516 | 0 | 2.26 |

**Issue**: the best `h0` for the adaptive variant sat at the edge of its grid, while the fixed variant's grid reached 24. The comparison was unfair.

**Run 2 (wider, symmetric grids; `n_confirm` ∈ {4, 6} added for both variants)**

| Method | Train F1 (best config) | Test F1 |
|---|---|---|
| Robust CUSUM (adaptive) | 0.383 | **0.363** |
| CUSUM, fixed threshold | 0.382 | **0.391** |
| Perfherder t-test | 0.513 | 0.534 |

**Outcome (final Table 1 and E3)**
- The proposed detector is **worse than Perfherder** on Mozilla data (0.363 vs 0.534). It beats only the naive threshold rule and online PELT.
- The adaptive threshold **did not outperform** the fixed one (E3). The hypothesis is not confirmed on this data.
- The wider grid did not help: train F1 is about the same, so there is no strong overfitting.
- The Mozilla-tuned parameters are saved separately in `config/mozilla_tuned.yaml`; the defaults are unchanged.

**E2, synthetic sensitivity** (default parameters, one shift, 50 repetitions per cell)

| Noise | Shift ≥ 5 % | Shift 10 % | Shift ≤ 2 % |
|---|---|---|---|
| 1 % | F1 0.94–0.97, delay 3 | F1 0.97 | F1 ≤ 0.25 |
| 3 % | F1 0.16–0.22 | F1 0.75, delay 4 | ≈ 0 |
| 5 % | F1 ≤ 0.10 | F1 0.18 | 0 |

This is consistent with the "effect ≥ 3 × noise" rule.

---

## Iteration 5 — M4: commit ranking E4–E5

**Implemented**
- Features T (temporal), F (structural), H (historical) and D (change size/patterns). `FileHistory` answers strictly "as of" the alert time, and a test verifies there is no future leakage.
- `RiskRanker` with weights fitted by LogisticRegression (negative coefficients set to zero, the rest normalised). Ranking baselines: last commit, T only, size only, random.
- Mozilla ranking dataset: autoland regression alerts → Bugzilla `regressed_by` → culprit commits found via "Bug N" in the commit message. Candidates come from the Treeherder pushes around the alert; files and line counts come from hg `raw-rev`.

**Issue**: hg.mozilla.org takes ~5 s per request, so the first build ran at 0.2 req/s. Fix: concurrent prefetch with 4 threads and a thread-safe cache, still ≤ 2 req/s overall.

**Dataset**: 290 alerts → 209 cases (81 had no `regressed_by`); 185 cases have the culprit inside the candidate window. Chronological split: 92 train / 93 test.

**Results (test, 93 alerts)**

| Method | Top-1 | Top-3 | MRR |
|---|---|---|---|
| R(c), default weights | 0.925 | 0.968 | 0.950 |
| **R(c), fitted weights** | **0.935** | 0.968 | **0.954** |
| T only | 0.892 | 0.968 | 0.928 |
| Last commit | 0.806 | 0.935 | 0.872 |
| Size only | 0.634 | 0.935 | 0.785 |
| Random | 0.518 | 0.911 | 0.717 |

Fitted weights: T = 0.73, F = 0.16, H = 0.11, D = 0.00 (the D coefficient was negative and was set to zero).

**Ablation (E5)**: removing T hurts the most (Top-1 0.935 → 0.763). Removing H gives Top-1 0.892. Removing F slightly *improves* the result (0.946). Removing D changes nothing.

**Caveat**: the task turned out to be easy. The median window holds 3 candidates, and on average 52 % of them belong to the culprit bug, because one fix often spans several commits. That is why the random order already scores a high Top-3. The note has been added to Table 2.

---

## Iteration 6 — M5/M6: service layer, CLI, report, web UI

**Implemented**
- `service.py` as the single use-case layer, used by the CLI, the web UI and the REST API.
- Typer CLI. `analyze --fail-on-alert` returns exit code 1 when there are alerts.
- A self-contained HTML report with Plotly: values, baseline median, τ̂/t_alarm, a CUSUM S_t/h_t subplot, and the top-10 commits with a T/F/H/D breakdown and a "why" explanation.
- FastAPI web UI: landing, `/analyze`, `/runs`, `/runs/{id}`, `/series` (comparison against the baselines), `/experiments` (background re-run with HTMX status), `/about`, `/docs`. Ukrainian UI, light/dark theme, mobile layout.

**Bugs found and fixed**
- Route conflict: `/runs/{id}.json` was caught by `/runs/{id}`. Moved to `/runs/{id}/result.json`.
- Plotly 2.35.2 is missing on cdnjs (404), so the charts did not render. Switched to jsDelivr with a pinned version.
- The x-axis title overlapped the CUSUM subplot. The axis is now anchored to the bottom subplot.

**Tests**: 49/49 at this point (web pages, upload flow, validation errors, REST API, CLI exit codes). On the example data, a +12.3 % regression in `parse_json` was found at point 52, and the culprit commit ranked #1 (R = 0.81). Screenshots: no horizontal scroll on mobile (390 px).

---

## Iteration 7 — M7: CI demo (E6)

**Implemented**
- `demo/`: the `textkit` library with 4 pytest-benchmark benchmarks, plus a scripted 46-commit history with 3 deliberate regressions (regex compiled in a loop, O(n²) dedupe, copying in a loop). The culprits are recorded in `ground_truth.json`.
- `run_history.py` runs the benchmarks on every commit via `git worktree`.
- `perf-demo.yml`: a manual workflow that fails on regressions on purpose and always uploads the report.

**Bug found and fixed**: in the prefix-based online evaluation of offline methods, a short-lived boundary point with no effect yet blocked the real change found later. Now only an alert that is actually raised blocks nearby points. Two-sided E1 results are unaffected.

**Results**

| Benchmark | Culprit commit | Detected at (t_alarm) | Delay | Effect | Culprit rank |
|---|---|---|---|---|---|
| tokenize | #24 | 27 | 3 | +214 % | **1** |
| dedupe | #32 | 35 | 3 | +7517 % | **1** |
| sort_records | #39 | 43 | 4 | +61.5 % | **1** |

- History cut before the first regression (24 commits): no alerts, exit code 0.
- Full history: 3 alerts, exit code 1, as intended.

---

## Iteration 8 — M8: documentation and results

**Implemented**: final README with key results, `DEVIATIONS.md` (17 items plus an honest summary), `requirements.lock`, screenshots (light, dark and mobile) and `experiments/results/demo_report.html`.

**Final checks**: 53/53 tests pass, ruff is clean. Core coverage is 86–100 % per module (detector 99 %, metrics 98 %, features 97 %), except the optional E-Divisive wrapper.

---

## Overall assessment

| Area | Result | Better or worse than the reference |
|---|---|---|
| Software (CLI, web, API, report, CI) | Complete, end-to-end working | — |
| Fix of the spec's baseline rule | False alarms 100 % → ~2 % | **Better** |
| Detection on real data (E1) | F1 0.363 | **Worse** than Perfherder (0.534); better than naive methods |
| Adaptive vs fixed threshold (E3) | 0.363 vs 0.391 | **Not better**; hypothesis not confirmed |
| Culprit ranking (E4) | Top-1 93.5 %, MRR 0.954 | **Better** than all ranking baselines, but the task is easy |
| CI demo (E6) | 3/3 detected, culprit #1 each time | Works as designed (synthetic illustration) |

**Open decision**: keep the current detector and report the negative detection result honestly, or try to improve the method (e.g. a longer confirmation window, a different noise estimate, a CUSUM + t-test hybrid). The second option changes the method's formulas and needs the author's approval (spec §14.3).
