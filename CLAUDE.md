# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project status

PerfRadar is a master's-thesis project (UzhNU, 2026): early detection of performance regressions in benchmark time series + ranking of the commits most likely to have caused them. The repo currently contains only the spec — **`PerfRadar_TECH_PLAN.md` is the source of truth** (written in Ukrainian). Read the relevant section before implementing anything; this file only summarizes what you need to orient yourself.

Work proceeds strictly by milestones M0 → M8 (plan §12). After each milestone: run tests and give a short report (done / not done / decisions made). Hard deadlines: working version by 2026-12-03, experiment results by 2026-12-04. If time runs short, cut in this order: E-Divisive → ranking on Mozilla data (keep demo) → `/experiments` re-run button → `/series`. Never cut: detector, experiment E1, `perfradar analyze`, landing + `/analyze` + `/runs/{id}`, CI demo.

## Commands (planned toolchain — Python 3.11+, `pyproject.toml`)

System Python is externally managed (PEP 668) — always use the project venv `.venv/` (Python 3.12): `source .venv/bin/activate` or call `.venv/bin/python` / `.venv/bin/pytest` directly.

```bash
pip install -e ".[dev]"             # install package + dev deps (inside .venv)
pytest                               # all tests (must run without network)
pytest tests/test_detector.py::test_name   # single test
pytest --cov=perfradar --cov-report=term-missing   # core coverage target ≥ 80 %
ruff check . && ruff format .        # lint + format
perfradar init-db                    # create SQLite schema in data/perfradar.db
perfradar analyze --measurements examples/measurements.csv --commits examples/commits.json --report report.html
perfradar serve                      # FastAPI UI on 127.0.0.1:8000, API docs at /docs
```

Full CLI surface is in plan §7 (`ingest csv|mozilla|synthetic`, `analyze`, `experiment detection|ranking`, `report`, `serve`). `analyze --fail-on-alert` must exit with code 1 when any alert fires (used by CI).

## Architecture

**One core, three thin wrappers.** All logic lives in `src/perfradar/core/` (algorithms) and `src/perfradar/service.py` (the single use-case layer: `analyze()`, `ingest_*()`, `run_experiment()`). `cli.py` (typer), `web/app.py` (FastAPI pages + `/api`) and the GitHub Actions step only call `service` functions and contain no business logic. Anything doable in the CLI must be doable on the web and vice versa. The HTML report (`report/`, Jinja2) is the same artifact for CLI and web.

Data flow for `analyze`: load measurements (CSV/JSON/pytest-benchmark) → `RobustCusumDetector` per series → if commits are available (commits.json or `--repo` via PyDriller) build candidate window and rank with `RiskRanker` → persist run/alerts/rankings to SQLite (`storage/`) → render report.

### Scientific core — implement exactly per plan §4; do not change formulas without explicit approval

- **`core/detector.py` — `RobustCusumDetector`**: one-sided CUSUM on z-scores standardized by median / 1.4826·MAD of a rolling baseline window; threshold adapts to noise `h_t = h0·(1 + lam·noise)`; candidate confirmed by Mann–Whitney U (`alternative="greater"`) plus minimum effect `max(delta_min, delta_noise_mult·noise)`. Requirements that are easy to break:
  - batch `detect(values)` must produce results **identical** to sequential `update(value)` calls — keep all state in one place shared by both paths;
  - `detect(..., return_trace=True)` returns `S_t` and `h_t` for report plots;
  - `higher_is_worse` flips the sign; `two_sided=False` by default;
  - fully deterministic, O(n·W) is fine.
- **`core/features.py` + `core/ranker.py` — `RiskRanker`**: `R(c) = w1·T + w2·F + w3·H + w4·D`, each feature in [0, 1]. **H (historical risk) must use only data from before the alert time** — no future leakage; a test guards this. Weights learned via `LogisticRegression(class_weight="balanced")`, negative coefs zeroed, normalized to sum 1. Output includes per-feature breakdown for "why is this commit on top".
- **`core/metrics.py`**: alert is TP if `c ≤ t_alarm ≤ c + M` (M=5), greedy matching in time order; ranking metrics Top-1/3/5 and MRR.
- **`core/baselines/`** and `core/rank_baselines.py`: comparison methods only (plan §5). Offline methods (PELT, E-Divisive) are evaluated online by running on prefixes.

Default parameters live in `config/default.yaml` (validated by pydantic in `config.py`). If defaults perform poorly, tune **only on the training split** and record the result there.

## Rules specific to this project

- **⚠ ПЕРЕВІРИТИ items in the plan**: verify against real data/docs (Mozilla Zenodo READMEs and CSV headers, `mozilla/REALISE-Performance` code for Perfherder t-test params, PyPI availability of E-Divisive packages, Bugzilla `regressed_by` coverage). Never invent column names, Perfherder parameters, or package names; if verification is impossible, stop and describe options. `ingest/mozilla.py` is written only after inspecting the actual files; stream the ~543 MB zip.
- Treeherder alert-summary endpoint silently ignores `?revision=` / `?push_id=` — filter by `?id=` only.
- All HTTP responses are cached in the `http_cache` SQLite table; ≤ ~2 req/s; generic User-Agent `perfradar-research/0.1` (no personal data). Tests mock HTTP — no network in tests.
- Experiment honesty: fixed seeds, 50/50 split by series (seed 42), save config of every run, report results even when the proposed method loses. Outputs go to `experiments/results/` (CSV/PNG/MD/`summary.json`, committed to git).
- The UI must never show numbers that aren't in `experiments/results/` (landing "Results" block is hidden if `summary.json` is absent).
- UI text is Ukrainian; code, identifiers and comments are English.
- Frontend: Jinja2 + HTMX + Plotly.js from CDN with pinned version, one CSS file with light/dark theme. No React/Vue/Node build, no cloud DBs, Docker optional only. Web binds `127.0.0.1`, no auth, ~20 MB upload limit; experiments run in a background thread with HTMX status polling, single-file analysis is synchronous.
- The CI demo (`perfradar-demo`, plan §6.4) lives in `demo/` inside this repo (not a separate GitHub repo): a generator builds a throwaway local git history with known culprits in `ground_truth.json`.
- `data/` and `perfradar.db` must stay out of git — the current `.gitignore` does not cover them yet; add them during M0.
- At the end deliver: run instructions, Tables 1–3 in Markdown, screenshots, and a list of deviations from the plan with reasons (plan §14.7).
