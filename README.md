# PerfRadar

**Інформаційна технологія раннього виявлення регресій продуктивності програмних систем.**

PerfRadar аналізує часові ряди результатів тестів продуктивності (бенчмарків), якомога раніше виявляє регресію (стійке погіршення) і ранжує коміти, які найімовірніше її спричинили.

Програмне забезпечення до магістерської роботи (Ужгородський національний університет, 2026). Технічна документація — як працює алгоритм, дані й бази даних, усі експерименти та їхні результати — у [`DOCS.md`](DOCS.md).

## Можливості

- **Робастний CUSUM-детектор.** Нові вимірювання порівнюються з медіаною та MAD базового вікна, відхилення накопичуються в односторонньому CUSUM. Поріг адаптується до шуму: `h_t = h0·(1 + λ·σ̂/|m|)`. Кандидата підтверджують критерій Манна–Вітні та мінімальна величина ефекту. Пакетний і потоковий режими дають однакові результати.
- **Ранжування комітів-кандидатів:** `R(c) = w₁·T + w₂·F + w₃·H + w₄·D` (часова близькість, зачеплені компоненти тесту, історичний ризик файлів, розмір і ризиковані патерни змін). Для кожного коміту показано розклад за ознаками й пояснення. Ваги можна навчити логістичною регресією.
- **Базові методи для порівняння:** порогове правило, t-тест Perfherder (порт коду Mozilla), PELT, E-Divisive. Базові методи ранжування: останній коміт, лише T, лише розмір, випадковий порядок.
- **Три інтерфейси над одним ядром:** CLI, вебінтерфейс із REST API (`/docs`) і крок для GitHub Actions.
- **Самодостатній HTML-звіт** з інтерактивними графіками (Plotly), однаковий для CLI і вебу.

## Встановлення

Потрібен Python 3.11 або новіший.

```bash
git clone https://github.com/srudentVVVV/perfradar.git
cd perfradar
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
# необов'язково, для E-Divisive (пакет формально вимагає numpy<2, але працює з numpy 2):
pip install --no-deps signal-processing-algorithms==2.1.5 more-itertools structlog
perfradar init-db
```

Точні версії залежностей зафіксовано в `requirements.lock`.

## Швидкий старт

```bash
# приклад: 3 ряди, одна регресія +12 % і винний коміт серед 80
perfradar analyze --measurements examples/measurements.csv \
                  --commits examples/commits.json \
                  --components examples/components.yaml \
                  --report report.html

# коміти з локального git-репозиторію (revision у вимірюваннях — хеші комітів)
perfradar analyze --measurements bench.csv --repo ../my-project --report report.html

# для CI: код виходу 1, якщо є сповіщення
perfradar analyze --measurements bench.csv --repo . --fail-on-alert

# вебінтерфейс: http://127.0.0.1:8000 (документація API — /docs)
perfradar serve
```

Інші команди:

```bash
perfradar ingest csv       --measurements FILE [--commits FILE]
perfradar ingest mozilla   --annotated DIR | --alerts FILE --timeseries ZIP [--limit N]
perfradar ingest synthetic --n-series 200 --seed 42
perfradar experiment detection [--split 0.5 --seed 42] [--methods all]
perfradar experiment ranking   [--dataset mozilla|demo]
perfradar report RUN_ID --out report.html
```

Параметри детектора за замовчуванням задано в `config/default.yaml`. Для рядів, схожих на дані Mozilla, є `config/mozilla_tuned.yaml` (підібрано на навчальній частині E1).

## Формати вхідних даних

**Вимірювання** (обов'язкові): CSV `series,revision,timestamp,value` (необов'язково ще `unit`, `higher_is_worse`), JSON-масив із тими самими полями або JSON від `pytest-benchmark` (один файл чи масив файлів).

```csv
series,revision,timestamp,value
parse_json,a1b2c3d,2026-11-01T10:00:00Z,123.4
```

