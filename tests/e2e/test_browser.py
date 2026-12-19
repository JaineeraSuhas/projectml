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


def test_footer_has_the_copyright_and_contact_logos_only(page):
    foot = page.inner_text(".site-footer").lower()
    assert "© 2026 idcfss. built by suhas" in foot
    links = page.eval_on_selector_all(".site-footer a", "els => els.map(e => e.href)")
    assert len(links) == 4
    for needle in ("linkedin.com/in/suhas-jaineera-7481b4330", "discord.com/users/", "instagram.com/suhas.jaineera", "mailto:suhasjaineera@gmail.com"):
        assert any(needle in l for l in links), needle
    assert not any("github" in l for l in links)                         # no link to the code or GitHub
    assert page.locator(".site-footer a svg").count() == 4               # logos, not text
    assert "vtu" not in page.inner_text("body").lower()


def test_opening_screen_explains_the_website_instead_of_offering_samples(page):
    page.wait_for_selector("#intro-loader", state="detached", timeout=60000)
    page.wait_for_selector("#test-quote .test-word")
    assert "how it works" in page.inner_text("#test-category").lower()
    assert page.locator("text=LOAD DATASET").count() == 0
    assert "sample" not in page.inner_text("body").lower()
    page.evaluate("clearInterval(window.testInterval)")                  # stop the automatic advance for a steady test
    start = page.evaluate("window.testActiveIndex")
    before = page.inner_text("#test-quote")
    page.click(".test-nav-btn >> nth=1")                                 # next slide
    page.wait_for_function(f"window.testActiveIndex === {(start + 1) % 12}")
    page.wait_for_function("(b) => document.getElementById('test-quote').innerText.trim() !== '' && document.getElementById('test-quote').innerText !== b", arg=before)
    assert page.inner_text("#test-quote") != before

    seen = set()
    for _ in range(12):                                                  # every slide has real content
        seen.add(page.evaluate("window.testimonialsData[window.testActiveIndex].category"))
        page.evaluate("nextTestimonial()")
    assert seen == {"How it works", "What it has", "Why use it"}

    page.evaluate("window.testActiveIndex = 10; nextTestimonial()")      # last slide: a button to choose a file
    page.wait_for_function("document.getElementById('test-big-num').textContent.trim() === '12'")
    page.wait_for_selector("#test-action-btn", state="visible")
    assert "choose a file" in page.inner_text("#test-action-btn").lower()
    assert "free, no sign-up" in page.evaluate("window.testimonialsData[11].quote").lower()


def test_a_visitor_with_old_cached_scripts_still_gets_a_working_page(browser, server):
    """Regression: a browser that kept an old script (still asking for removed sample datasets) crashed the page.

    Old copies live at the plain script addresses. The page now asks for versioned addresses
    (?v=...), so an old copy at the plain address can no longer be used."""
    ctx = browser.new_context(viewport={"width": 1280, "height": 900})
    pg = ctx.new_page()
    errors = []
    pg.on("pageerror", lambda e: errors.append(str(e)))
    stale = "SAMPLES.map(s => s); throw new Error('an old cached copy was used');"
    for name in ("app-steps-01.js", "app-core.js", "app-extras.js", "config.js"):
        pg.route(f"**/static/{name}", lambda route: route.fulfill(status=200, content_type="text/javascript", body=stale))
    pg.goto(server)
    pg.wait_for_selector("#intro-loader", state="detached", timeout=60000)
    pg.wait_for_selector("#test-quote .test-word")
    assert errors == [], errors
    assert pg.evaluate("typeof S === 'object' && typeof tplUpload === 'function'")
    ctx.close()


def test_no_scrollbar_behind_the_opening_animation(browser, server):
    ctx = browser.new_context(viewport={"width": 1280, "height": 700})
    pg = ctx.new_page()
    pg.goto(server)
    pg.wait_for_selector("#intro-loader")
    assert pg.evaluate("getComputedStyle(document.documentElement).overflowY") == "hidden"      # nothing scrolls under the animation
    assert pg.evaluate("window.innerWidth === document.documentElement.clientWidth")             # so no scrollbar takes space
    pg.wait_for_selector("#intro-loader", state="detached", timeout=60000)
    assert pg.evaluate("getComputedStyle(document.documentElement).overflowY") != "hidden"      # the page scrolls again afterwards
    pg.mouse.wheel(0, 600)
    pg.wait_for_function("window.scrollY > 0")
    ctx.close()


def test_too_big_file_is_refused_in_the_browser_without_uploading(page):
    page.wait_for_function("S.limits !== null")
    uploads = []
    page.on("request", lambda r: uploads.append(r.url) if r.url.endswith("/upload") else None)
    page.evaluate("S.limits.max_file_mb = 0.001")                       # pretend the limit is about 1 KB
    page.set_input_files("#file-input", files=[{"name": "big.csv", "mimeType": "text/csv", "buffer": b"a,b\n" + b"1,2\n" * 2000}])
    page.wait_for_selector(".snackbar.error")
    text = page.inner_text(".snackbar.error").lower()
    assert "limit is 0.001 mb" in text and "compress it" in text
    assert uploads == []                                                 # nothing was sent to the server
