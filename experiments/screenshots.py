"""Take screenshots of the web UI and the HTML report (plan §14.7c) with Playwright.

Usage: perfradar serve --port 8765 &   python experiments/screenshots.py [--base http://127.0.0.1:8765]
Requires: pip install playwright && python -m playwright install chromium
"""

from __future__ import annotations

import argparse
from pathlib import Path

from playwright.sync_api import sync_playwright

OUT = Path(__file__).resolve().parent / "results" / "screenshots"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8765")
    ap.add_argument("--out", type=Path, default=OUT)
    ap.add_argument("--report", type=Path, default=None, help="local HTML report to capture")
    ap.add_argument("--series", default=None, help="series id for /series/<id> with detector run")
    a = ap.parse_args()
    a.out.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch()
        for theme in ("light", "dark"):
            ctx = browser.new_context(viewport={"width": 1280, "height": 900}, color_scheme=theme)
            page = ctx.new_page()

            def shot(name: str, full: bool = True, page=page, theme=theme) -> None:
                page.wait_for_timeout(800)
                page.screenshot(path=str(a.out / f"{name}-{theme}.png"), full_page=full)
                print("saved", name, theme)

            page.goto(f"{a.base}/")
            shot("landing")
            page.goto(f"{a.base}/analyze")
            page.click("summary")
            shot("analyze")
            page.goto(f"{a.base}/demo")
            page.wait_for_selector(".js-plotly-plot", timeout=20000)
            shot("run")
            page.goto(f"{a.base}/experiments")
            shot("experiments")
            if a.series:
                page.goto(f"{a.base}/series/{a.series}")
                page.click("text=Запустити детектор")
                page.wait_for_selector("#compare .js-plotly-plot", timeout=30000)
                shot("series")
            if a.report:
                page.goto(a.report.resolve().as_uri())
                page.wait_for_selector(".js-plotly-plot", timeout=20000)
                shot("report")
            ctx.close()
        # mobile layout check
        ctx = browser.new_context(viewport={"width": 390, "height": 844}, is_mobile=True)
        page = ctx.new_page()
        page.goto(f"{a.base}/")
        page.wait_for_timeout(500)
        page.screenshot(path=str(a.out / "landing-mobile.png"), full_page=True)
        page.goto(f"{a.base}/demo")
        page.wait_for_selector(".js-plotly-plot", timeout=20000)
        page.wait_for_timeout(800)
        page.screenshot(path=str(a.out / "run-mobile.png"), full_page=True)
        overflow = page.evaluate("document.documentElement.scrollWidth > window.innerWidth")
        print("mobile horizontal overflow:", overflow)
        browser.close()


if __name__ == "__main__":
    main()