**Коміти** (необов'язкові): `commits.json` — масив `{hash, timestamp, files, lines_added, lines_deleted, message, author, added_lines_text}` (мінімум `hash`, `timestamp`, `files`). Інший варіант — `--repo <шлях>`, тоді коміти видобуваються через PyDriller.

**Компоненти** (необов'язкові, для ознаки F): `components.yaml` у форматі `назва_тесту: [префікси шляхів]`.

## Статична копія на Netlify

`python scripts/export_static.py` збирає зі своєї локальної бази статичну копію вебінтерфейсу в теку `site/`: прогони, експерименти, набори даних. Аналіз власних файлів у ній недоступний. Теку комітять, а `netlify.toml` публікує її без кроку збірки: у Netlify достатньо підключити репозиторій (Publish directory — `site`, Build command — порожньо).

## Інтеграція з GitHub Actions

`.github/workflows/perf-demo.yml` — демонстрація й шаблон кроку:

1. запустити бенчмарки й додати результат до історії;
2. `perfradar analyze --measurements history.csv --repo . --fail-on-alert --report report.html`;
3. завантажити звіт як артефакт.

Демо-репозиторій із навмисними регресіями описано в [`demo/README.md`](demo/README.md).

## Експерименти

Скрипти лежать у `experiments/`, результати (CSV, Markdown-таблиці, PNG, `summary.json`) — у [`experiments/results/`](experiments/results/).

```bash
perfradar ingest mozilla --annotated data/annotated      # 174 розмічені ряди
python experiments/run_detection.py                      # E1–E3
python experiments/run_ranking.py                        # E4–E5 (Mozilla; потрібна мережа, відповіді кешуються)
python demo/make_history.py && python demo/run_history.py && python experiments/run_ranking.py --dataset demo
```

| № | Що | Файл |
|---|---|---|
| E1 | Виявлення на 174 розмічених рядах Mozilla проти базових методів | `table1_detection.md` |
| E2 | Чутливість до величини регресії та шуму (синтетика) | `e2_sensitivity.md`, `e2_sensitivity.png` |
| E3 | Адаптивний поріг проти фіксованого | `e3_adaptive.md` |
| E4 | Ранжування комітів (Mozilla, демо) | `table2_ranking_*.md` |
| E5 | Абляція R(c) | `table3_ablation_*.md` |
| E6 | Демо в CI | `e6_demo.md`, `screenshots/` |

Ключові результати (докладно — у файлах вище):

- **E1** (87 тестових рядів Mozilla, M = 5): робастний CUSUM має F1 = 0,363 (затримка 5 точок, 3,5 FP/1000). Це краще за порогове правило (0,079) й онлайн-PELT (0,181), але гірше за t-тест Perfherder (0,534), E-Divisive (0,516, офлайн) і PELT (0,484, офлайн). Адаптивний поріг на цих даних не перевершив фіксований (E3: 0,363 проти 0,391).
- **E2**: зсуви ≥ 5 % при шумі 1 % виявляються з F1 ≈ 0,94–0,97 і затримкою 3 точки. Зсуви, менші за ~3·шум, свідомо не сповіщаються.
- **E4/E5** (93 тестові сповіщення Mozilla autoland, хронологічне розбиття): R(c) має Top-1 = 0,935 і MRR = 0,954 проти 0,806/0,872 в «останнього коміту» та 0,892/0,928 у «лише T». Задача легка (медіана — 3 кандидати), найбільший внесок дає ознака T.
- **E6** (демо в CI): виявлено всі 3 регресії із затримкою 3–4 коміти, і винний коміт щоразу на 1-му місці.
- **Покращення детектора** (`DOCS.md` §5.7, `experiments/results/improve_*.md`). Параметри обиралися лише на навчальній половині, а тестова запускалася один раз.
  - Покращений режим (`config/variant_improved.yaml`, оцінка шуму за MAD різниць і ширший підбір параметрів) дає F1 = 0,439 проти 0,363 у базового режиму. Різниця +0,076 [+0,033; +0,116] значуща, медіанна затримка — 2 точки. Цей режим досі гірший за Perfherder (0,534), але за жорсткого допуску M = 3 має 0,355 проти 0,012.
  - Голосування CUSUM + Perfherder (V8) має F1 = 0,546, на рівні Perfherder, і на 55 % менше хибних сповіщень.
  - Майже весь виграш дав ширший підбір параметрів; внесок нових формул у межах шуму.
- **R1**: на тих самих 185 сповіщеннях зі зростанням вікна кандидатів (3 → 17) Top-1 моделі R(c) лишається 0,93, а «останній коміт» падає до 0,70, випадковий порядок — до 0,14.
- **Зовнішня валідація на MongoDB** (`DOCS.md` §5.9, 4 050 рядів, 3 300 розмічених інженерами регресій; [Zenodo 5138516](https://zenodo.org/records/5138516)):
  - з параметрами, підібраними на Mozilla, базовий CUSUM має F1 = 0,299 проти 0,336 у Perfherder (розрив набагато менший, ніж на Mozilla); CUSUM із фіксованим порогом — 0,360, кращий за Perfherder; покращений режим V4 переноситься погано (0,180);
  - після підгонки на самих даних MongoDB: CUSUM 0,495, Perfherder 0,582;
  - **висновок:** співвідношення методів між продуктами зберігається, а оптимальні параметри — ні; для нового проєкту потрібне калібрування на його власній історії.

Правила: параметри підбираються лише на навчальній частині, seed фіксований, конфігурація кожного прогону зберігається. Якщо метод не кращий за базовий, результат так і звітується.

## Розробка

```bash
pytest                                            # тести (без мережі)
pytest --cov=perfradar --cov-report=term-missing
ruff check . && ruff format .
```

## Дані та ліцензії

- Mozilla Performance Dataset: [Zenodo 15465568](https://zenodo.org/records/15465568), CC BY 4.0. Стаття: [arXiv:2503.16332](https://arxiv.org/abs/2503.16332).
- Ряди, розмічені інженерами Mozilla: [Zenodo 20382322](https://zenodo.org/records/20382322).
- Метод Perfherder відтворено за кодом [mozilla/REALISE-Performance](https://github.com/mozilla/REALISE-Performance) (MIT).
- Коміти й еталон винного коміту для Mozilla: Treeherder REST API, hg.mozilla.org, Bugzilla REST.
- MongoDB Performance Test Result Dataset: [Zenodo 5138516](https://zenodo.org/records/5138516), CC BY 4.0 — зовнішня валідація.
- Проби CI/CD: форк [executablebooks/markdown-it-py](https://github.com/executablebooks/markdown-it-py) (MIT) з workflow `ci/github-actions/perfradar.yml` (`DOCS.md` §5.11).
- Синтетичні ряди та демо-репозиторій `textkit` генеруються кодом проєкту.

Завантажені дані та база `data/perfradar.db` до репозиторію не додаються. Код поширюється за ліцензією MIT (див. `LICENSE`).
