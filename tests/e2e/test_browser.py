"""
Real-browser test: a visitor uploads a messy file and goes through every step.
Needs:  pip install playwright && playwright install chromium
"""
import io
import json

import numpy as np
import pandas as pd
import pytest

pytest.importorskip("playwright")


def dataset(n=260, seed=0):
    rng = np.random.default_rng(seed)
    words = ["great", "slow", "broken", "works", "well", "value", "price", "love", "terrible", "fast", "easy", "weak"]
    df = pd.DataFrame({
        "Customer's Age": rng.integers(18, 70, n).astype(float),        # an apostrophe on purpose
        "income": rng.normal(50000, 12000, n),
        "zip": rng.choice([560001, 570001, 573201], n),
        "joined": (pd.to_datetime("2024-01-01") + pd.to_timedelta(rng.integers(0, 700, n), unit="D")).strftime("%Y-%m-%d"),
        "review": [" ".join(rng.choice(words, 7)) for _ in range(n)],
        "city": rng.choice(["Bengaluru", "Mysuru", "Hassan"], n),
        "<img src=x onerror=alert(1)>": rng.integers(0, 5, n),            # a hostile column name
    })
    df["churn"] = np.where((df["income"] < 42000) & (rng.random(n) < 0.8), "yes", "no")
    df.loc[rng.choice(n, 25, replace=False), "Customer's Age"] = np.nan
    return df


def upload(page, df):
    page.set_input_files("#file-input", files=[{"name": "customers.csv", "mimeType": "text/csv", "buffer": df.to_csv(index=False).encode()}])
    page.wait_for_selector("text=DATASET PROFILE", timeout=30000)


def test_visitor_journey(page, tmp_path):
    assert "IDCFSS" in page.title()
    assert "minutes of inactivity" in page.inner_text(".site-footer").lower()

    # ---- upload + profile: types are detected and can be changed
    upload(page, dataset())
    profile = page.inner_text("main").lower()
    assert "customers.csv" in profile
    assert page.locator("select.type-select[data-col='joined']").input_value() == "datetime"
    assert page.locator("select.type-select[data-col='review']").input_value() == "text"
    assert page.locator("select.type-select[data-col='zip']").input_value() == "numeric"
    page.select_option("select.type-select[data-col='zip']", "categorical")
    page.wait_for_selector("text=SET BY YOU")
    assert page.locator("select.type-select[data-col='zip']").input_value() == "categorical"
    assert page.locator("img[src='x']").count() == 0                    # the hostile column name is shown as text

    # ---- clean: odd names work, undo/redo, save + load settings
    page.click("text=CONFIGURE CLEANING")
    page.wait_for_selector("text=CLEANING CONFIGURATION")
    assert page.locator("text=DATE COLUMNS").count() == 1 and page.locator("text=FREE TEXT COLUMNS").count() == 1
    age_select = page.locator("select[data-col=\"Customer's Age\"]").first
    age_select.select_option("mean")                                    # the apostrophe must not break the handler
    assert page.evaluate("S.missingConfig[\"Customer's Age\"]") == "mean"
    page.click("#btn-undo")
    assert page.evaluate("S.missingConfig[\"Customer's Age\"]") == "median"
    page.click("#btn-redo")
    assert page.evaluate("S.missingConfig[\"Customer's Age\"]") == "mean"
    page.uncheck("text=Remove duplicate rows")
    assert page.evaluate("S.dropDuplicates") is False
    with page.expect_download() as dl:
        page.click("text=SAVE SETTINGS")
    saved = tmp_path / "settings.json"
    dl.value.save_as(saved)
    assert json.loads(saved.read_text())["config"]["d"] is False
    page.click("text=RESET TO SUGGESTIONS")
    assert page.evaluate("S.dropDuplicates") is True
    page.set_input_files("#settings-file", saved)
    page.wait_for_function("S.dropDuplicates === false")

    page.click("text=APPLY CLEANING >> nth=0")
    page.wait_for_selector("text=WHAT CLEANING CHANGED", timeout=60000)

    # ---- before / after
    page.wait_for_selector("#compare-chart svg, #compare-chart .cmp-line", timeout=15000)
    assert "missing cells" in page.inner_text("main").lower()

    # ---- feature selection, split, baseline model
    page.select_option("#ml-panel select >> nth=0", "churn")
    page.click("text=CREATE SPLIT")
    page.wait_for_selector("text=SPLIT RESULT", timeout=60000)
    assert "training rows" in page.inner_text("#ml-panel").lower()
    page.select_option("#ml-panel select >> nth=2", "class_weight")
    page.click("text=RUN BASELINE MODEL")
    page.wait_for_selector("text=CONFUSION MATRIX", timeout=120000)
    panel = page.inner_text("#ml-panel").lower()
    assert "balanced accuracy" in panel and "always guess the common class" in panel

    # ---- export: every download link works
    page.evaluate("S.step = 4; S.maxStep = 4; renderNav(); render()")
    page.wait_for_selector("text=DATASET READY")
    hrefs = page.eval_on_selector_all("main a.btn", "els => els.map(e => e.href)")
    assert any("part=train" in h for h in hrefs) and any("format=python" in h for h in hrefs)
    for href in hrefs:
        r = page.request.get(href)
        assert r.status == 200, href

    assert page.errors == [], page.errors


def test_bad_file_shows_a_friendly_message(page):
    page.set_input_files("#file-input", files=[{"name": "broken.xlsx", "mimeType": "application/octet-stream", "buffer": b"not a spreadsheet"}])
    page.wait_for_selector(".snackbar.error", timeout=15000)
    assert "could not read" in page.inner_text(".snackbar.error").lower()


def test_gzip_upload(page):
    import gzip
    df = dataset(80)
    page.set_input_files("#file-input", files=[{"name": "customers.csv.gz", "mimeType": "application/gzip",
                                                 "buffer": gzip.compress(df.to_csv(index=False).encode())}])
    page.wait_for_selector("text=DATASET PROFILE", timeout=30000)


def test_page_works_on_a_phone(browser, server):
    ctx = browser.new_context(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True)
    pg = ctx.new_page()
    pg.goto(server)
    pg.wait_for_selector("#file-input", state="attached")
    assert pg.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1")     # nothing sticks out sideways
    ctx.close()


def test_data_is_deleted_when_the_visitor_leaves(page, server):
    """The footer promises this, so it must be true."""
    import time
    import urllib.request

    def active():
        return json.load(urllib.request.urlopen(server + "/health"))["sessions_active"]

    before = active()
    upload(page, dataset(60))
    assert active() == before + 1
    page.click("text=I.D.C.F.S.S.")                   # "start over" deletes the old dataset
    for _ in range(40):
        if active() == before:
            break
        time.sleep(0.25)
    assert active() == before

    upload(page, dataset(60))
    assert active() == before + 1
    page.goto("about:blank")                           # closing / leaving the page
    for _ in range(40):
        if active() == before:
            break
        time.sleep(0.25)
    assert active() == before
