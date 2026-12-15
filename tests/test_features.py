"""
End-to-end tests for: column types, dates/text, leak-free split, imbalance, baseline model,
before/after comparison, safe downloads, compressed uploads and the pluggable session stores.
"""
import gzip
import io
import zipfile

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

import main
from modules.session_store import DiskStore, RedisStore


@pytest.fixture(autouse=True)
def fresh_state(monkeypatch):
    main.store.clear()
    main._rate_buckets.clear()
    monkeypatch.setattr(main, "RATE_LIMIT_PER_MIN", 10_000)
    monkeypatch.setattr(main, "UPLOAD_LIMIT_PER_MIN", 10_000)
    yield
    main.store.clear()


@pytest.fixture
def client():
    return TestClient(main.app)


WORDS = ["great", "slow", "broken", "works", "well", "value", "price", "love", "terrible", "fast", "easy", "weak", "solid", "cheap", "battery", "screen"]


def customers(n=300, seed=0, imbalance=0.15):
    rng = np.random.default_rng(seed)
    df = pd.DataFrame({
        "age": rng.integers(18, 70, n).astype(float),
        "income": rng.normal(50000, 12000, n),
        "zip": rng.choice([560001, 570001, 573201], n),
        "joined": pd.to_datetime("2024-01-01") + pd.to_timedelta(rng.integers(0, 700, n), unit="D"),
        "review": [" ".join(rng.choice(WORDS, 7)) for _ in range(n)],
        "city": rng.choice(["Bengaluru", "Mysuru", "Hassan"], n),
    })
    df["joined"] = df["joined"].dt.strftime("%Y-%m-%d")
    risk = (df["income"] < 40000) | (rng.random(n) < imbalance / 3)
    df["churn"] = np.where(risk & (rng.random(n) < 0.7), "yes", "no")
    df.loc[rng.choice(n, 25, replace=False), "age"] = np.nan
    return df


def up(client, df, name="d.csv"):
    r = client.post("/upload", files={"file": (name, df.to_csv(index=False).encode(), "text/csv")})
    assert r.status_code == 200, r.text
    return r.json()["session_id"], r.json()


CFG = {"missing": {"age": "median"}, "datetime": ["joined"], "text": {"review": "basic"},
       "encoding": {"city": "onehot", "zip": "label"}, "scaling": {"method": "standard", "columns": ["age", "income"]},
       "drop_duplicates": True}


# ------------------------------------------------------------ types, dates, text
def test_dates_and_text_are_detected(client):
    sid, up_ = up(client, customers())
    cols = up_["profile"]["columns"]
    assert cols["joined"]["inferred_type"] == "datetime"
    assert cols["review"]["inferred_type"] == "text"
    assert cols["city"]["inferred_type"] == "categorical"


def test_retype_zip_code_from_number_to_category(client):
    sid, up_ = up(client, customers())
    assert up_["profile"]["columns"]["zip"]["inferred_type"] == "numeric"
    r = client.post("/retype", json={"session_id": sid, "column": "zip", "type": "categorical"})
    assert r.status_code == 200
    prof = r.json()["profile"]["columns"]["zip"]
    assert prof["inferred_type"] == "categorical" and prof["type_overridden"]
    assert r.json()["preview"][0]["zip"] in ("560001", "570001", "573201")          # not 560001.0
    back = client.post("/retype", json={"session_id": sid, "column": "zip", "type": "numeric"})
    assert back.status_code == 200 and back.json()["profile"]["columns"]["zip"]["inferred_type"] == "numeric"


def test_retype_rejects_nonsense(client):
    sid, _ = up(client, customers())
    assert client.post("/retype", json={"session_id": sid, "column": "city", "type": "numeric"}).status_code == 400
    assert client.post("/retype", json={"session_id": sid, "column": "nope", "type": "text"}).status_code == 404
    assert client.post("/retype", json={"session_id": sid, "column": "city", "type": "weird"}).status_code == 400
    assert client.post("/retype", json={"session_id": "x", "column": "city", "type": "text"}).status_code == 404


def test_retype_resets_old_results(client):
    sid, _ = up(client, customers())
    client.post("/clean", json={"session_id": sid, "config": {"missing": {"age": "median"}}})
    client.post("/retype", json={"session_id": sid, "column": "zip", "type": "categorical"})
    assert main.get_session(sid)["export_df"] is None


