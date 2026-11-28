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

---

## Iteration 9 — Detector improvements (2026-11-25, `IMPROVEMENT_PLAN.md`)

**Diagnosis (training half only)**: the plan detector has as many correct alerts as Perfherder (221 vs 228) but 2.2× more false ones (423 vs 189). False alerts are mostly transient: the new level persists in only 39 % of them, versus 87 % of true alerts. 40 % of false alerts come from 10 noisy series, and 17 % are cascades right after a previous alert.

**Approved by the author**: V3, V4 and V5 (formula changes). V1, V8 and R1 need no approval. V2, V6 and V7 were rejected. The improved detector is a separate mode; the plan method stays the default.

**Implemented**
- Detector options, all off by default: `noise_est=mad_diff` (V4), `rearm_min`/`noise_carry` (V5), `confirm_noise_mult`/`n_confirm_max` (V3). Batch == streaming still holds (tested).
- `exp/improve.py`:
  - random search with common random numbers across variants;
  - inner CV of 2 repeats × 2 folds on the E1 training half (pick the config on fold A, score it on fold B);
  - V8 vote ensemble (CUSUM alert confirmed by a Perfherder alert within `tol` points);
  - a single final test with 2000-resample bootstrap CIs and paired differences;
  - a synthetic acceptance check (plan §11).
- `config/variant_improved.yaml`, E2 for the improved mode, and new sections on the `/experiments` page.

**Inner CV (training half only, 87 series)**

| Variant | Run 1 (200 configs) | Run 2 (400 configs) |
|---|---|---|
| Plan detector (E1 grid, 864 configs) | 0.335 ± 0.028 | 0.335 ± 0.028 |
| Perfherder (REALISE grid) | 0.495 ± 0.008 | 0.495 ± 0.008 |
| V1 random search (no formula change) | 0.404 | 0.405 |
| V4 MAD of differences | 0.421 | **0.418** |
| V5 anti-cascade | 0.414 | 0.398 |
| V3 noise-adaptive confirmation | **0.426** | 0.409 |
| V4 + V5 | 0.407 | 0.410 |
| V3 + V4 | — | 0.412 |
| V3 + V4 + V5 | 0.369 | 0.418 |
| V8 vote with Perfherder | 0.498 | 0.491 |

Run 1 left out the combination of the two best single variants (V3 + V4), and its combinations were under-sampled. Run 2 was declared before it was executed: V3 + V4 added, 400 configs for every variant. Both runs are kept (`improve_cv_run1_200cfg.*`, `improve_cv.*`).

**Interpretation**: most of the gain (0.335 → ~0.41) comes from a wider parameter search (V1: lower `n_confirm`, `alpha` and `z_clip` are now searched). The formula changes add ≤ ~0.015, which is within 1–2 SD — not distinguishable from noise. The pre-declared rule (highest CV F1) selected **V4**.

**Final test (frozen E1 test half, run once)**

| Method | F1 [95 % CI] | F1 at M = 3 | F1 at M = 10 | FP/1000 | Delay | ΔF1 vs plan | ΔF1 vs Perfherder |
|---|---|---|---|---|---|---|---|
| Plan detector | 0.363 [0.317, 0.410] | 0.044 | 0.472 | 3.47 | 5 | — | −0.171 [−0.217, −0.122] |
| **V4 (improved mode)** | **0.439** [0.393, 0.486] | **0.355** | 0.499 | 3.77 | **2** | **+0.076 [+0.033, +0.116]** | −0.095 [−0.143, −0.050] |
| Perfherder | 0.534 [0.488, 0.583] | 0.012 | 0.581 | 1.45 | 5 | +0.171 | — |
| **V8 vote** | **0.546** [0.487, 0.605] | 0.012 | 0.597 | **0.65** | 5 | +0.183 | +0.012 [−0.028, +0.049] |

- The improved mode is **significantly better than the plan detector** (+0.076, CI excludes 0) and alerts sooner: median delay 2 points instead of 5. Its recall is 0.674.
- It is still **significantly worse than Perfherder** at M = 5. With a strict margin (M = 3, i.e. early detection), however, it scores 0.355 against Perfherder's 0.012, because Perfherder needs future points by construction.
- V8 matches Perfherder's F1 (difference not significant) with **55 % fewer false alarms** (0.65 vs 1.45 per 1000 points) and the highest precision (0.661).

**Synthetic checks (X4, one-sided)**

| Config | False-alarm series (≤ 5 % required) | +10 % at 2 % noise found within 5 | Single ×3 outlier alarms |
|---|---|---|---|
| Plan defaults | 2 % | 100 % | 4 % |
| V4 formula + plan defaults | 1 % | 99 % | 2 % |
| Improved mode (Mozilla-tuned V4) | **14 %** ✗ | 100 % | 8 % |
| V8 vote | 2 % | 93 % ✗ (needs 95 %) | — |

The V4 formula is safe on its own; the false alarms come from the aggressive Mozilla-tuned parameters (W = 20, `n_confirm` = 3, α = 0.1). The improved mode is therefore documented as intended for noisy, Mozilla-like series, while `config/default.yaml` remains the choice for quiet benchmarks.

**E2 with the improved mode**: F1 at 3 % noise / 10 % shift 0.75 → 0.88; at 5 % / 10 % 0.18 → 0.38; delay 3 → 2 points at 1 % noise.

**E6 (CI demo) with the improved mode**: all 3 regressions detected, two of them 1 commit earlier. But for `sort_records` the change-point estimate is 41 instead of 39 (the larger slack `k = 1.5` delays it), so the culprit falls outside the candidate window and is not in the top 3. This is a real trade-off between early detection and accurate change-point estimation (τ̂), which ranking depends on.

