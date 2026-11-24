# perfradar-demo

Демонстрація PerfRadar у CI (експеримент E6, план §6.4).

- `template/` — мала бібліотека `textkit` (токенізація, дедуплікація, сортування записів, статистика слів) і 4 бенчмарки на `pytest-benchmark`.
- `make_history.py` створює git-репозиторій `workdir/perfradar-demo` з 46 комітів. Серед звичайних змін (документація, тести, дрібні правки) є три навмисні регресії в різних бенчмарках:
  1. `tokenize` — перевірка кожного токена регулярним виразом, який компілюється всередині циклу;
  2. `dedupe` — перевірка `x not in list` замість множини, тобто O(n²);
  3. `sort_records` — зайве копіювання записів у циклі.

  Список винних комітів зберігається в `workdir/ground_truth.json`.
- `run_history.py` проганяє бенчмарки на кожному коміті (через `git worktree`) і записує медіани в `workdir/history.csv`.
- `components.yaml` — мапінг «бенчмарк → файл коду» для ознаки F.

## Локальний запуск

```bash
python demo/make_history.py
python demo/run_history.py            # ~2–5 хв
perfradar analyze --measurements demo/workdir/history.csv \
    --repo demo/workdir/perfradar-demo --components demo/components.yaml \
    --report report.html --fail-on-alert
```

Якщо додати `--upto 24`, історія закінчиться до першої регресії, і аналіз завершиться з кодом 0. На повній історії PerfRadar знаходить три регресії, повертає код 1, а винний коміт у звіті стоїть на 1-му місці (див. `experiments/results/e6_demo.md`).

У GitHub Actions той самий сценарій запускається вручну: workflow `perf-demo` (`.github/workflows/perf-demo.yml`), вкладка Actions → Run workflow.