def test_clean_with_dates_and_text_makes_model_ready_numbers(client):
    sid, _ = up(client, customers())
    r = client.post("/clean", json={"session_id": sid, "config": CFG})
    assert r.status_code == 200, r.text
    ml = main.get_session(sid)["ml_df"]
    assert {"joined_year", "joined_month", "review_len", "review_words"} <= set(ml.columns)
    assert "joined" not in ml.columns and "review" not in ml.columns
    assert {l["step"] for l in r.json()["cleaning_log"]} >= {"Date features", "Text features"}
    out = pd.read_csv(io.StringIO(client.get(f"/download/{sid}?format=csv").text))
    assert "joined" in out.columns and "review" in out.columns                          # the download stays human-readable


def test_exported_script_reproduces_dates_and_text(client):
    sid, _ = up(client, customers())
    client.post("/clean", json={"session_id": sid, "config": CFG})
    code = client.get(f"/pipeline/{sid}?format=python").text
    ns = {"__name__": "exported"}
    exec(compile(code, "idcfss_pipeline.py", "exec"), ns)
    produced = ns["preprocess"](customers()).reset_index(drop=True)
    expected = main.get_session(sid)["ml_df"].reset_index(drop=True)
    pd.testing.assert_frame_equal(produced[expected.columns], expected, check_dtype=False, rtol=1e-6, atol=1e-8)


# ------------------------------------------------------------ compare charts
def test_compare_numeric_and_categorical(client):
    sid, _ = up(client, customers())
    assert client.get(f"/compare/{sid}?column=age").status_code == 400                   # needs cleaning first
    client.post("/clean", json={"session_id": sid, "config": {"missing": {"age": "median"}}})
    num = client.get(f"/compare/{sid}?column=age").json()
    assert num["type"] == "numeric" and len(num["edges"]) == 21 and sum(num["after"]) > sum(num["before"])
    assert num["missing_before"] == 25 and num["missing_after"] == 0
    cat = client.get(f"/compare/{sid}?column=city").json()
    assert cat["type"] == "categorical" and set(cat["labels"]) == {"Bengaluru", "Mysuru", "Hassan"}
    assert client.get(f"/compare/{sid}?column=nope").status_code == 404


# ------------------------------------------------------------ split + imbalance + baseline
def split(client, sid, **cfg):
    return client.post("/split", json={"session_id": sid, "config": {"target_column": "churn", "test_size": 0.25, **cfg}})


def test_split_is_stratified_and_leak_free(client):
    sid, _ = up(client, customers())
    client.post("/clean", json={"session_id": sid, "config": CFG})
    r = split(client, sid)
    assert r.status_code == 200, r.text
    s = r.json()
    assert s["stratified"] and s["train_rows"] + s["test_rows"] == 300
    assert abs(s["test_rows"] - 75) <= 1
    train = pd.read_csv(io.StringIO(client.get(f"/download/{sid}?part=train").text))
    test = pd.read_csv(io.StringIO(client.get(f"/download/{sid}?part=test").text))
    assert abs(train["income"].mean()) < 1e-6 and abs(test["income"].mean()) > 1e-6     # scaled with TRAIN statistics only
    assert list(train.columns) == list(test.columns)
    assert client.get(f"/download/{sid}?part=nope").status_code == 400


def test_download_split_needs_a_split(client):
    sid, _ = up(client, customers())
    assert client.get(f"/download/{sid}?part=train").status_code == 400


@pytest.mark.parametrize("strategy", ["oversample", "undersample"])
def test_imbalance_fixes_balance_only_the_training_rows(client, strategy):
    sid, _ = up(client, customers(imbalance=0.1))
    client.post("/clean", json={"session_id": sid, "config": {"missing": {"age": "median"}, "encoding": {"city": "onehot"}}})
    s = split(client, sid, imbalance=strategy).json()
    before, after = s["class_counts_before"], s["class_counts_after"]
    assert max(before.values()) != min(before.values())                                    # it was imbalanced
    assert max(after.values()) == min(after.values())                                      # training set now balanced
    test = pd.read_csv(io.StringIO(client.get(f"/download/{sid}?part=test").text))
    assert len(test) == s["test_rows"]                                                     # test set untouched


