"""Typer CLI — thin wrapper over perfradar.service (plan §7)."""

from __future__ import annotations

import logging
import os
import sys
from pathlib import Path

import typer

from perfradar.storage import db

app = typer.Typer(help="PerfRadar — раннє виявлення регресій продуктивності.", no_args_is_help=True)
ingest_app = typer.Typer(help="Завантаження даних у БД.", no_args_is_help=True)
exp_app = typer.Typer(
    help="Експерименти (результати в experiments/results/).", no_args_is_help=True
)
app.add_typer(ingest_app, name="ingest")
app.add_typer(exp_app, name="experiment")


def _fail(msg: str, code: int = 2) -> None:
    typer.secho(f"Помилка: {msg}", fg=typer.colors.RED, err=True)
    raise typer.Exit(code)


@app.callback()
def main(
    verbose: bool = typer.Option(False, "--verbose", "-v", help="Детальне логування"),
    db_path: Path = typer.Option(
        None, "--db", help="Шлях до SQLite (за замовч. data/perfradar.db)"
    ),
) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(levelname)s %(name)s: %(message)s",
    )
    if db_path:
        os.environ["PERFRADAR_DB"] = str(db_path)


@app.command("init-db")
def init_db() -> None:
    """Створити або оновити схему SQLite."""
    conn = db.connect()
    path = conn.execute("PRAGMA database_list").fetchone()[2]
    typer.echo(f"Database ready: {path}")


# ------------------------------------------------------------------ ingest


@ingest_app.command("csv")
def ingest_csv(
    measurements: Path = typer.Option(..., exists=True, dir_okay=False),
    commits: Path = typer.Option(None, exists=True, dir_okay=False),
    repo: Path = typer.Option(None, exists=True, file_okay=False),
    components: Path = typer.Option(None, exists=True, dir_okay=False),
) -> None:
    """Зберегти ряди з файлу в БД (без аналізу)."""
    from perfradar import service

    try:
        ids = service.ingest_csv(measurements, measurements.name)
        if commits:
            from perfradar.ingest.csv_json import load_commits
            from perfradar.storage import repo as r

            conn = db.connect()
            r.upsert_commits(conn, load_commits(commits))
            conn.commit()
    except service.IngestError as e:
        _fail(str(e))
    typer.echo(f"Збережено рядів: {len(ids)}")
    if repo or components:
        typer.echo("Підказка: --repo і --components використовуються командою analyze.")


@ingest_app.command("mozilla")
def ingest_mozilla(
    annotated: Path = typer.Option(
        None, help="Каталог розпакованого dataset.zip (Zenodo 20382322)"
    ),
    alerts: Path = typer.Option(None, help="alerts_data.csv (Zenodo 15465568) — для ранжування"),
    bugs: Path = typer.Option(
        None, help="bugs_data.csv (не обов'язково; баги беруться з Bugzilla)"
    ),
    timeseries: Path = typer.Option(None, help="timeseries-data.zip або розпакований каталог"),
    limit: int = typer.Option(None, help="Обмежити кількість рядів/сповіщень"),
) -> None:
    """Завантажити дані Mozilla: розмічені ряди та/або набір для ранжування."""
    from perfradar import service

    if not annotated and not alerts:
        _fail("вкажіть --annotated DIR або --alerts FILE --timeseries ZIP")
    if alerts:
        root = alerts.parent
        ts_dir = root / "timeseries-data"
        if timeseries and timeseries.suffix == ".zip" and not ts_dir.exists():
            import zipfile

            typer.echo("Розпаковую timeseries-data.zip (лише зовнішній архів)...")
            with zipfile.ZipFile(timeseries) as z:
                for n in z.namelist():
                    if n.endswith(".zip") and "MACOSX" not in n:
                        z.extract(n, root)
        os.environ.setdefault("PERFRADAR_DATA", str(root.parent))
    out = service.ingest_mozilla(annotated, limit, build_ranking=bool(alerts))
    for k, v in out.items():
        typer.echo(f"{k}: {v}")


@ingest_app.command("mongodb")
def ingest_mongodb(
    root: Path = typer.Option(
        None, help="Розпакований mongodb_performance_results (Zenodo 5138516)"
    ),
    limit: int = typer.Option(None, help="Обмежити кількість рядів"),
) -> None:
    """Завантажити ряди MongoDB з розміткою інженерів (true/false positive)."""
    from perfradar import service

    for k, v in service.ingest_mongodb(root, limit).items():
        typer.echo(f"{k}: {v}")


@ingest_app.command("synthetic")
def ingest_synthetic(n_series: int = 200, seed: int = 42) -> None:
    """Згенерувати синтетичні ряди з відомими регресіями."""
    from perfradar import service

    n = service.ingest_synthetic(n_series, seed)
    typer.echo(f"Синтетичних рядів: {n} (seed={seed})")


# ------------------------------------------------------------------ analyze