---

## Iteration 10 — R1: ranking with wider candidate windows (2026-11-26)

**Implemented**: Mozilla ranking datasets with `delta_before` = 5 and 10 (cached separately; ~2 extra hours of hg requests), and `run_r1`, which compares windows on the **same 185 alerts** (those whose culprit lies inside the narrowest window).

| Window | Median candidates | R(c) fitted Top-1 / MRR | T only | Last commit | Size only | Random |
|---|---|---|---|---|---|---|
| 2 | 3 | **0.935** / 0.954 | 0.892 | 0.806 | 0.634 | 0.518 |
| 5 | 8 | **0.935** / 0.951 | 0.892 | 0.742 | 0.344 | 0.263 |
| 10 | 17 | **0.925** / 0.946 | 0.892 | 0.699 | 0.269 | 0.138 |

Fitted weights shift away from T as the window grows: T = 0.73 → 0.66 → 0.64, F = 0.15 → 0.19 → 0.25, D = 0.00 → 0.05 → 0.06.

**Interpretation**: R(c) stays almost constant while the baselines degrade sharply. With more candidates, the structural (F) and change (D) features start to carry weight.

**Caveat**: restricting to alerts whose culprit is inside the narrowest window guarantees the culprit is close to τ̂. This favours T, so "T only" is constant by construction. On alerts whose culprit lies farther away (16–24 per window, excluded here), ranking would be harder.

---

## Iteration 11 — External validation on MongoDB (2026-11-28, `MONGODB_PLAN.md`)

**Data**: MongoDB Performance Test Result Dataset ([Zenodo 5138516](https://zenodo.org/records/5138516), CC BY 4.0; 3 GB of BSON from MongoDB's CI, `expanded_metrics`). The schema was taken from the README inside the archive.
- 287,663 E-Divisive change points: 7,054 triaged `true_positive`, 8,742 `false_positive`, and 271k never triaged.
- Selection: 4,050 series (≥ 60 points, not in `suspect_points.json`). 2,364 have true changes (3,300 truth points) and 1,686 have only false positives. Median length is 155 points.

**Pre-declared rules** (written into the plan before any run): truth = `true_positive` change points. The main "lenient" metric ignores alarms within ±5 of untriaged E-Divisive points; the "strict" metric counts every unmatched alarm as a false positive. Detection is two-sided, M = 5. Ranking is not evaluated: the data has no confirmed culprit commit, only the commit the algorithm itself flagged.

**Implemented**: `ingest/mongodb.py` (streaming BSON reader, selection, label → index mapping, cache), `exp/mongodb.py` (lenient/strict metrics, M4/M5, bootstrap CIs, paired differences), `experiments/run_mongodb.py`, and tests.

**M4 — transfer of Mozilla-chosen parameters, no tuning on MongoDB** (4,050 series)

| Method | F1 [95 % CI] | Strict F1 | FP/1000 | Delay |
|---|---|---|---|---|
| Plan CUSUM | 0.299 [0.288, 0.310] | 0.260 | 6.58 | 5 |
| Improved V4 | **0.180** [0.171, 0.189] | 0.151 | **18.81** | 2 |
| CUSUM, fixed threshold | **0.360** [0.348, 0.372] | 0.312 | 5.11 | 5 |
| Threshold rule | 0.250 | 0.236 | 2.82 | 0 |
| Perfherder | 0.336 [0.322, 0.349] | 0.278 | 9.51 | 5 |
| PELT (offline) | 0.526 | 0.410 | 4.20 | 0 |
| E-Divisive (offline, 500-series subsample; generated the truth candidates) | 0.587 | 0.341 | 3.37 | 0 |
| V8 vote (V4 + Perfherder) | 0.334 | 0.280 | 5.99 | 5 |

- The gap between the plan CUSUM and Perfherder shrinks from 0.17 (Mozilla) to 0.036. The fixed-threshold CUSUM is significantly *better* than Perfherder (+0.025 [+0.013, +0.035]).
- **The improved V4 mode does not transfer.** Its aggressive Mozilla parameters produce 18.8 FP/1000 on MongoDB micro-benchmarks (`performance`, F1 0.137), while on system benchmarks (`sys-perf`) it beats the plan detector (0.406 vs 0.312).
- Offline methods see the whole series and have zero delay. E-Divisive is additionally favoured because the truth is its own triaged output.

**M5 — tuning on MongoDB vs transfer** (1,000-series sample, seed 42; 500 train / 500 test, one test run)

| Method | Mozilla parameters | Tuned on MongoDB |
|---|---|---|
| Plan CUSUM | 0.294 | **0.495** [0.454, 0.533] |
| Improved V4 | 0.182 | 0.336 [0.299, 0.372] |
| Perfherder | 0.333 | **0.582** [0.535, 0.624] |

**Conclusions**
1. **Parameters do not transfer between products, for every method.** In-domain tuning adds +0.20 for CUSUM and +0.25 for Perfherder. In practice, PerfRadar needs a calibration step on a project's own history (e.g. its first months of CI data).
2. With in-domain tuning, the method ordering matches Mozilla: Perfherder > plan CUSUM, a gap of 0.087 (Mozilla after improvements: 0.095).
3. The V4 noise estimator (MAD of differences) is worse than the plan's MAD on MongoDB even after tuning (0.336 vs 0.495). The Mozilla improvement is dataset-specific and should be presented as such.
4. A fixed threshold transferred better than the adaptive one, which agrees with E3 on Mozilla.
