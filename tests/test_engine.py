"""
Tests for the reusable pipeline engine: learn from training data, apply to new data, no leakage.
"""
import pickle
import subprocess
import sys

import numpy as np
import pandas as pd
import pytest

from modules.pipeline_engine import IDCFSSPipeline
from modules.pipeline_exporter import PipelineExporter


def frame(n=200, seed=0):
    rng = np.random.default_rng(seed)
    df = pd.DataFrame({
        "age": rng.integers(18, 70, n).astype(float),
        "income": rng.normal(50000, 12000, n),
        "city": rng.choice(["Bengaluru", "Mysuru", "Hassan"], n),
        "plan": rng.choice(["basic", "pro"], n),
        "y": rng.integers(0, 2, n),
    })
    df.loc[rng.choice(n, max(1, n // 10), replace=False), "age"] = np.nan
    return df


def steps(*extra):
    return [
        {"module": "missing", "method": "median", "columns": ["age"], "params": {}},
        {"module": "encoding", "method": "onehot", "columns": ["city"], "params": {}},
        {"module": "scaling", "method": "standard", "columns": ["age", "income"], "params": {}},
        *extra,
    ]


def test_new_data_is_cleaned_with_what_was_learned_from_training():
    train, test = frame(200, 1), frame(80, 2)
    test["income"] += 40000                              # a different distribution on purpose
    pipe = IDCFSSPipeline(steps())
    tr, te = pipe.fit_transform(train), pipe.transform(test)

    assert abs(tr["income"].mean()) < 1e-9               # standardised on the training rows ...
    assert te["income"].mean() > 2                       # ... so the shifted test rows are NOT re-centred (no leakage)
    assert te["age"].isna().sum() == 0
    train_median = train["age"].median()
    filled = test["age"].isna()
    mu, sd = train["age"].fillna(train_median).mean(), train["age"].fillna(train_median).std(ddof=0)
    assert np.allclose(te.loc[filled, "age"], (train_median - mu) / sd)   # gap filled with the TRAIN median, not the test one


def test_new_data_keeps_all_its_rows():
    train = pd.concat([frame(100, 3), frame(100, 3)])                    # duplicates + an outlier
    train.loc[train.index[0], "income"] = 5_000_000
    st = steps({"module": "duplicates", "method": "drop", "columns": [], "params": {}},
               {"module": "outlier", "method": "iqr", "columns": ["income"], "params": {"action": "remove"}})
    pipe = IDCFSSPipeline(st)
    out = pipe.fit_transform(train)
    assert len(out) < len(train)                                          # training set loses rows
    new = pd.concat([frame(30, 4), frame(30, 4)])
    assert len(pipe.transform(new)) == len(new)                           # new data never does


def test_capped_outliers_use_training_bounds_on_new_data():
    pipe = IDCFSSPipeline([{"module": "outlier", "method": "iqr", "columns": ["income"], "params": {"action": "cap"}}])
    train = frame(200, 5)
    train.loc[0, "income"] = 1_000_000
    pipe.fit_transform(train)
    new = pd.DataFrame({"income": [10_000_000.0, 50_000.0]})
    out = pipe.transform(new)
    assert out["income"].iloc[0] < 200_000 and out["income"].iloc[1] == 50_000


@pytest.mark.parametrize("method", ["label", "onehot", "binary", "target"])
def test_unseen_categories_do_not_crash(method):
    train = frame(120, 6)
    pipe = IDCFSSPipeline([{"module": "encoding", "method": method, "columns": ["city"], "params": {"target": "y"}}])
    pipe.fit_transform(train)
    new = pd.DataFrame({"city": ["Atlantis", "Hassan", None], "y": [1, 0, 1]})
    out = pipe.transform(new)
    assert len(out) == 3 and not out.drop(columns=["y"]).isna().all().all()
    if method == "onehot":
        assert out.loc[0, [c for c in out.columns if c.startswith("city_")]].sum() == 0      # unseen -> all zeros
    if method == "label":
        assert out.loc[0, "city"] == -1


def test_target_missing_in_new_data_is_fine():
    pipe = IDCFSSPipeline(steps({"module": "feature_selection", "method": "select", "columns": ["income", "age", "y"], "params": {}}))
    pipe.fit_transform(frame(100, 7))
    new = frame(20, 8).drop(columns=["y"])
    assert list(pipe.transform(new).columns) == ["income", "age"]


def test_drop_rows_on_training_fills_on_new_data():
    pipe = IDCFSSPipeline([{"module": "missing", "method": "drop_row", "columns": ["age"], "params": {}}])
    train = frame(100, 9)
    out = pipe.fit_transform(train)
    assert len(out) == train["age"].notna().sum()
    new = frame(40, 10)
    res = pipe.transform(new)
    assert len(res) == 40 and res["age"].notna().all()


def test_knn_and_mice_work_on_new_data():
    for method in ("knn", "mice"):
        pipe = IDCFSSPipeline([{"module": "missing", "method": method, "columns": ["age"], "params": {}}])
        pipe.fit_transform(frame(150, 11))
        new = frame(30, 12)
        assert pipe.transform(new)["age"].notna().all()


def test_dates_and_text_become_numbers():
    df = pd.DataFrame({
        "when": ["2026-01-05 10:30", "2026-02-11 08:00", None, "2026-03-01 23:15"] * 10,
        "note": ["great product works well", "terrible slow broken", None, "fine okay product"] * 10,
        "n": range(40),
    })
    st = [{"module": "datetime", "method": "parts", "columns": ["when"], "params": {}},
          {"module": "text", "method": "tfidf", "columns": ["note"], "params": {}}]
    pipe = IDCFSSPipeline(st)
    out = pipe.fit_transform(df)
    assert {"when_year", "when_month", "when_dayofweek", "when_is_weekend", "when_hour", "note_len", "note_words"} <= set(out.columns)
    assert "when" not in out.columns and "note" not in out.columns
    assert out.select_dtypes(exclude=np.number).empty and out.isna().sum().sum() == 0
    again = pipe.transform(pd.DataFrame({"when": ["2027-07-04"], "note": ["works great"], "n": [1]}))
    assert list(again.columns) == list(out.columns) and again.isna().sum().sum() == 0


def test_pipeline_survives_pickling():
    train, test = frame(100, 13), frame(50, 14)
    pipe = IDCFSSPipeline(steps())
    pipe.fit_transform(train)
    clone = pickle.loads(pickle.dumps(pipe))
    pd.testing.assert_frame_equal(pipe.transform(test), clone.transform(test))


def test_transform_before_fit_is_an_error():
    with pytest.raises(RuntimeError):
        IDCFSSPipeline(steps()).transform(frame(10))


def test_exported_script_fit_then_transform_from_the_command_line(tmp_path):
    ex = PipelineExporter()
    for s in steps():
        ex.add_step(s["module"], s["method"], s["columns"], s["params"])
    (tmp_path / "idcfss_pipeline.py").write_text(ex.to_python_code())
    train, new = frame(120, 15), frame(40, 16)
    train.to_csv(tmp_path / "train.csv", index=False)
    new.to_csv(tmp_path / "new.csv", index=False)

    def run(*args):
        r = subprocess.run([sys.executable, "idcfss_pipeline.py", *args], cwd=tmp_path, capture_output=True, text=True, timeout=120)
        assert r.returncode == 0, r.stderr
        return r.stdout

    run("fit", "train.csv", "--save", "model.joblib", "--out", "train_clean.csv")
    run("transform", "new.csv", "--model", "model.joblib", "--out", "new_clean.csv")
    out_new = pd.read_csv(tmp_path / "new_clean.csv")
    assert len(out_new) == 40 and out_new.isna().sum().sum() == 0
    expected = IDCFSSPipeline(steps()).fit(train).transform(new)
    pd.testing.assert_frame_equal(out_new, expected.reset_index(drop=True), check_dtype=False, atol=1e-8)
    run("train.csv", "legacy.csv")                                        # the original one-shot usage still works
    assert len(pd.read_csv(tmp_path / "legacy.csv")) == 120
