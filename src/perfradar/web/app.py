"""FastAPI app: pages (Jinja2 + HTMX + Plotly) and REST API. No business logic here (DOCS.md)."""

from __future__ import annotations

import hashlib
import json
import logging
import math
import threading
import traceback
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    JSONResponse,
    RedirectResponse,
    Response,
)
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from perfradar import __version__, service
from perfradar.config import PROJECT_ROOT, load_config
from perfradar.report import render
from perfradar.storage import db, repo

log = logging.getLogger(__name__)

HERE = Path(__file__).resolve().parent
POSITIVE_KINDS = {"mean", "mean_variance", "true_positive"}
EXAMPLES = PROJECT_ROOT / "examples"
RESULTS = PROJECT_ROOT / "experiments" / "results"
MAX_UPLOAD = 20 * 1024 * 1024
HTMX_CDN = "https://cdnjs.cloudflare.com/ajax/libs/htmx/1.9.12/htmx.min.js"
PARAM_FIELDS = [
    ("window", "W — базове вікно", int),
    ("k", "k — допустиме відхилення", float),
    ("h0", "h0 — базовий поріг CUSUM", float),
    ("lam", "λ — вплив шуму на поріг", float),
    ("alpha", "α — рівень значущості", float),
    ("delta_min", "δ — мінімальний ефект", float),
]


