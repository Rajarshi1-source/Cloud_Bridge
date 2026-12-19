#!/usr/bin/env python3
"""The README's screenshots, from the running twin (`twin.sh screenshots`), so they show real measurements."""
import json
import os
import sys
import urllib.request

from playwright.sync_api import sync_playwright

OUT = sys.argv[1]
DASHBOARD = os.environ.get("CB_DASHBOARD", "http://127.0.0.1:3001")
GRAFANA = os.environ.get("CB_GRAFANA", "http://127.0.0.1:3000")
API = os.environ.get("CB_API", "http://127.0.0.1:8010")
TOKEN = os.environ["CB_CP_TOKEN"]


def latest_completed_drill() -> str | None:
    request = urllib.request.Request(f"{API}/drills?env=local", headers={"Authorization": f"Bearer {TOKEN}"})
    with urllib.request.urlopen(request, timeout=15) as response:
        drills = json.load(response)["drills"]
    return next((d["id"] for d in drills if d["outcome"] == "completed"), None)


pages = [
    ("dashboard-overview", f"{DASHBOARD}/?env=local"),
    ("dashboard-parity", f"{DASHBOARD}/parity?env=local"),
    ("dashboard-cost", f"{DASHBOARD}/cost"),
    ("dashboard-traffic", f"{DASHBOARD}/traffic"),
    ("grafana-overview", f"{GRAFANA}/d/cb-overview?kiosk&from=now-30m&to=now"),
]
drill = latest_completed_drill()
if drill:
    pages.insert(3, ("dashboard-drill", f"{DASHBOARD}/drills/{drill}"))

with sync_playwright() as playwright:
    browser = playwright.chromium.launch(args=["--disable-dev-shm-usage"])
    page = browser.new_page(viewport={"width": 1280, "height": 800}, locale="en-US")  # the image's en-US@posix stops Grafana loading
    for name, url in pages:
        page.goto(url, wait_until="networkidle", timeout=60000)
        if "grafana" in name:  # its queries start after the page has settled, and it offers Cancel while they run
            page.wait_for_timeout(5000)
            page.get_by_text("Cancel", exact=True).wait_for(state="hidden", timeout=90000)
            page.locator('[data-testid="data-testid Panel data error message"]').wait_for(state="hidden", timeout=5000)
            if not page.locator("canvas").count():
                sys.exit(f"{name}: no panel drew anything")
        page.wait_for_timeout(1000)
        if "failed to load its application files" in page.inner_text("body"):
            sys.exit(f"{name}: Grafana didn't load")
        page.screenshot(path=f"{OUT}/{name}.png", full_page=not name.endswith(("overview", "traffic")))  # the weight history only grows
        print(name)
    browser.close()