@app.command()
def analyze(
    measurements: Path = typer.Option(..., exists=True, dir_okay=False, help="CSV/JSON вимірювань"),
    commits: Path = typer.Option(None, exists=True, dir_okay=False, help="commits.json"),
    repo: Path = typer.Option(None, exists=True, file_okay=False, help="Локальний git-репозиторій"),
    components: Path = typer.Option(None, exists=True, dir_okay=False, help="components.yaml"),
    config: Path = typer.Option(None, exists=True, dir_okay=False, help="YAML з параметрами"),
    series: str = typer.Option(None, help="Аналізувати лише цей ряд"),
    report: Path = typer.Option(None, help="Записати HTML-звіт"),
    json_out: Path = typer.Option(None, "--json", help="Записати JSON-результат"),
    repo_url: str = typer.Option(None, help="URL репозиторію для посилань на коміти у звіті"),
    fail_on_alert: bool = typer.Option(False, help="Код виходу 1, якщо є сповіщення (для CI)"),
    source: str = typer.Option("upload", help="Мітка джерела (upload | ci)"),
) -> None:
    """Виявити регресії та (за наявності комітів) ранжувати підозрілі коміти."""
    from perfradar import service
    from perfradar.report.render import write_report

    if commits and repo:
        _fail("вкажіть лише один із --commits або --repo")
    try:
        res = service.analyze_files(
            measurements,
            measurements.name,
            commits=commits,
            repo_path=repo,
            components=components,
            config_path=config,
            series_filter=series,
            source=source,
            repo_url=repo_url,
        )
    except service.IngestError as e:
        _fail(str(e))
    _print_summary(res)
    write_report(res, report, json_out)
    if report:
        typer.echo(f"HTML-звіт: {report}")
    if json_out:
        typer.echo(f"JSON: {json_out}")
    if fail_on_alert and res.n_alerts:
        typer.secho(f"Виявлено регресій: {res.n_alerts}", fg=typer.colors.RED, err=True)
        raise typer.Exit(1)


def _print_summary(res) -> None:
    for w in res.warnings:
        typer.secho(f"! {w}", fg=typer.colors.YELLOW)
    typer.echo(f"Прогін {res.run_id}: рядів {len(res.series)}, сповіщень {res.n_alerts}")
    if not res.n_alerts:
        typer.secho("Регресій не виявлено.", fg=typer.colors.GREEN)
        return
    hdr = f"{'ряд':<28} {'τ̂':>5} {'t_alarm':>7} {'ефект':>8} {'p-value':>9}  топ-3 коміти"
    typer.echo(hdr)
    typer.echo("-" * len(hdr))
    for s in res.series:
        for a in s.alerts:
            top = ", ".join(r.commit.hash[:8] for r in a.ranking[:3]) or "—"
            typer.echo(
                f"{s.series.name[:28]:<28} {a.alert.tau:>5} {a.alert.t_alarm:>7} "
                f"{100 * a.alert.effect:>+7.1f}% {a.alert.p_value:>9.2e}  {top}"
            )


@app.command()
def report(
    run_id: str = typer.Argument(...),
    out: Path = typer.Option(Path("report.html"), "--out"),
    json_out: Path = typer.Option(None, "--json"),
) -> None:
    """Згенерувати звіт для збереженого прогону."""
    from perfradar import service
    from perfradar.report.render import write_report

    res = service.get_result(run_id)
    if res is None:
        _fail(f"прогін {run_id} не знайдено")
    write_report(res, out, json_out)
    typer.echo(f"HTML-звіт: {out}")


# ------------------------------------------------------------------ experiments


@exp_app.command("detection")
def exp_detection(
    split: float = 0.5,
    seed: int = 42,
    methods: str = typer.Option("all", help="all або перелік через кому"),
    sensitivity: bool = typer.Option(True, help="Також E2 (синтетика)"),
) -> None:
    """E1–E3: виявлення на розмічених рядах Mozilla + чутливість на синтетиці."""
    from perfradar import service

    names = None if methods == "all" else [m.strip() for m in methods.split(",") if m.strip()]
    try:
        res = service.run_experiment(
            "detection", seed=seed, ratio=split, method_names=names, progress=typer.echo
        )
    except RuntimeError as e:
        _fail(str(e))
    for r in res["rows"]:
        typer.echo(
            f"{r['method']:<14} P={r['precision']:.3f} R={r['recall']:.3f} F1={r['f1']:.3f} "
            f"delay={r['delay_median']} FP/1000={r['fp_per_1000']:.2f}"
        )
    if sensitivity:
        service.run_experiment("sensitivity", seed=seed)
        typer.echo("E2: experiments/results/e2_sensitivity.*")


@exp_app.command("ranking")
def exp_ranking(
    ablation: bool = typer.Option(True, help="Абляція (таблиця 3) — завжди рахується"),
    dataset: str = typer.Option("mozilla", help="mozilla | demo"),
) -> None:
    """E4–E5: ранжування комітів та абляція."""
    from perfradar import service

    res = service.run_experiment("ranking", dataset=dataset)
    for r in res["rows"]:
        typer.echo(
            f"{r['method']:<14} top1={r['top1']:.3f} top3={r['top3']:.3f} "
            f"top5={r['top5']:.3f} MRR={r['mrr']:.3f}"
        )
    if ablation:
        for r in res["ablation"]:
            typer.echo(f"{r['variant']:<14} top3={r['top3']:.3f} MRR={r['mrr']:.3f}")


# ------------------------------------------------------------------ web


@app.command()
def serve(host: str = "127.0.0.1", port: int = 8000, reload: bool = False) -> None:
    """Запустити вебінтерфейс і REST API."""
    import uvicorn

    typer.echo(f"PerfRadar: http://{host}:{port}  (API: /docs)")
    uvicorn.run("perfradar.web.app:create_app", host=host, port=port, reload=reload, factory=True)


def run() -> None:  # pragma: no cover
    app(prog_name="perfradar")


if __name__ == "__main__":  # pragma: no cover
    sys.exit(app())
