"""Render docs/how-it-works.html to assets/pitcall-how-it-works.png.

Needs Chrome and Playwright (`pip install playwright`). Run from the repo root:

    python scripts/render_docs.py
"""

from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent


def main() -> None:
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome", args=["--no-sandbox", "--disable-background-networking"])
        page = browser.new_context(viewport={"width": 1600, "height": 740}, device_scale_factor=2).new_page()
        page.goto((ROOT / "docs" / "how-it-works.html").as_uri())
        page.wait_for_timeout(400)
        page.screenshot(path=str(ROOT / "assets" / "pitcall-how-it-works.png"))
        browser.close()


if __name__ == "__main__":
    main()
