# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project

PerfRadar is a master's-thesis project (UzhNU, 2026): early detection of performance regressions in benchmark time series + ranking of the commits most likely to have caused them. **`DOCS.md` (Ukrainian) is the single technical reference**: algorithm and implementation decisions, data sources and DB schema, every experiment with its results. Keep it up to date when you change behaviour or produce new results; do not add dates or plans to it.

## Commands

System Python is externally managed (PEP 668) — always use the project venv `.venv/` (Python 3.12): `source .venv/bin/activate` or call `.venv/bin/...` directly.

```bash
pip install -e ".[dev]"                     # install (+ optional: pip install --no-deps signal-processing-algorithms  for E-Divisive)
pytest                                      # all tests (no network; HTTP is mocked)
pytest tests/test_detector.py::test_batch_equals_streaming   # single test
pytest --cov=perfradar --cov-report=term-missing
ruff check . && ruff format .               # *.md, data/, demo/workdir are excluded on purpose
perfradar init-db                           # SQLite at data/perfradar.db (override: --db or PERFRADAR_DB)
perfradar analyze --measurements examples/measurements.csv --commits examples/commits.json \
    --components examples/components.yaml --report report.html --fail-on-alert
perfradar serve --port 8000                 # web UI + /docs
perfradar ingest mozilla --annotated data/annotated      # 174 annotated series (E1)
python experiments/run_detection.py [--only e1|e2] [--methods robust_cusum,perfherder]   # E1-E3
python experiments/run_ranking.py [--dataset demo]       # E4-E5 (Mozilla build is network-heavy, cached)
python demo/make_history.py && python demo/run_history.py   # CI demo repo + benchmark history (E6)
python experiments/ci_trials.py --artifacts ~/Downloads --tag-db   # CI/CD trials on the markdown-it-py fork (examples in /runs)
python experiments/screenshots.py --base http://127.0.0.1:8765   # needs playwright + chromium
python scripts/export_static.py                             # static copy for Netlify -> site/ (commit it; netlify.toml publishes it)
```

Do not `pkill -f <pattern>` from a Bash command whose own text contains the pattern — it kills the calling shell.

## Architecture

**One core, three thin wrappers.** Algorithms live in `src/perfradar/core/`; `src/perfradar/service.py` is the only use-case layer (`analyze`/`analyze_files`, `get_result`, `ingest_*`, `detect_series`, `run_experiment`). `cli.py` (typer), `web/app.py` (FastAPI pages + `/api`) and `.github/workflows/perf-demo.yml` contain no business logic. The HTML report (`report/render.py`, template `_run_body.html.j2`) is shared by the CLI report and the web page `/runs/{id}`; charts are drawn client-side by `web/static/charts.js` (Plotly from jsDelivr, pinned) from a JSON spec in `data-chart`.

`analyze` flow: `ingest/csv_json.py` parses files → `RobustCusumDetector` per series (with trace) → `commit_positions` maps commits to measurement indices (by revision hash, else by time) → `candidates_for` = commits with position in `(tau - delta_before, t_alarm]` → `RiskRanker` → persisted (`runs`, `run_series`, `alerts`, `rankings`, `commits`). `get_result` rebuilds the result from the DB and recomputes traces (the detector is deterministic).

### Scientific core — formulas in DOCS.md §2; do not change without explicit approval

- `core/detector.py`: batch `detect` is implemented by feeding `update`, so batch == streaming by construction — keep it that way. Baseline update uses the "hold back points of an unresolved excursion" rule; defaults in `config/default.yaml` were calibrated on synthetic data (both in DOCS.md §2.1).
- `core/features.py` + `core/ranker.py`: T/F/H/D in [0,1]; `FileHistory` answers `chg/reg` strictly *before* `as_of` — H must never see the future (tested). `RiskRanker.fit` = balanced LogisticRegression, negative coefs → 0, normalised.
- `core/metrics.py`: TP iff `c <= t_alarm <= c + M` (M=5), greedy; consensus truth; TCPDBench-style F1.
- Baselines: `core/baselines/` (threshold, Perfherder port from REALISE, PELT with own vectorised L2 = ruptures output, E-Divisive via MongoDB package) and `core/rank_baselines.py`.

### Experiments (`src/perfradar/exp/`, outputs committed in `experiments/results/`)

`detection.py` (E1–E3: 50/50 split by series seed 42, every method tuned on train only, parallel over config×series; `--methods` merges into existing results), `ranking.py` (E4/E5 on Mozilla: dataset cached in `data/mozilla_ranking.json`, chronological split), `demo_ranking.py` (E6 + demo E4). `summary.json` feeds the landing page and `/experiments`; the UI must never show numbers not in `experiments/results/`.

## Data and network rules

- Real Mozilla data lives in `data/` (git-ignored): `zenodo_15465568/` (alerts, bugs, `timeseries-data/*.zip` nested zips), `annotated/` (Zenodo 20382322), `realise/` (clone of mozilla/REALISE-Performance). Never invent column names — inspect the files (see docstring of `ingest/mozilla.py`).
- All HTTP goes through `ingest/http.CachedClient` (SQLite `http_cache`, ≤ ~2 req/s, generic UA `perfradar-research/0.1`, no personal data). hg.mozilla.org is slow (~5 s/request) — use `Treeherder.prefetch`.
- Treeherder alert-summary endpoint ignores `?revision=`/`?push_id=`; filter by `?id=`. The push endpoint honours `id__gt`/`id__lte`.
- UI text Ukrainian; code/identifiers/comments English. Frontend: Jinja2 + HTMX + Plotly via CDN, one CSS (`web/static/style.css`, light/dark tokens). No Node build, no auth, bind 127.0.0.1.
- Git: commit after each milestone with green tests; never push (the user pushes).