def test_split_validation(client):
    sid, _ = up(client, customers())
    assert client.post("/split", json={"session_id": sid, "config": {}}).status_code == 400          # no target
    assert split(client, sid, target_column="nope").status_code == 400
    assert split(client, sid, test_size=0.9).status_code == 400
    assert split(client, sid, imbalance="magic").status_code == 400


def test_baseline_classification(client):
    sid, _ = up(client, customers(n=400))
    client.post("/clean", json={"session_id": sid, "config": {**CFG, "scaling": {"method": "standard", "columns": ["age", "income"]}}})
    r = client.post("/baseline", json={"session_id": sid, "config": {"target_column": "churn", "model": "random_forest", "imbalance": "class_weight"}})
    assert r.status_code == 200, r.text
    b = r.json()
    assert b["task"] == "classification"
    assert {"accuracy", "balanced_accuracy", "f1_macro"} <= set(b["metrics"])
    assert b["metrics"]["balanced_accuracy"] > b["dummy_metrics"]["balanced_accuracy"]      # income really predicts churn here
    assert b["confusion"]["labels"] == ["no", "yes"] and len(b["top_features"]) > 0
    assert "income" in [t["feature"] for t in b["top_features"]][:3]
    assert "verdict" in b and b["train_rows"] > b["test_rows"]


def test_baseline_regression_and_linear_model(client):
    sid, _ = up(client, customers(n=300))
    client.post("/clean", json={"session_id": sid, "config": {"missing": {"age": "median"}}})
    r = client.post("/baseline", json={"session_id": sid, "config": {"target_column": "income", "model": "linear", "test_size": 0.3}})
    assert r.status_code == 200, r.text
    assert r.json()["task"] == "regression" and {"r2", "mae", "rmse"} <= set(r.json()["metrics"])
    assert "age" in r.json()["features_used"]
    assert "city" in r.json()["features_left_out"]                                          # still text: said so, not silently dropped


def test_baseline_errors_are_friendly(client):
    sid, _ = up(client, pd.DataFrame({"a": range(50), "b": ["x"] * 50}))
    r = client.post("/baseline", json={"session_id": sid, "config": {"target_column": "b"}})
    assert r.status_code == 400 and "one class" in r.json()["detail"]
    assert client.post("/baseline", json={"session_id": sid, "config": {}}).status_code == 400


def test_baseline_uses_selected_features(client):
    sid, _ = up(client, customers(n=300))
    client.post("/clean", json={"session_id": sid, "config": {"missing": {"age": "median"}}})
    client.post("/features", json={"session_id": sid, "config": {"target_column": "income", "method": "variance", "n_features": 1}})
    chosen = main.get_session(sid)["selected_features"]
    r = client.post("/baseline", json={"session_id": sid, "config": {"target_column": "income"}})
    assert r.status_code == 200 and set(r.json()["features_used"]) <= set(chosen)


# ------------------------------------------------------------ safe downloads
EVIL = pd.DataFrame({"name": ['=HYPERLINK("http://evil","x")', "+cmd|' /C calc'!A0", "-2+3", "@SUM(1)", "normal", "\t=1"],
                     "n": [1, -2, 3, 4, 5, 6]})


def test_csv_downloads_neutralise_formulas(client):
    sid, _ = up(client, EVIL)
    out = client.get(f"/download/{sid}?format=csv").text
    assert "'=HYPERLINK" in out and "'+cmd" in out and "'@SUM" in out and "'-2+3" in out
    assert "-2" in out                                                                       # numbers are not touched
    raw = client.get(f"/download/{sid}?format=csv&safe=false").text
    assert "'=HYPERLINK" not in raw


def test_xlsx_cells_are_text_not_formulas(client):
    import openpyxl
    sid, _ = up(client, EVIL)
    wb = openpyxl.load_workbook(io.BytesIO(client.get(f"/download/{sid}?format=xlsx").content))
    cell = wb.active["A2"]
    assert cell.data_type == "s" and cell.value.startswith("'=")
    raw = openpyxl.load_workbook(io.BytesIO(client.get(f"/download/{sid}?format=xlsx&safe=false").content)).active["A2"]
    assert raw.data_type == "f"                                                              # proves the risk was real


