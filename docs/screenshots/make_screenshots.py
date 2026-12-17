"""Regenerate the README screenshots (docs/screenshots/*.png) from the real GUI.

Needs Playwright (dev only, not a benchlab dependency):

    pip install playwright && playwright install chromium
    python docs/screenshots/make_screenshots.py             # all shots, default theme
    python docs/screenshots/make_screenshots.py --themes    # also one shot per theme

It starts benchlab-gui against a throw-away inventory: three `os: local` dry-run devices
that really run (selftest, hello-bench) plus two example workers at documentation addresses
(192.0.2.x, RFC 5737), which show as offline. The network scan answer is canned, so no
real network appears in the pictures.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml
from playwright.sync_api import Page, sync_playwright

OUT = Path(__file__).resolve().parent
ROOT = OUT.parents[1]
THEMES = {"": "Black coffee (default)", "midnight": "Midnight", "black": "Pure black",
          "espresso": "Espresso", "graphite": "Graphite", "light": "Light"}
VIEWPORT = {"width": 1400, "height": 1000}

EXAMPLE_HOSTS = [
    {"hostname": "rpi", "ip": "192.0.2.21", "os": "linux", "user": "bench", "display": "drm"},
    {"hostname": "win-desk", "ip": "192.0.2.42", "os": "windows", "user": "bench", "display": "desktop"},
]
DRY = ["dryrun-1", "dryrun-2", "dryrun-3"]
FACTS = [{"Model": "Raspberry Pi 4 Model B (example)", "OS": "Debian GNU/Linux 12", "Kernel": "6.6.51",
          "CPU": "Cortex-A72 (4 threads)", "GPU": "v3d", "Driver": "Mesa 24.2", "RAM": "3.7 GB"},
         {"Model": "Mini PC (example)", "OS": "Ubuntu 24.04 LTS", "Kernel": "6.8.0",
          "CPU": "Intel Core i5-8500T (6 threads)", "GPU": "Intel UHD Graphics 630", "Driver": "Mesa 24.0",
          "RAM": "15.5 GB"},
         {"Model": "Desktop (example)", "OS": "Fedora Linux 41", "Kernel": "6.11.4",
          "CPU": "AMD Ryzen 5 5600G (12 threads)", "GPU": "AMD Radeon Vega 7", "Driver": "Mesa 24.2",
          "RAM": "31.2 GB"}]
SCAN = {"changes": [], "found": [
    {"ip": "192.0.2.21", "hostname": "rpi", "open_ports": [22], "ssh_banner": "SSH-2.0-OpenSSH_9.2p1 Debian",
     "mac": "", "os_guess": "linux", "known": True},
    {"ip": "192.0.2.42", "hostname": "win-desk", "open_ports": [22, 3389], "ssh_banner": "SSH-2.0-OpenSSH_for_Windows_9.5",
     "mac": "", "os_guess": "windows", "known": True},
    {"ip": "192.0.2.57", "hostname": "gamer-pc", "open_ports": [22, 3389], "ssh_banner": "SSH-2.0-OpenSSH_for_Windows_9.5",
     "mac": "", "os_guess": "windows", "known": False},
    {"ip": "192.0.2.63", "hostname": "nuc-ubuntu", "open_ports": [22], "ssh_banner": "SSH-2.0-OpenSSH_9.6p1 Ubuntu",
     "mac": "", "os_guess": "linux", "known": False},
]}
PLAN_LANES = [
    {"host": "rpi", "items": ["glmark2", "glmark2-shading", "hello-bench"]},
    {"host": "win-desk", "items": ["winsat", "hello-bench"]},
    {"host": "dryrun-1", "items": ["selftest-a", "selftest-b"]},
]
RUN_LANES = [
    {"host": "dryrun-1", "items": ["selftest-slow", "hello-bench"]},
    {"host": "dryrun-2", "items": ["hello-bench", "selftest-slow"]},
    {"host": "dryrun-3", "items": ["selftest-a", "selftest-fail"]},
]


def start_server(tmp: Path) -> tuple[subprocess.Popen, str]:
    hosts = EXAMPLE_HOSTS + [{"hostname": h, "ip": "127.0.0.1", "os": "local",
                              "extra": {"workdir": str(tmp / h), "facts": FACTS[i]}}
                             for i, h in enumerate(DRY)]
    (tmp / "hosts.yaml").write_text(yaml.safe_dump({"hosts": hosts}, sort_keys=False))
    env = {**os.environ, "BENCHLAB_INVENTORY": str(tmp / "hosts.yaml"),
           "BENCHLAB_RESULTS": str(tmp / "results"),
           "BENCHLAB_LOCAL_CATALOGUE": str(tmp / "benchmarks.yaml")}
    p = subprocess.Popen([sys.executable, "-m", "benchlab.gui.server", "--port", "0", "--no-browser"],
                         cwd=ROOT, env=env, stdout=subprocess.PIPE, text=True)
    url = re.search(r"http://\S+/", p.stdout.readline()).group(0)
    return p, url


def open_page(browser, url: str, lanes, theme: str = "", settings=None) -> Page:
    page = browser.new_page(viewport=VIEWPORT, color_scheme="dark")
    page.route("**/api/scan", lambda r: r.fulfill(json=SCAN))
    board = {"lanes": lanes, "settings": settings or {"runs": 3, "cooldown": 60, "suite": False, "skip": False}}
    page.add_init_script(f"""
        localStorage.setItem("benchlab.board.v1", {json.dumps(json.dumps(board))});
        localStorage.setItem("benchlab.dismissed", "x");
        {f'localStorage.setItem("benchlab.theme", "{theme}");' if theme else 'localStorage.removeItem("benchlab.theme");'}
    """)
    page.goto(url)
    page.wait_for_selector(".lane")
    page.fill("#subnet", "192.0.2.0/24")                # never the real LAN
    page.click("#scan-btn")
    page.wait_for_selector("#found-list .card")
    page.wait_for_selector("#host-list .dot.up")          # online check done
    page.wait_for_timeout(400)
    return page


def shot(page: Page, name: str, **kw) -> None:
    page.screenshot(path=str(OUT / f"{name}.png"), **kw)
    print("wrote", OUT / f"{name}.png")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--themes", action="store_true", help="also write themes/<theme>.png")
    args = ap.parse_args()
    with tempfile.TemporaryDirectory() as d, sync_playwright() as pw:
        server, url = start_server(Path(d))
        browser = pw.chromium.launch()
        try:
            # 1. Planning: scan results, inventory, a lane per machine.
            page = open_page(browser, url, PLAN_LANES)
            shot(page, "overview")

            # 2. Onboarding dialog for a scanned machine.
            card = page.locator("#found-list .card:not(.known)").first
            card.hover()
            card.locator(".icon-btn").click()
            page.fill("#ob-user", "bench")
            page.fill("#ob-pass", "password")
            page.wait_for_timeout(300)
            box = page.locator("#onboard-dialog").bounding_box()
            shot(page, "onboard", clip={"x": box["x"] - 24, "y": box["y"] - 24,
                                        "width": box["width"] + 48, "height": box["height"] + 48})
            page.close()

            # 3. Theme comparison (planning view).
            if args.themes:
                (OUT / "themes").mkdir(exist_ok=True)
                for theme in THEMES:
                    page = open_page(browser, url, PLAN_LANES, theme)
                    shot(page, f"themes/{theme or 'coffee'}")
                    page.close()

            # 4. A real run on the dry-run devices: mid-run, then finished.
            page = open_page(browser, url, RUN_LANES,
                             settings={"runs": 3, "cooldown": 1, "suite": False, "skip": True})
            page.click("#trigger-btn")
            page.click("#confirm-ok")
            page.wait_for_function("document.querySelector('#overall-pct')?.textContent.replace('%','') >= 35",
                                   timeout=60_000)
            shot(page, "running")
            page.wait_for_selector("#results:not([hidden]) table", timeout=180_000)
            page.wait_for_timeout(600)
            shot(page, "results")

            # 5. A second run of the same plan, then History and Compare.
            page.click("text=New run")
            page.click("#trigger-btn")
            page.click("#confirm-ok")
            page.wait_for_selector("#results:not([hidden]) table", timeout=180_000)
            page.click("text=New run")
            page.click("#tab-history")
            page.wait_for_selector(".session-card table.bars")
            page.wait_for_timeout(400)
            shot(page, "history")
            page.select_option(".session-card select", index=1)
            page.wait_for_selector("table.compare")
            page.wait_for_timeout(400)
            shot(page, "compare")

            # 6. The form for your own benchmark.
            page.click("#tab-plan")
            page.click("#new-bench")
            page.fill("#bf-name", "mybench")
            page.fill("#bf-source", "examples/hello-bench")
            page.click("#bf-check")
            page.wait_for_selector("#bf-source-info:has-text('Folder')")
            for os_, install, run in (("linux", "sh install.sh", '"$BENCH_PREFIX/bench.sh" 200000'),
                                      ("windows", "& .\\install.ps1", '& "$env:BENCH_PREFIX\\bench.ps1" 200000')):
                box = page.locator(f"fieldset[data-os={os_}]")
                box.locator("[data-cmd=install]").fill(install)
                box.locator("[data-cmd=run]").fill(run)
            page.locator("#bf-rules .metric").fill("Score")
            page.locator("#bf-rules .pattern").fill(r"^Score:\s*(?P<v>\d+)")
            page.click("summary:has-text('Test the rules')")
            page.fill("#bf-sample", "Score: 245352\nTime ms: 815\n")
            page.click("#bf-test")
            page.wait_for_selector("#bf-test-result:has-text('Score =')")
            page.set_viewport_size({"width": 1400, "height": 1500})
            page.wait_for_timeout(300)
            box = page.locator("#bench-dialog").bounding_box()
            shot(page, "bench-form", clip={"x": box["x"] - 16, "y": box["y"] - 16,
                                           "width": box["width"] + 32, "height": box["height"] + 32})
            page.close()
        finally:
            browser.close()
            server.terminate()
            server.wait(10)


if __name__ == "__main__":
    main()
