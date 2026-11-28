"""HTML/JSON report (DOCS.md). The same view model is used by the web page /runs/{id}."""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

from jinja2 import Environment, FileSystemLoader, select_autoescape

from perfradar.service import AnalysisResult, SeriesResult

HERE = Path(__file__).resolve().parent
STATIC = HERE.parent / "web" / "static"
PLOTLY_CDN = "https://cdn.jsdelivr.net/npm/plotly.js-dist-min@2.35.2/plotly.min.js"
TOP_N = 10


def _clean(v):
    if isinstance(v, float) and (math.isnan(v) or math.isinf(v)):
        return None
    return v


def chart_spec(s: SeriesResult, max_points: int | None = None) -> dict[str, Any]:
    return {
        "values": [round(v, 6) for v in s.values],
        "revisions": [(r or "")[:12] for r in s.revisions],
        "median": [_clean(v) for v in s.trace.to_dict()["median"]],
        "s": [_clean(v) for v in s.trace.to_dict()["s"]],
        "h": [_clean(v) for v in s.trace.to_dict()["h"]],
        "alerts": [{"tau": a.alert.tau, "t_alarm": a.alert.t_alarm} for a in s.alerts],
        "y_title": f"Значення{', ' + s.series.unit if s.series.unit else ''}",
    }


def commit_url(repo_url: str | None, h: str) -> str | None:
    if not repo_url:
        return None
    base = repo_url.rstrip("/")
    if "hg.mozilla.org" in base:
        return f"{base}/rev/{h}"
    return f"{base}/commit/{h}"


def explain(components: dict[str, float]) -> str:
    """Short Ukrainian explanation of the dominant features of a ranked commit."""
    names = {
        "T": "змінено безпосередньо перед погіршенням",
        "F": "зачіпає код компонента тесту",
        "H": "файли раніше спричиняли регресії",
        "D": "великі або ризиковані зміни (цикли, алокації, I/O)",
    }
    strong = [
        k for k, v in sorted(components.items(), key=lambda kv: -(kv[1] or 0)) if (v or 0) >= 0.6
    ]
    if not strong:
        return "жодна ознака не домінує"
    return "; ".join(names[k] for k in strong[:3])


def view_model(res: AnalysisResult) -> dict[str, Any]:
    series = []
    for s in res.series:
        alerts = []
        for a in s.alerts:
            ranking = []
            for r in a.ranking[:TOP_N]:
                ranking.append(
                    {
                        "rank": r.rank,
                        "hash": r.commit.hash,
                        "short": r.commit.hash[:10],
                        "url": commit_url(res.repo_url, r.commit.hash),
                        "message": (r.commit.message or "").splitlines()[0][:160]
                        if r.commit.message
                        else "",
                        "author": r.commit.author,
                        "timestamp": r.commit.timestamp.strftime("%Y-%m-%d %H:%M")
                        if r.commit.timestamp
                        else "",
                        "files": r.commit.files[:4],
                        "n_files": len(r.commit.files),
                        "lines": f"+{r.commit.lines_added} / −{r.commit.lines_deleted}",
                        "score": r.score,
                        "components": {k: (v or 0.0) for k, v in r.components.items()},
                        "why": explain(r.components),
                    }
                )
            alerts.append(
                {
                    "id": a.id,
                    "tau": a.alert.tau,
                    "t_alarm": a.alert.t_alarm,
                    "delay": a.alert.t_alarm - a.alert.tau,
                    "effect_pct": 100 * a.alert.effect,
                    "p_value": a.alert.p_value,
                    "method": a.alert.method,
                    "revision_tau": (s.revisions[a.alert.tau] or "—")
                    if a.alert.tau < len(s.revisions)
                    else "—",
                    "n_candidates": a.n_candidates,
                    "ranking": ranking,
                }
            )
        series.append(
            {
                "id": s.series.id,
                "name": s.series.name,
                "n": len(s.values),
                "unit": s.series.unit,
                "higher_is_worse": s.series.higher_is_worse,
                "alerts": alerts,
                "chart": json.dumps(chart_spec(s), ensure_ascii=False, separators=(",", ":")),
            }
        )
    series.sort(key=lambda x: (-len(x["alerts"]), x["name"]))
    det = res.params.get("config", {}).get("detector", {})
    return {
        "run_id": res.run_id,
        "created": res.created_at.strftime("%Y-%m-%d %H:%M UTC"),
        "input_name": res.input_name or "—",
        "n_series": len(res.series),
        "n_alerts": res.n_alerts,
        "n_points": sum(len(s.values) for s in res.series),
        "has_commits": res.has_commits,
        "warnings": res.warnings,
        "detector": det,
        "ranker": res.params.get("config", {}).get("ranker", {}),
        "version": res.params.get("version"),
        "series": series,
    }


def _env() -> Environment:
    env = Environment(
        loader=FileSystemLoader([str(HERE / "templates"), str(HERE.parent / "web" / "templates")]),
        autoescape=select_autoescape(["html", "j2"]),
    )
    env.filters["fmt"] = lambda v, d=3: (
        "—" if v is None or (isinstance(v, float) and math.isnan(v)) else f"{v:.{d}f}"
    )
    env.filters["pval"] = _pval
    return env


def _pval(v):
    if v is None or (isinstance(v, float) and math.isnan(v)):
        return "—"
    return f"{v:.2e}" if v < 1e-3 else f"{v:.3f}"


def report_css() -> str:
    """The web stylesheet for the self-contained report: tokens.css and base.css are inlined
    in place of style.css's @import lines."""
    parts = [(STATIC / name).read_text(encoding="utf-8") for name in ("tokens.css", "base.css")]
    style = (STATIC / "style.css").read_text(encoding="utf-8")
    style = "\n".join(ln for ln in style.splitlines() if not ln.startswith("@import"))
    return "\n".join([*parts, style])


def render_html(res: AnalysisResult) -> str:
    env = _env()
    return env.get_template("report.html.j2").render(
        vm=view_model(res),
        css=report_css(),
        charts_js=(STATIC / "charts.js").read_text(encoding="utf-8"),
        plotly_cdn=PLOTLY_CDN,
    )


def render_json(res: AnalysisResult) -> str:
    def default(o):
        if isinstance(o, float) and (math.isnan(o) or math.isinf(o)):
            return None
        return str(o)

    return json.dumps(res.to_dict(), ensure_ascii=False, indent=1, default=default)


def write_report(res: AnalysisResult, html: str | Path | None = None, js: str | Path | None = None):
    if html:
        Path(html).write_text(render_html(res), encoding="utf-8")
    if js:
        Path(js).write_text(render_json(res), encoding="utf-8")
