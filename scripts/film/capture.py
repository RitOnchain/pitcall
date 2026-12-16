"""Film the real cockpit: timed JPEG screenshots while a short session runs.

Needs Chrome and Playwright (`pip install playwright`). Start Pitcall first:

    PITCALL_HOME=/tmp/pitcall-film pitcall --feed sim --sim-speed 6 --no-open --port 8792

then, from the repo root:

    python scripts/film/capture.py /tmp/film 8792 10.2

The session is in SCRIPT below: (seconds from the start, what is "said").
Frames and their times go to the output folder for compose.py.
"""

import json
import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

SCRIPT = [
    (0.9, "buy bitcoin, half a percent risk"),
    (6.4, "confirm"),
]
CHROME_ARGS = ["--no-sandbox", "--disable-background-networking", "--disable-sync", "--no-first-run"]


def main(out_dir: str, port: str, seconds: str) -> None:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    total = float(seconds)
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome", args=CHROME_ARGS)
        page = browser.new_context(viewport={"width": 1040, "height": 790}, device_scale_factor=1.5).new_page()
        page.goto(f"http://127.0.0.1:{port}/")
        page.wait_for_timeout(1500)
        page.evaluate("document.getElementById('speak').checked = false")
        pending = list(SCRIPT)
        times: list[float] = []
        t0 = time.time()
        while (t := time.time() - t0) < total:
            while pending and pending[0][0] <= t:
                # `void`: do not wait for the words to finish appearing.
                page.evaluate("text => void window.pitcall.say(text)", pending.pop(0)[1])
            page.screenshot(path=str(out / f"f{len(times):04d}.jpg"), type="jpeg", quality=92)
            times.append(round(t, 3))
        (out / "times.json").write_text(json.dumps(times))
        browser.close()
    print(f"{len(times)} frames in {out}")


if __name__ == "__main__":
    main(*sys.argv[1:4])
