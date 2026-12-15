"""
IDCFSS - API and end-to-end tests.

These run the real FastAPI app (website + API) the same way a visitor would use it:
upload -> profile -> clean -> select features -> report/download/pipeline.
"""
import io

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

import main


@pytest.fixture(autouse=True)
def fresh_state(monkeypatch):
    """Each test starts with no sessions and generous rate limits."""
    main.sessions.clear()
    main._rate_buckets.clear()
    monkeypatch.setattr(main, "RATE_LIMIT_PER_MIN", 10_000)
    monkeypatch.setattr(main, "UPLOAD_LIMIT_PER_MIN", 10_000)
    yield
    main.sessions.clear()


@pytest.fixture
def client():
    return TestClient(main.app)


def make_df(n=240, seed=0):
    rng = np.random.default_rng(seed)
    df = pd.DataFrame({
        "age": rng.integers(18, 70, n).astype(float),
        "income": rng.normal(50000, 12000, n),
        "score": rng.normal(0, 1, n),
        "tenure": rng.integers(1, 60, n).astype(float),
        "city": rng.choice(["Bengaluru", "Mysuru", "Hassan", "Delhi"], n),
        "plan": rng.choice(["basic", "pro", "team"], n),
    })
    df["churn"] = ((df["score"] - df["tenure"] / 60 + rng.normal(0, 0.5, n)) > 0).astype(int)
    df.loc[rng.choice(n, 25, replace=False), "age"] = np.nan
    df.loc[rng.choice(n, 20, replace=False), "income"] = np.nan
    df.loc[rng.choice(n, 15, replace=False), "city"] = None
    df.loc[rng.choice(n, 6, replace=False), "income"] = 900000      # outliers
    return pd.concat([df, df.iloc[:10]], ignore_index=True)         # duplicates


def upload(client, df=None, name="data.csv"):
    df = make_df() if df is None else df
    r = client.post("/upload", files={"file": (name, df.to_csv(index=False).encode(), "text/csv")})
    assert r.status_code == 200, r.text
    return r.json()["session_id"]


FULL_CONFIG = {
    "missing": {"age": "median", "income": "knn", "city": "mode"},
    "outliers": {"income": {"method": "iqr", "action": "cap"}},
    "drop_duplicates": True,
    "encoding": {"city": "onehot", "plan": "label"},
    "scaling": {"method": "standard", "columns": ["age", "income", "score", "tenure"]},
    "target_column": "churn",
}


# ----------------------------------------------------------------- website
def test_website_and_health(client):
    assert client.get("/health").json()["status"] == "healthy"
    home = client.get("/")
    assert home.status_code == 200 and "IDCFSS" in home.text
    for path in ("/static/app-core.js", "/static/style.css", "/favicon.ico", "/robots.txt"):
        assert client.get(path).status_code == 200, path
    limits = client.get("/health").json()["limits"]
    assert limits["max_file_mb"] == main.MAX_FILE_SIZE_MB


def test_website_files_are_versioned_so_an_old_script_cannot_meet_a_new_page(client):
    """A visitor's browser may hold old copies of scripts; the page must ask for new addresses."""
    import re
    html = client.get("/").text
    refs = re.findall(r'(?:src|href)="(/static/[^"]+)"', html)
    assert refs and all(f"?v={main.ASSET_VERSION}" in r for r in refs), refs
    assert "app-samples" not in html
    for ref in refs:
        resp = client.get(ref)
        assert resp.status_code == 200, ref
        assert resp.headers["cache-control"] == "no-cache"                    # re-checked every time, never trusted blindly
        assert "etag" in resp.headers


def test_the_version_changes_when_a_website_file_changes(tmp_path, monkeypatch):
    (tmp_path / "index.html").write_text('<script src="/static/a.js"></script>')
    (tmp_path / "a.js").write_text("one")
    monkeypatch.setattr(main, "FRONTEND_DIR", tmp_path)
    first = main._asset_version()
    (tmp_path / "a.js").write_text("two")
    assert main._asset_version() != first
    monkeypatch.setattr(main, "ASSET_VERSION", first)
    assert f"/static/a.js?v={first}" in main.render_index()


def test_security_headers(client):
    r = client.get("/health")
    assert r.headers["x-content-type-options"] == "nosniff"
    assert "frame-ancestors 'none'" in r.headers["content-security-policy"]


