# PerfRadar

**Інформаційна технологія раннього виявлення регресій продуктивності програмних систем.**

PerfRadar аналізує часові ряди результатів тестів продуктивності (бенчмарків), якомога раніше виявляє регресію (стійке погіршення) і ранжує коміти, які найімовірніше її спричинили.

> Статус: **у розробці.** Нижче описано цільову функціональність згідно з технічним планом ([`PerfRadar_TECH_PLAN.md`](PerfRadar_TECH_PLAN.md)). Розділ «Результати» буде заповнено після завершення експериментів.

Проєкт виконується в межах магістерської роботи (Ужгородський національний університет, 2026).

## Можливості

- **Робастний CUSUM-детектор.** Порівнює нові вимірювання з медіаною та MAD базового вікна. Поріг адаптується до рівня шуму ряду. Кожну знайдену зміну підтверджує критерій Манна–Вітні та мінімальна величина ефекту.
- **Ранжування комітів-кандидатів** за моделлю ризику
  `R(c) = w₁·T + w₂·F + w₃·H + w₄·D`, де T — часова близькість, F — структурна релевантність (зачеплені компоненти), H — історичний ризик файлів, D — характеристики змін (розмір, розкид, ризиковані патерни). Для кожного коміту показується внесок кожної ознаки.
- **Порівняння з базовими методами:** порогове правило, t-тест у стилі Perfherder, PELT, E-Divisive.
- **Три інтерфейси над одним ядром:** CLI, вебінтерфейс із REST API та крок для GitHub Actions.
- **Самодостатній HTML-звіт** з інтерактивними графіками (Plotly).

## Встановлення

Потрібен Python 3.11 або новіший.

```bash
git clone https://github.com/srudentVVVV/perfradar.git
cd perfradar
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
perfradar init-db
```

## Швидкий старт

### CLI

```bash
# Аналіз власних даних із ранжуванням комітів
perfradar analyze --measurements examples/measurements.csv \
                  --commits examples/commits.json \
                  --report report.html

# Коміти з локального git-репозиторію
perfradar analyze --measurements bench.csv --repo ../my-project --report report.html

# Для CI: код виходу 1, якщо виявлено регресію
perfradar analyze --measurements bench.csv --fail-on-alert
```

Решта команд:

```bash
perfradar ingest csv       --measurements FILE [--commits FILE | --repo PATH] [--components FILE]
perfradar ingest mozilla   --annotated DIR | --alerts FILE --bugs FILE --timeseries ZIP [--limit N]
perfradar ingest synthetic --n-series 200 --seed 42
perfradar experiment detection [--split 0.5 --seed 42] [--methods all]
perfradar experiment ranking   [--ablation]
perfradar report RUN_ID --out report.html
perfradar serve            [--host 127.0.0.1 --port 8000]
```

### Вебінтерфейс

```bash
perfradar serve
```

Відкрийте http://127.0.0.1:8000. Сторінка `/analyze` приймає файли та запускає аналіз. На `/runs` зібрано попередні прогони. Документація REST API доступна на `/docs`.

## Формати вхідних даних

**Вимірювання** (`measurements.csv`, обов'язковий):

```csv
series,revision,timestamp,value
parse_json,a1b2c3d,2026-11-01T10:00:00Z,123.4
parse_json,e4f5g6h,2026-11-01T12:00:00Z,121.9
```

В одному файлі може бути кілька тестів (`series`). Також підтримуються JSON-масив із тими самими полями та JSON-вивід `pytest-benchmark`.

**Коміти** (необов'язкові; без них виконується лише виявлення):
- `commits.json` — масив об'єктів, мінімум `hash`, `timestamp`, `files`;
- або `--repo <шлях>` — коміти видобуваються з локального репозиторію.

**Мапінг компонентів** (`components.yaml`, необов'язковий; використовується для ознаки F):

```yaml
parse_json: ["src/parser/", "src/json/"]
render_page: ["src/render/"]
```

Параметри детектора та ранжувальника за замовчуванням задано в `config/default.yaml`.

## Інтеграція з GitHub Actions

Шаблон workflow лежить у `.github/workflows/perf-demo.yml`. Він запускає бенчмарки, додає результати до історії, викликає `perfradar analyze --fail-on-alert --report report.html` і публікує звіт як артефакт.

## Розробка

```bash
pytest                                            # тести (без доступу до мережі)
pytest --cov=perfradar --cov-report=term-missing  # покриття
ruff check . && ruff format .                     # лінтер і форматування
```

Експерименти для розділу 3 роботи лежать у `experiments/`, а їхні результати зберігаються в `experiments/results/`.

## Дані

- Mozilla Performance Dataset: [Zenodo 15465568](https://zenodo.org/records/15465568), ліцензія CC BY 4.0. Опис — [arXiv:2503.16332](https://arxiv.org/abs/2503.16332).
- Вручну розмічені ряди (174): [Zenodo 20382322](https://zenodo.org/records/20382322).
- Відтворення методу Mozilla: [mozilla/REALISE-Performance](https://github.com/mozilla/REALISE-Performance).

Завантажені дані та база `data/perfradar.db` до репозиторію не додаються.

## Ліцензія

Код поширюється за ліцензією MIT. Дані Mozilla — за ліцензією CC BY 4.0.
