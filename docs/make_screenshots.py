"""
Regenerates the README screenshots from the real app:   python docs/make_screenshots.py
Needs: pip install -r requirements-dev.txt && playwright install chromium
"""
import os
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import numpy as np
import pandas as pd
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "docs" / "screenshots"


def demo_data(n=420, seed=7):
    rng = np.random.default_rng(seed)
    words = ["great", "slow", "broken", "works", "well", "value", "price", "love", "terrible", "fast", "easy", "weak"]
    df = pd.DataFrame({
        "age": rng.integers(18, 70, n).astype(float),
        "income": rng.normal(52000, 14000, n),
        "zip_code": rng.choice([560001, 570001, 573201], n),
        "joined": (pd.to_datetime("2024-01-01") + pd.to_timedelta(rng.integers(0, 700, n), unit="D")).strftime("%Y-%m-%d"),
        "review": [" ".join(rng.choice(words, 7)) for _ in range(n)],
        "city": rng.choice(["Bengaluru", "Mysuru", "Hassan", "Delhi"], n),
    })
    df["churned"] = np.where((df["income"] < 45000) & (rng.random(n) < 0.8), "yes", "no")
    df.loc[rng.choice(n, 40, replace=False), "age"] = np.nan
    df.loc[rng.choice(n, 25, replace=False), "income"] = np.nan
    df.loc[rng.choice(n, 6, replace=False), "income"] = 900000
    return pd.concat([df, df.iloc[:12]], ignore_index=True)


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = subprocess.Popen([sys.executable, "-m", "uvicorn", "main:app", "--port", str(port), "--log-level", "warning"],
                              cwd=ROOT / "backend", env={**os.environ, "LOG_LEVEL": "WARNING"})
    url = f"http://127.0.0.1:{port}"
    for _ in range(120):
        try:
            urllib.request.urlopen(url + "/health", timeout=1)
            break
        except Exception:
            time.sleep(0.5)
    try:
        with sync_playwright() as p:
            try:
                browser = p.chromium.launch(headless=True)
            except Exception:
                browser = p.chromium.launch(headless=True, channel="chrome")
            page = browser.new_page(viewport={"width": 1280, "height": 860})
            shot = lambda name: page.screenshot(path=str(OUT / f"{name}.png"))
            page.goto(url)
            page.wait_for_selector("#intro-loader", state="detached", timeout=60000)      # opening animation done
            page.add_style_tag(content=".snackbar-container { display: none !important; }")
            page.wait_for_timeout(500)
            shot("1-upload")
            page.set_input_files("#file-input", files=[{"name": "customers.csv", "mimeType": "text/csv",
                                                         "buffer": demo_data().to_csv(index=False).encode()}])
            page.wait_for_selector("text=DATASET PROFILE")
            page.wait_for_timeout(1800)
            shot("2-profile")
            page.click("text=CONFIGURE CLEANING")
            page.wait_for_selector("text=CLEANING CONFIGURATION")
            page.wait_for_timeout(1800)
            shot("3-clean")
            page.click("text=APPLY CLEANING >> nth=0")
            page.wait_for_selector("text=WHAT CLEANING CHANGED", timeout=60000)
            page.wait_for_selector("#compare-chart svg", timeout=15000)
            page.wait_for_timeout(1800)
            shot("4-before-after")
            page.select_option("#ml-panel select >> nth=0", "churned")
            page.select_option("#ml-panel select >> nth=2", "class_weight")
            page.click("text=RUN BASELINE MODEL")
            page.wait_for_selector("text=CONFUSION MATRIX", timeout=120000)
            page.add_style_tag(content=".app-bar { visibility: hidden !important; }")
            page.wait_for_timeout(1200)
            page.locator("#ml-panel").screenshot(path=str(OUT / "5-baseline.png"))        # the whole panel, results included
            browser.close()
    finally:
        server.terminate()
        server.wait(timeout=10)


if __name__ == "__main__":
    main()