def test_frontend_found_in_container_layout(tmp_path):
    """The server must find frontend/ next to main.py as well as beside backend/."""
    import importlib
    import shutil
    import sys

    app_dir = tmp_path / "app"
    shutil.copytree(main.Path(main.__file__).parent, app_dir, ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copytree(main.FRONTEND_DIR, app_dir / "frontend")
    spec = importlib.util.spec_from_file_location("main_container_layout", app_dir / "main.py")
    mod = importlib.util.module_from_spec(spec)
    sys.path.insert(0, str(app_dir))
    try:
        spec.loader.exec_module(mod)
    finally:
        sys.path.remove(str(app_dir))
    assert mod.FRONTEND_DIR == (app_dir / "frontend").resolve()


def test_frontend_config_defaults_to_same_origin(client):
    cfg = client.get("/static/config.js")
    assert cfg.status_code == 200 and "window.IDCFSS_API" in cfg.text
    assert '"localhost"' in cfg.text and '"127.0.0.1"' in cfg.text                      # local runs use the same address
    html = client.get("/").text
    assert html.index("/static/config.js") < html.index("/static/app-core.js")   # must load first


def test_cors_allows_a_separately_hosted_website(client):
    """The website on Vercel calls this API from another origin: preflight must succeed."""
    r = client.options("/upload", headers={"Origin": "https://idcfss.vercel.app",
                                           "Access-Control-Request-Method": "POST"})
    assert r.status_code == 200
    assert r.headers["access-control-allow-origin"] in ("*", "https://idcfss.vercel.app")
    r = client.post("/clean", json={"session_id": "x", "config": {}}, headers={"Origin": "https://idcfss.vercel.app"})
    assert "access-control-allow-origin" in r.headers                          # even on error replies


@pytest.mark.parametrize("raw, expected", [
    (None, ["*"]), ("", ["*"]), ("   ", ["*"]), (",", ["*"]), ("*", ["*"]),
    ("https://idcfss.vercel.app", ["https://idcfss.vercel.app"]),
    ("https://idcfss.vercel.app/", ["https://idcfss.vercel.app"]),                       # a trailing slash must not break it
    (" https://a.dev , https://b.dev/ ", ["https://a.dev", "https://b.dev"]),
])
def test_allowed_origins_parsing(raw, expected):
    assert main.parse_origins(raw) == expected


# ------------------------------------------------------------ happy path
def test_full_flow(client):
    sid = upload(client)
    r = client.post("/clean", json={"session_id": sid, "config": FULL_CONFIG})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["cleaned_profile"]["shape"]["rows"] == 240          # 10 duplicates removed
    assert body["cleaned_profile"]["missing_cells"] == 0
    assert {l["step"] for l in body["cleaning_log"]} >= {"Missing Value", "Outlier Handling", "Duplicates", "Encoding", "Scaling"}

    r = client.post("/features", json={"session_id": sid, "config": {"target_column": "churn", "method": "random_forest", "n_features": 4}})
    assert r.status_code == 200, r.text
    assert len(r.json()["selected_features"]) == 4

    report = client.get(f"/report/{sid}")
    assert report.status_code == 200
    assert "QUALITY REPORT" in report.text and "Quality Score" in report.text

    csv = client.get(f"/download/{sid}?format=csv")
    out = pd.read_csv(io.StringIO(csv.text))
    assert out.shape == (240, 7) and out.isnull().sum().sum() == 0
    assert pd.api.types.is_string_dtype(out["city"])                # human-readable text kept (not encoded)
    assert client.get(f"/download/{sid}?format=xlsx").status_code == 200
    assert "def preprocess" in client.get(f"/pipeline/{sid}?format=python").text
    assert client.get(f"/pipeline/{sid}?format=json").json()["pipeline"]

    assert client.delete(f"/session/{sid}").status_code == 200
    assert client.get(f"/download/{sid}?format=csv").status_code == 404


def test_excel_upload(client):
    buf = io.BytesIO()
    make_df().to_excel(buf, index=False)
    r = client.post("/upload", files={"file": ("data.xlsx", buf.getvalue(), "application/vnd.ms-excel")})
    assert r.status_code == 200 and r.json()["profile"]["shape"]["rows"] == 250


def test_uppercase_extension(client):
    r = client.post("/upload", files={"file": ("DATA.CSV", b"a,b\n1,2\n3,4\n", "text/csv")})
    assert r.status_code == 200


def test_latin1_csv(client):
    raw = "name,qty\nJosé,1\nMüller,2\n".encode("latin-1")
    r = client.post("/upload", files={"file": ("x.csv", raw, "text/csv")})
    assert r.status_code == 200


# --------------------------------------------- every option the site offers
@pytest.mark.parametrize("strategy", ["mean", "median", "mode", "knn", "mice", "ffill", "bfill", "drop_row", "drop_column"])
def test_missing_strategies(client, strategy):
    sid = upload(client)
    r = client.post("/clean", json={"session_id": sid, "config": {"missing": {"age": strategy}}})
    assert r.status_code == 200, r.text


def test_constant_strategy_uses_its_value(client):
    sid = upload(client)
    r = client.post("/clean", json={"session_id": sid, "config": {"missing": {"age": {"strategy": "constant", "value": -1}}}})
    assert r.status_code == 200
    out = pd.read_csv(io.StringIO(client.get(f"/download/{sid}?format=csv").text))
    assert (out["age"] == -1).sum() == 25                           # the 25 missing ages were filled with -1
    assert client.post("/clean", json={"session_id": sid, "config": {"missing": {"age": "constant"}}}).status_code == 400


def test_knn_really_uses_other_columns(client):
    """KNN must differ from plain mean fill: rows similar to each other get similar values."""
    n = 300
    rng = np.random.default_rng(3)
    x = rng.normal(0, 1, n)
    df = pd.DataFrame({"x": x, "y": 10 * x + rng.normal(0, 0.1, n)})
    holes = np.arange(0, n, 15)
    truth = df.loc[holes, "y"].copy()
    df.loc[holes, "y"] = np.nan
    sid = upload(client, df)
    assert client.post("/clean", json={"session_id": sid, "config": {"missing": {"y": "knn"}}}).status_code == 200
    out = pd.read_csv(io.StringIO(client.get(f"/download/{sid}?format=csv").text))
    knn_err = (out.loc[holes, "y"] - truth).abs().mean()
    mean_err = (df["y"].mean() - truth).abs().mean()
    assert knn_err < mean_err / 5


@pytest.mark.parametrize("method", ["iqr", "zscore", "isolation_forest"])
@pytest.mark.parametrize("action", ["cap", "remove"])
def test_outlier_options(client, method, action):
    sid = upload(client)
    cfg = {"missing": {"age": "median", "income": "median"}, "outliers": {"income": {"method": method, "action": action}}}
    r = client.post("/clean", json={"session_id": sid, "config": cfg})
    assert r.status_code == 200, r.text


@pytest.mark.parametrize("encoding", ["label", "onehot", "binary", "target"])
def test_encodings(client, encoding):
    sid = upload(client)
    cfg = {"missing": {"city": "mode"}, "encoding": {"city": encoding}, "target_column": "churn"}
    assert client.post("/clean", json={"session_id": sid, "config": cfg}).status_code == 200


@pytest.mark.parametrize("scaler", ["standard", "minmax", "robust"])
def test_scalers(client, scaler):
    sid = upload(client)
    cfg = {"scaling": {"method": scaler, "columns": ["score", "tenure"]}}
    assert client.post("/clean", json={"session_id": sid, "config": cfg}).status_code == 200


@pytest.mark.parametrize("method", ["random_forest", "lasso", "anova", "mutual_info", "correlation", "variance"])
def test_feature_methods(client, method):
    sid = upload(client)
    assert client.post("/clean", json={"session_id": sid, "config": FULL_CONFIG}).status_code == 200
    r = client.post("/features", json={"session_id": sid, "config": {"target_column": "churn", "method": method, "n_features": 3}})
    assert r.status_code == 200, r.text
    assert r.json()["selected_features"]


def test_xgboost_feature_method(client):
    sid = upload(client)
    client.post("/clean", json={"session_id": sid, "config": FULL_CONFIG})
    r = client.post("/features", json={"session_id": sid, "config": {"target_column": "churn", "method": "xgboost", "n_features": 3}})
    assert r.status_code == 200, r.text


# --------------------------------------------------- bad input is rejected
def test_bad_uploads(client, monkeypatch):
    assert client.post("/upload", files={"file": ("x.txt", b"hello", "text/plain")}).status_code == 400
    assert client.post("/upload", files={"file": ("e.csv", b"", "text/csv")}).status_code == 400
    monkeypatch.setattr(main, "MAX_FILE_SIZE", 100)
    big = client.post("/upload", files={"file": ("big.csv", b"a,b\n" + b"1,2\n" * 200, "text/csv")})
    assert big.status_code == 413 and "compress" in big.json()["detail"]
    monkeypatch.setattr(main, "MAX_FILE_SIZE", 10_000_000)
    monkeypatch.setattr(main, "MAX_COLS", 3)
    assert client.post("/upload", files={"file": ("wide.csv", b"a,b,c,d\n1,2,3,4\n", "text/csv")}).status_code == 400
    monkeypatch.setattr(main, "MAX_COLS", 500)
    monkeypatch.setattr(main, "MAX_ROWS", 5)
    r = client.post("/upload", files={"file": ("long.csv", b"a\n" + b"1\n" * 20, "text/csv")})
    assert r.status_code == 400 and "maximum" in r.json()["detail"]
    monkeypatch.setattr(main, "MAX_ROWS", 100_000)
    r = client.post("/upload", files={"file": ("broken.xlsx", b"this is not a spreadsheet", "application/octet-stream")})
    assert r.status_code == 400 and "Could not read" in r.json()["detail"]


@pytest.mark.parametrize("cfg", [
    {"missing": {"age": "banana"}},
    {"outliers": {"income": {"method": "iqr", "action": "flag"}}},
    {"outliers": {"income": {"method": "magic", "action": "cap"}}},
    {"encoding": {"city": "wizard"}},
    {"encoding": {"city": "target"}},                                # needs a target column
    {"scaling": {"method": "cosmic", "columns": ["age"]}},
])
def test_unknown_options_are_rejected(client, cfg):
    sid = upload(client)
    r = client.post("/clean", json={"session_id": sid, "config": cfg})
    assert r.status_code == 400, r.text


def test_unknown_session_everywhere(client):
    for call in (
        lambda: client.post("/clean", json={"session_id": "nope", "config": {}}),
        lambda: client.post("/features", json={"session_id": "nope", "config": {}}),
        lambda: client.get("/report/nope"),
        lambda: client.get("/download/nope?format=csv"),
        lambda: client.get("/pipeline/nope?format=python"),
        lambda: client.delete("/session/nope"),
    ):
        assert call().status_code == 404


def test_bad_formats(client):
    sid = upload(client)
    assert client.get(f"/download/{sid}?format=pdf").status_code == 400
    assert client.get(f"/pipeline/{sid}?format=ruby").status_code == 400


# ------------------------------------------------------- security / limits
def test_report_escapes_uploaded_names(client):
    df = pd.DataFrame({"<script>alert(1)</script>": [1, 2, 3, None], "b</script><b>x": ["a", "b", "c", "d"]})
    sid = upload(client, df)
    client.post("/clean", json={"session_id": sid, "config": {"missing": {"<script>alert(1)</script>": "median"}}})
    client.post("/features", json={"session_id": sid, "config": {"method": "variance", "n_features": 2}})
    html = client.get(f"/report/{sid}").text
    assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html
    assert "b</script><b>x" not in html


def test_odd_column_names_work(client):
    """Apostrophes and quotes in headers must not break anything."""
    df = pd.DataFrame({"Passenger's Age": [10.0, None, 30.0, 40.0], 'say "hi"': ["a", "b", "a", "b"]})
    sid = upload(client, df)
    r = client.post("/clean", json={"session_id": sid, "config": {"missing": {"Passenger's Age": "median"}}})
    assert r.status_code == 200
    assert pd.read_csv(io.StringIO(client.get(f"/download/{sid}?format=csv").text)).isnull().sum().sum() == 0


def test_rate_limit(client, monkeypatch):
    monkeypatch.setattr(main, "UPLOAD_LIMIT_PER_MIN", 2)
    for _ in range(2):
        assert client.post("/upload", files={"file": ("a.csv", b"a,b\n1,2\n3,4\n", "text/csv")}).status_code == 200
    r = client.post("/upload", files={"file": ("a.csv", b"a,b\n1,2\n3,4\n", "text/csv")})
    assert r.status_code == 429 and int(r.headers["retry-after"]) >= 1


def test_expired_sessions_are_removed(client, monkeypatch):
    sid = upload(client)
    assert main.cleanup_expired_sessions() == 0
    monkeypatch.setattr(main, "SESSION_TIMEOUT", -1)
    assert main.cleanup_expired_sessions() == 1
    assert client.get(f"/download/{sid}?format=csv").status_code == 404


def test_session_cap(client, monkeypatch):
    monkeypatch.setattr(main, "MAX_SESSIONS", 3)
    ids = [upload(client) for _ in range(5)]
    assert len(main.sessions) == 3
    assert ids[-1] in main.sessions and ids[0] not in main.sessions


def test_sessions_are_isolated(client):
    a, b = upload(client, make_df(seed=1)), upload(client, make_df(seed=2))
    client.post("/clean", json={"session_id": a, "config": {"drop_duplicates": True}})
    assert main.sessions[b]["export_df"] is None


# ------------------------------------- the exported script == the website
RECIPES = {
    "common": FULL_CONFIG,
    "knn_zscore_binary_minmax": {
        "missing": {"age": "knn", "income": "mean", "city": "mode"},
        "outliers": {"income": {"method": "zscore", "action": "remove"}},
        "encoding": {"city": "binary", "plan": "onehot"},
        "scaling": {"method": "minmax", "columns": ["age", "income", "score"]}, "target_column": "churn",
    },
    "dropping_robust": {
        "missing": {"age": "drop_row", "income": "median", "city": "drop_column"},
        "outliers": {"income": {"method": "iqr", "action": "remove"}},
        "encoding": {"plan": "label"},
        "scaling": {"method": "robust", "columns": ["income", "score", "tenure"]}, "target_column": "churn",
    },
    "fills_and_target_encoding": {
        "missing": {"age": "ffill", "income": "bfill", "city": {"strategy": "constant", "value": "unknown"}},
        "encoding": {"city": "target", "plan": "label"},
        "scaling": {"method": "standard", "columns": ["age", "tenure"]}, "target_column": "churn",
    },
    "isolation_forest_cap": {
        "missing": {"age": "median", "income": "median"},
        "outliers": {"income": {"method": "isolation_forest", "action": "cap"}, "score": {"method": "zscore", "action": "cap"}},
        "drop_duplicates": True, "target_column": "churn",
    },
}


@pytest.mark.parametrize("name", RECIPES)
def test_exported_script_reproduces_the_website(client, name):
    df = make_df()
    sid = upload(client, df)
    assert client.post("/clean", json={"session_id": sid, "config": RECIPES[name]}).status_code == 200
    assert client.post("/features", json={"session_id": sid, "config": {"target_column": "churn", "method": "variance", "n_features": 4}}).status_code == 200

    code = client.get(f"/pipeline/{sid}?format=python").text
    ns = {"__name__": "exported"}
    exec(compile(code, "idcfss_pipeline.py", "exec"), ns)           # the script must at least run
    produced = ns["preprocess"](df).reset_index(drop=True)

    session = main.sessions[sid]
    wanted = list(session["selected_features"])
    if "churn" not in wanted:
        wanted.append("churn")
    expected = session["ml_df"][wanted].reset_index(drop=True)
    assert list(produced.columns) == [c for c in wanted if c in produced.columns]
    pd.testing.assert_frame_equal(produced[expected.columns], expected, check_dtype=False, rtol=1e-6, atol=1e-8)


def test_exported_script_runs_from_the_command_line(client, tmp_path):
    import subprocess
    import sys

    df = make_df()
    sid = upload(client, df)
    client.post("/clean", json={"session_id": sid, "config": FULL_CONFIG})
    (tmp_path / "idcfss_pipeline.py").write_text(client.get(f"/pipeline/{sid}?format=python").text)
    df.to_csv(tmp_path / "in.csv", index=False)
    run = subprocess.run([sys.executable, "idcfss_pipeline.py", "in.csv", "out.csv"], cwd=tmp_path, capture_output=True, text=True, timeout=120)
    assert run.returncode == 0, run.stderr
    out = pd.read_csv(tmp_path / "out.csv")
    assert len(out) == 240 and out.isnull().sum().sum() == 0