# ------------------------------------------------------------ compressed uploads, memory guard
def csv_bytes(n=100):
    return pd.DataFrame({"a": range(n), "b": [f"v{i % 3}" for i in range(n)]}).to_csv(index=False).encode()


def test_gzip_and_zip_uploads(client):
    r = client.post("/upload", files={"file": ("d.csv.gz", gzip.compress(csv_bytes()), "application/gzip")})
    assert r.status_code == 200 and r.json()["profile"]["shape"]["rows"] == 100
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("inner/data.csv", csv_bytes(60))
    r = client.post("/upload", files={"file": ("d.zip", buf.getvalue(), "application/zip")})
    assert r.status_code == 200 and r.json()["profile"]["shape"]["rows"] == 60


def test_zip_must_contain_exactly_one_data_file(client):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("a.csv", csv_bytes())
        z.writestr("b.csv", csv_bytes())
    r = client.post("/upload", files={"file": ("d.zip", buf.getvalue(), "application/zip")})
    assert r.status_code == 400 and "exactly one" in r.json()["detail"]


def test_zip_bomb_is_stopped(client, monkeypatch):
    monkeypatch.setattr(main, "MAX_UNCOMPRESSED_MB", 1)
    bomb = gzip.compress(b"a,b\n" + b"1,2\n" * 1_000_000)                # ~4 MB unpacked, a few KB packed
    assert len(bomb) < 100_000
    r = client.post("/upload", files={"file": ("bomb.csv.gz", bomb, "application/gzip")})
    assert r.status_code == 400 and "unpacked" in r.json()["detail"]


def test_memory_guard(client, monkeypatch):
    monkeypatch.setattr(main, "MAX_MEMORY_MB", 0)
    r = client.post("/upload", files={"file": ("d.csv", csv_bytes(), "text/csv")})
    assert r.status_code == 400 and "memory" in r.json()["detail"]


# ------------------------------------------------------------ session stores (growth)
def run_flow(client):
    sid, _ = up(client, customers(n=240))
    assert client.post("/clean", json={"session_id": sid, "config": CFG}).status_code == 200
    assert client.post("/features", json={"session_id": sid, "config": {"target_column": "churn", "method": "variance", "n_features": 3}}).status_code == 200
    assert client.post("/baseline", json={"session_id": sid, "config": {"target_column": "churn"}}).status_code == 200
    assert client.get(f"/download/{sid}?part=train").status_code == 200
    assert client.get(f"/report/{sid}").status_code == 200
    assert "def preprocess" in client.get(f"/pipeline/{sid}?format=python").text
    return sid


def test_disk_store_runs_the_whole_flow_and_is_shared(client, monkeypatch, tmp_path):
    monkeypatch.setattr(main, "store", DiskStore(str(tmp_path)))
    sid = run_flow(client)
    second_server = DiskStore(str(tmp_path))                                      # a second worker / restarted server
    again = second_server.get(sid)
    assert again is not None and again["filename"] == "d.csv" and again["export_df"] is not None
    assert client.delete(f"/session/{sid}").status_code == 200
    assert second_server.get(sid) is None
    assert main.store.count() == 0


def test_disk_store_expiry_and_safe_ids(tmp_path):
    store = DiskStore(str(tmp_path))
    store.put("abc-123", {"x": 1})
    assert store.cleanup(3600) == 0 and store.count() == 1
    assert store.cleanup(-1) == 1 and store.count() == 0
    assert store.get("../../etc/passwd") is None and store.delete("..") is False


def test_redis_store_runs_the_whole_flow_and_is_shared(client, monkeypatch):
    fakeredis = pytest.importorskip("fakeredis")
    shared = fakeredis.FakeRedis()
    monkeypatch.setattr(main, "store", RedisStore(None, 3600, client=shared))
    sid = run_flow(client)
    other = RedisStore(None, 3600, client=shared)                                  # another container
    assert other.get(sid)["filename"] == "d.csv"
    assert client.delete(f"/session/{sid}").status_code == 200 and other.get(sid) is None


def test_health_reports_the_backend(client):
    h = client.get("/health").json()
    assert h["session_backend"] == "memory" and "csv.gz" in h["limits"]["accepts"]