class Jobs:
    """Background experiment runs (one at a time), status polled via HTMX."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.state: dict[str, Any] = {"status": "idle", "kind": None, "log": [], "error": None}

    def start(self, kind: str, fn) -> bool:
        with self.lock:
            if self.state["status"] == "running":
                return False
            self.state = {
                "status": "running",
                "kind": kind,
                "log": [],
                "error": None,
                "started": datetime.now(UTC).isoformat(),
            }

        def progress(msg: str) -> None:
            self.state["log"] = (self.state["log"] + [str(msg)])[-20:]

        def target() -> None:
            try:
                fn(progress)
                self.state["status"] = "done"
            except Exception as e:  # pragma: no cover - surfaced in UI
                log.exception("experiment failed")
                self.state["status"] = "error"
                self.state["error"] = f"{e}\n{traceback.format_exc(limit=3)}"
            self.state["finished"] = datetime.now(UTC).isoformat()

        threading.Thread(target=target, daemon=True).start()
        return True


def _fmt(v, d=3):
    if v is None or (isinstance(v, float) and (math.isnan(v) or math.isinf(v))):
        return "—"
    return f"{v:.{d}f}"


def load_summary() -> dict[str, Any]:
    p = RESULTS / "summary.json"
    if not p.exists():
        return {}
    try:
        return json.loads(p.read_text())
    except json.JSONDecodeError:
        return {}


def landing_numbers(summary: dict) -> list[dict[str, str]]:
    """Key numbers for the landing page — only values that exist in experiments/results."""
    out = []
    e1 = summary.get("e1", {}).get("rows", [])
    ours = next((r for r in e1 if r.get("method") == "robust_cusum"), None)
    if ours:
        out.append(
            {
                "value": _fmt(ours.get("f1"), 2),
                "label": "F1 виявлення",
                "hint": f"{summary['e1']['meta'].get('n_test')} тестових рядів Mozilla",
            }
        )
        if ours.get("delay_median") is not None:
            out.append(
                {
                    "value": f"{ours['delay_median']:.0f}",
                    "label": "медіанна затримка, точок",
                    "hint": "від зміни до сповіщення",
                }
            )
        out.append(
            {
                "value": _fmt(ours.get("fp_per_1000"), 1),
                "label": "хибних сповіщень / 1000 точок",
                "hint": "тестова частина",
            }
        )
    for key in ("e4_mozilla", "e4_demo"):
        rows = summary.get(key, {}).get("rows", [])
        fitted = next((r for r in rows if r.get("method") == "risk_fitted"), None)
        if fitted:
            out.append(
                {
                    "value": f"{100 * fitted['top3']:.0f} %",
                    "label": "винний коміт у топ-3",
                    "hint": "Mozilla" if key == "e4_mozilla" else "демо-репозиторій",
                }
            )
            break
    return out


STATIC_SERIES_PER_SOURCE = 12


def series_slug(series_id: str) -> str:
    """File-safe name of a series page in the static export (ids may hold '/', ':' and '{}')."""
    return hashlib.sha1(series_id.encode("utf-8")).hexdigest()[:12]


def create_app(db_path: str | None = None, static: bool = False) -> FastAPI:
    """``static=True`` renders the pages for ``scripts/export_static.py``: no forms, no HTMX
    calls, series pages addressed by slug with the method comparison precomputed."""
    app = FastAPI(
        title="PerfRadar API",
        version=__version__,
        description="Раннє виявлення регресій продуктивності та ранжування комітів.",
    )
    templates = Jinja2Templates(directory=[str(HERE / "templates"), str(render.HERE / "templates")])
    templates.env.filters["fmt"] = _fmt
    templates.env.filters["pval"] = render._pval
    templates.env.globals.update(
        htmx_cdn=HTMX_CDN, plotly_cdn=render.PLOTLY_CDN, version=__version__, static_site=static
    )

    def series_href(series_id: str) -> str:
        if static:
            return f"/series/{series_slug(series_id)}/"
        return "/series/" + quote(series_id, safe="/")

    templates.env.globals["series_href"] = series_href
    app.mount("/static", StaticFiles(directory=str(HERE / "static")), name="static")
    jobs = Jobs()
    app.state.jobs = jobs

    def conn():
        return db.connect(db_path)

    def page(request: Request, name: str, status_code: int = 200, **ctx) -> HTMLResponse:
        ctx.setdefault("active", name.split(".")[0])
        return templates.TemplateResponse(request, name, ctx, status_code=status_code)

    async def read_upload(f: UploadFile | None, label: str) -> bytes | None:
        if f is None or not f.filename:
            return None
        data = await f.read(MAX_UPLOAD + 1)
        if len(data) > MAX_UPLOAD:
            raise service.IngestError(f"{label}: файл більший за 20 МБ")
        if not data.strip():
            raise service.IngestError(f"{label}: файл порожній")
        return data

    def overrides_from_form(form: dict[str, Any]) -> dict:
        det = {}
        for key, _, typ in PARAM_FIELDS:
            v = form.get(key)
            if v not in (None, ""):
                try:
                    det[key] = typ(v)
                except ValueError as e:
                    raise service.IngestError(f"Параметр {key}: некоректне число «{v}»") from e
        if det.get("window") is not None:
            det["min_history"] = min(load_config().detector.min_history, det["window"])
        return {"detector": det} if det else {}

    # ------------------------------------------------------------ pages

    @app.get("/", response_class=HTMLResponse, include_in_schema=False)
    def landing(request: Request):
        return page(
            request,
            "landing.html.j2",
            numbers=landing_numbers(load_summary()),
            cfg=load_config(),
            active="home",
        )

    @app.get("/analyze", response_class=HTMLResponse, include_in_schema=False)
    def analyze_form(request: Request):
        return page(
            request,
            "analyze.html.j2",
            fields=PARAM_FIELDS,
            defaults=load_config().detector.model_dump(),
            errors=[],
            form={},
        )

    @app.post("/analyze", include_in_schema=False)
    async def analyze_submit(
        request: Request,
        measurements: UploadFile | None = File(None),
        commits: UploadFile | None = File(None),
        components: UploadFile | None = File(None),
        use_example: str = Form(""),
    ):
        form = dict(await request.form())
        form = {k: v for k, v in form.items() if isinstance(v, str)}
        try:
            if use_example:
                res = _run_example(conn())
            else:
                m = await read_upload(measurements, "Вимірювання")
                if m is None:
                    raise service.IngestError("Завантажте файл вимірювань (measurements.csv)")
                res = service.analyze_files(
                    m,
                    measurements.filename,
                    commits=await read_upload(commits, "Коміти"),
                    components=await read_upload(components, "Компоненти"),
                    overrides=overrides_from_form(form),
                    conn=conn(),
                )
        except (service.IngestError, ValueError) as e:
            return page(
                request,
                "analyze.html.j2",
                fields=PARAM_FIELDS,
                defaults=load_config().detector.model_dump(),
                errors=[str(e)],
                form=form,
                status_code=422,
            )
        return RedirectResponse(f"/runs/{res.run_id}", status_code=303)

    @app.get("/demo", include_in_schema=False)
    def demo():
        c = conn()
        existing = [r for r in repo.list_runs(c, "analyze") if (r.get("params") or {}).get("demo")]
        if existing:
            return RedirectResponse(f"/runs/{existing[0]['id']}", status_code=303)
        res = _run_example(c)
        return RedirectResponse(f"/runs/{res.run_id}", status_code=303)

    @app.get("/runs", response_class=HTMLResponse, include_in_schema=False)
    def runs_page(request: Request):
        return page(request, "runs.html.j2", runs=service.list_runs(conn()))

    @app.get("/runs/{run_id}", response_class=HTMLResponse, include_in_schema=False)
    def run_page(request: Request, run_id: str):
        res = service.get_result(run_id, conn())
        if res is None:
            raise HTTPException(404, "Прогін не знайдено")
        return page(request, "run.html.j2", vm=render.view_model(res), active="runs")

    @app.get("/runs/{run_id}/report.html", include_in_schema=False)
    def run_report_download(run_id: str):
        res = service.get_result(run_id, conn())
        if res is None:
            raise HTTPException(404, "Прогін не знайдено")
        return Response(
            render.render_html(res),
            media_type="text/html; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="perfradar-{run_id}.html"'},
        )

    @app.get("/runs/{run_id}/result.json", include_in_schema=False)
    def run_json_download(run_id: str):
        res = service.get_result(run_id, conn())
        if res is None:
            raise HTTPException(404, "Прогін не знайдено")
        return Response(
            render.render_json(res),
            media_type="application/json",
            headers={"Content-Disposition": f'attachment; filename="perfradar-{run_id}.json"'},
        )

    @app.get("/series", response_class=HTMLResponse, include_in_schema=False)
    def series_page(request: Request, q: str = "", source: str = "", page_no: int = 0):
        c = conn()
        rows = repo.list_series(c, source or None, q or None, limit=50, offset=50 * page_no)
        sources = [r[0] for r in c.execute("SELECT source, COUNT(*) FROM series GROUP BY source")]
        if static:
            rows = [
                r
                for src in sources
                for r in repo.list_series(c, src, limit=STATIC_SERIES_PER_SOURCE)
            ]
        counts = dict(c.execute("SELECT source, COUNT(*) FROM series GROUP BY source").fetchall())
        ctx = dict(rows=rows, q=q, source=source, sources=sources, counts=counts, page_no=page_no)
        if request.headers.get("HX-Request"):
            return page(request, "_series_rows.html.j2", **ctx)
        return page(request, "series.html.j2", **ctx)

    @app.get(
        "/series/{series_id:path}/detect", response_class=HTMLResponse, include_in_schema=False
    )
    def series_detect(request: Request, series_id: str):
        try:
            d = service.detect_series(series_id, conn=conn())
        except KeyError:
            raise HTTPException(404, "Ряд не знайдено") from None
        return page(request, "_series_compare.html.j2", d=d, chart=_compare_chart(d))

    @app.get("/series/{series_id:path}", response_class=HTMLResponse, include_in_schema=False)
    def series_view(request: Request, series_id: str):
        c = conn()
        s = repo.get_series(c, series_id)
        if s is None:
            raise HTTPException(404, "Ряд не знайдено")
        values = [m.value for m in repo.get_measurements(c, series_id)]
        ann = repo.get_annotations(c, series_id)
        pos = sorted({a[0] for a in ann if 0 <= a[0] < len(values) and a[2] in POSITIVE_KINDS})
        neg = sorted({a[0] for a in ann if 0 <= a[0] < len(values) and a[2] == "false_positive"})
        marks = []
        if pos:
            marks.append({"x": pos, "name": "Розмітка: зміна", "symbol": "triangle-up"})
        if neg:
            marks.append(
                {"x": neg, "name": "Розмітка: хибна", "symbol": "circle-open", "color": "#6b7280"}
            )
        chart = {
            "values": values,
            "y_title": f"Значення{', ' + s.unit if s.unit else ''}",
            "marks": marks,
        }
        ctx = {}
        if static:
            d = service.detect_series(series_id, conn=c)
            ctx = {"d": d, "chart_cmp": _compare_chart(d)}
        return page(
            request,
            "series_view.html.j2",
            s=s,
            n=len(values),
            n_ann=len(ann),
            chart=json.dumps(chart),
            active="series",
            **ctx,
        )

    @app.get("/experiments", response_class=HTMLResponse, include_in_schema=False)
    def experiments_page(request: Request):
        return page(
            request,
            "experiments.html.j2",
            summary=load_summary(),
            job=jobs.state,
            e2_png=(RESULTS / "e2_sensitivity.png").exists(),
        )

    @app.get("/experiments/status", response_class=HTMLResponse, include_in_schema=False)
    def experiments_status(request: Request):
        return page(request, "_job_status.html.j2", job=jobs.state)

    @app.post("/experiments/{kind}", response_class=HTMLResponse, include_in_schema=False)
    def experiments_start(request: Request, kind: str):
        _start_job(kind)
        return page(request, "_job_status.html.j2", job=jobs.state)

    @app.get("/results/{name}", include_in_schema=False)
    def results_file(name: str):
        p = (RESULTS / name).resolve()
        if p.parent != RESULTS.resolve() or not p.exists():
            raise HTTPException(404)
        return FileResponse(p)

    @app.get("/about", include_in_schema=False)
    def about():
        return RedirectResponse("/#method", status_code=301)

    # ------------------------------------------------------------ helpers

    def _run_example(c):
        res = service.analyze_files(
            EXAMPLES / "measurements.csv",
            "measurements.csv (приклад)",
            commits=EXAMPLES / "commits.json",
            components=EXAMPLES / "components.yaml",
            conn=c,
        )
        run = repo.get_run(c, res.run_id)
        params = dict(run["params"])
        params["demo"] = True
        c.execute("UPDATE runs SET params=? WHERE id=?", (json.dumps(params), res.run_id))
        c.commit()
        return res

    def _start_job(kind: str) -> bool:
        if kind == "detection":
            fn = lambda p: service.run_experiment("detection", progress=p)  # noqa: E731
        elif kind == "sensitivity":
            fn = lambda p: service.run_experiment("sensitivity")  # noqa: E731
        elif kind in ("ranking", "ranking-demo"):
            ds = "demo" if kind == "ranking-demo" else "mozilla"
            fn = lambda p: service.run_experiment("ranking", dataset=ds, progress=p)  # noqa: E731
        else:
            raise HTTPException(404, f"Невідомий експеримент: {kind}")
        return jobs.start(kind, fn)

    # ------------------------------------------------------------ REST API

    api = APIRouter(prefix="/api", tags=["api"])

    @api.post("/analyze", summary="Аналіз файлу вимірювань")
    async def api_analyze(
        measurements: UploadFile = File(..., description="CSV/JSON вимірювань"),
        commits: UploadFile | None = File(None),
        components: UploadFile | None = File(None),
        params: str | None = Form(None, description='JSON, напр. {"detector": {"h0": 5}}'),
    ):
        try:
            overrides = json.loads(params) if params else None
            res = service.analyze_files(
                await read_upload(measurements, "measurements") or b"",
                measurements.filename,
                commits=await read_upload(commits, "commits"),
                components=await read_upload(components, "components"),
                overrides=overrides,
                conn=conn(),
            )
        except (service.IngestError, json.JSONDecodeError, ValueError) as e:
            return JSONResponse({"error": str(e)}, status_code=422)
        return {"run_id": res.run_id, "n_alerts": res.n_alerts, "url": f"/runs/{res.run_id}"}

    @api.get("/runs", summary="Список прогонів")
    def api_runs():
        return service.list_runs(conn())

    @api.get("/runs/{run_id}", summary="Сповіщення та ранжування прогону")
    def api_run(run_id: str):
        res = service.get_result(run_id, conn())
        if res is None:
            raise HTTPException(404, "run not found")
        return JSONResponse(json.loads(render.render_json(res)))

    @api.get("/runs/{run_id}/report", summary="HTML-звіт", response_class=HTMLResponse)
    def api_run_report(run_id: str):
        res = service.get_result(run_id, conn())
        if res is None:
            raise HTTPException(404, "run not found")
        return HTMLResponse(render.render_html(res))

    @api.get("/series", summary="Список рядів")
    def api_series(
        source: str | None = None, q: str | None = None, limit: int = 100, offset: int = 0
    ):
        return repo.list_series(conn(), source, q, min(limit, 1000), offset)

    @api.get("/series/{series_id:path}", summary="Точки ряду")
    def api_series_points(series_id: str):
        c = conn()
        s = repo.get_series(c, series_id)
        if s is None:
            raise HTTPException(404, "series not found")
        ms = repo.get_measurements(c, series_id)
        return {
            "id": s.id,
            "name": s.name,
            "source": s.source,
            "unit": s.unit,
            "higher_is_worse": s.higher_is_worse,
            "points": [
                {
                    "idx": m.idx,
                    "revision": m.revision,
                    "timestamp": m.timestamp.isoformat() if m.timestamp else None,
                    "value": m.value,
                }
                for m in ms
            ],
        }

    @api.post("/experiments/{kind}", summary="Запуск експерименту у фоні")
    def api_experiment(kind: str):
        started = _start_job(kind)
        return JSONResponse({"started": started, **jobs.state}, status_code=202 if started else 409)

    @api.get("/experiments/status", summary="Статус фонового експерименту")
    def api_experiment_status():
        return jobs.state

    app.include_router(api)

    @app.exception_handler(404)
    async def not_found(request: Request, exc):
        if request.url.path.startswith("/api"):
            return JSONResponse({"error": getattr(exc, "detail", "not found")}, status_code=404)
        return templates.TemplateResponse(
            request,
            "error.html.j2",
            {"message": getattr(exc, "detail", "Сторінку не знайдено"), "active": ""},
            status_code=404,
        )

    return app


def _compare_chart(d: dict) -> str:
    colors = {
        "robust_cusum": "#c2362b",
        "threshold": "#8a3ffc",
        "perfherder": "#d0620b",
        "pelt_offline": "#12857a",
    }
    names = {
        "robust_cusum": "Робастний CUSUM",
        "threshold": "Порогове правило",
        "perfherder": "t-тест Perfherder",
        "pelt_offline": "PELT (офлайн)",
    }
    marks = []
    for m, alerts in d["methods"].items():
        if alerts:
            marks.append(
                {
                    "x": [a["t_alarm"] for a in alerts],
                    "name": names.get(m, m),
                    "color": colors.get(m),
                    "symbol": "x" if m != "robust_cusum" else "diamond",
                }
            )
    ann = sorted(
        {a[0] for a in d["annotations"] if 0 <= a[0] < len(d["values"]) and a[2] in POSITIVE_KINDS}
    )
    if ann:
        marks.append({"x": ann, "name": "Розмітка", "symbol": "triangle-up", "color": "#6b7280"})
    spec = {
        "values": d["values"],
        "median": d["trace"]["median"],
        "s": d["trace"]["s"],
        "h": d["trace"]["h"],
        "alerts": [
            {"tau": a["tau"], "t_alarm": a["t_alarm"]} for a in d["methods"]["robust_cusum"]
        ],
        "marks": marks,
    }
    return json.dumps(spec)
