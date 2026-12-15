"""
IDCFSS pipeline engine.

A small, dependency-light (pandas, numpy, scikit-learn) preprocessing pipeline that
LEARNS from a training dataset and then applies exactly the same rules to any new data:

    pipe = IDCFSSPipeline(STEPS)
    train_clean = pipe.fit_transform(train_df)   # learns means, bounds, categories, scalers ...
    test_clean  = pipe.transform(test_df)        # re-uses what was learned: no information leaks

Rules that only make sense for a training set (dropping duplicate rows, removing outlier
rows, dropping rows with missing values) are applied by fit_transform() but never by
transform(), so new data always keeps its rows. For "drop rows" on missing values,
transform() fills the gap with a value learned from the training data instead.

This file is embedded verbatim in the Python script that the website exports, so the
server and the downloaded script behave identically.
"""
import numpy as np
import pandas as pd
from sklearn.ensemble import IsolationForest
from sklearn.impute import KNNImputer
from sklearn.preprocessing import MinMaxScaler, RobustScaler, StandardScaler


# ----------------------------------------------------------------------------- helpers
def _is_num(series):
    return pd.api.types.is_numeric_dtype(series) and not pd.api.types.is_bool_dtype(series)


def _num(df, col):
    return col in df.columns and _is_num(df[col])


def _to_datetime(series):
    try:
        return pd.to_datetime(series, errors="coerce", format="mixed")
    except (TypeError, ValueError):                      # older pandas without format="mixed"
        return pd.to_datetime(series, errors="coerce")


def _iqr_idx(df, col, k=1.5):
    q1, q3 = df[col].quantile(0.25), df[col].quantile(0.75)
    iqr = q3 - q1
    mask = (df[col] < q1 - k * iqr) | (df[col] > q3 + k * iqr)
    return df.index[mask & df[col].notna()].tolist()


def _z_idx(df, col, t=3.0):
    std = df[col].std()
    if std == 0 or pd.isna(std):
        return []
    z = (df[col] - df[col].mean()) / std
    return df.index[(z.abs() > t) & df[col].notna()].tolist()


def _if_idx(df, col, contamination=0.05):
    sub = df[[col]].dropna()
    if len(sub) < 10:
        return []
    pred = IsolationForest(contamination=contamination, random_state=42).fit_predict(sub)
    return sub.index[pred == -1].tolist()


_DETECT = {"iqr": _iqr_idx, "zscore": _z_idx, "isolation_forest": _if_idx}
_SCALERS = {"standard": StandardScaler, "minmax": MinMaxScaler, "robust": RobustScaler}


# ----------------------------------------------------------------------------- missing values
def _knn_fit(df, col, k, st):
    num = [c for c in df.columns if _num(df, c) and df[c].notna().any()]
    if col not in num or len(num) < 2:
        st["median"] = df[col].median() if _num(df, col) else None
        st["num"] = None
    else:
        st["num"] = num
        st["scaler"] = StandardScaler().fit(df[num])
        st["imputer"] = KNNImputer(n_neighbors=k).fit(st["scaler"].transform(df[num]))


def _knn_apply(df, col, st):
    if st.get("num") is None:
        if st.get("median") is not None and col in df.columns:
            df[col] = df[col].fillna(st["median"])
        return df
    if col not in df.columns:
        return df
    num = st["num"]
    X = df.reindex(columns=num).astype(float)
    filled = st["scaler"].inverse_transform(st["imputer"].transform(st["scaler"].transform(X)))
    df[col] = df[col].fillna(pd.Series(filled[:, num.index(col)], index=df.index))
    return df


def _missing_fit(step, df, states):
    method, params = step["method"], step.get("params", {})
    for col in step["columns"]:
        st = states.setdefault(col, {})
        if col not in df.columns:
            continue
        if method in ("mean", "median"):
            if _num(df, col):
                st["v"] = getattr(df[col], method)()
                df[col] = df[col].fillna(st["v"])
        elif method == "mode":
            mode = df[col].mode()
            if len(mode):
                st["v"] = mode[0]
                df[col] = df[col].fillna(st["v"])
        elif method == "constant":
            st["v"] = params.get("value")
            df[col] = df[col].fillna(st["v"])
        elif method == "knn":
            if _num(df, col):
                _knn_fit(df, col, int(params.get("k", 5)), st)
                df = _knn_apply(df, col, st)
        elif method == "ffill":
            df[col] = df[col].ffill()
        elif method == "bfill":
            df[col] = df[col].bfill()
        elif method in ("drop", "drop_row"):
            if _num(df, col):
                st["v"] = df[col].median()
            else:
                mode = df[col].mode()
                st["v"] = mode[0] if len(mode) else None
            df = df.dropna(subset=[col])
        elif method == "drop_column":
            df = df.drop(columns=[col])
    if method == "mice":
        num = df.select_dtypes(include=np.number).columns.tolist()
        if num:
            from sklearn.experimental import enable_iterative_imputer  # noqa: F401
            from sklearn.impute import IterativeImputer
            imp = IterativeImputer(random_state=42, max_iter=10)
            df[num] = imp.fit_transform(df[num])
            states["_mice"] = {"num": num, "imputer": imp}
    return df


def _missing_apply(step, df, states):
    method = step["method"]
    for col in step["columns"]:
        st = states.get(col, {})
        if method == "drop_column":
            df = df.drop(columns=[col], errors="ignore")
        elif col not in df.columns:
            continue
        elif method in ("mean", "median", "mode", "constant", "drop", "drop_row"):
            if st.get("v") is not None:
                df[col] = df[col].fillna(st["v"])
        elif method == "knn":
            df = _knn_apply(df, col, st)
        elif method == "ffill":
            df[col] = df[col].ffill()
        elif method == "bfill":
            df[col] = df[col].bfill()
    if method == "mice" and "_mice" in states:
        m = states["_mice"]
        X = df.reindex(columns=m["num"]).astype(float)
        out = pd.DataFrame(m["imputer"].transform(X), columns=m["num"], index=df.index)
        for c in m["num"]:
            if c in df.columns:
                df[c] = out[c]
    return df


# ----------------------------------------------------------------------------- outliers
def _outlier_fit(step, df, states):
    method, action = step["method"], step.get("params", {}).get("action", "cap")
    for col in step["columns"]:
        if not _num(df, col):
            states[col] = None
            continue
        idx = _DETECT[method](df, col)
        if not idx:
            states[col] = None
            continue
        if action == "remove":
            df = df.drop(index=idx)
            states[col] = {"removed": True}
        else:
            if method == "zscore":
                lo, hi = df[col].mean() - 3 * df[col].std(), df[col].mean() + 3 * df[col].std()
            else:
                q1, q3 = df[col].quantile(0.25), df[col].quantile(0.75)
                lo, hi = q1 - 1.5 * (q3 - q1), q3 + 1.5 * (q3 - q1)
            df[col] = df[col].clip(lower=lo, upper=hi)
            states[col] = {"lo": lo, "hi": hi}
    return df


def _outlier_apply(step, df, states):
    for col in step["columns"]:
        st = states.get(col)
        if st and "lo" in st and _num(df, col):
            df[col] = df[col].clip(lower=st["lo"], upper=st["hi"])
    return df


# ----------------------------------------------------------------------------- duplicates
def _dup_fit(step, df, states):
    return df.drop_duplicates()


def _noop_apply(step, df, states):
    return df


# ----------------------------------------------------------------------------- dates and text
def _datetime_fit(step, df, states):
    for col in step["columns"]:
        if col not in df.columns:
            continue
        parsed = _to_datetime(df[col])
        has_time = bool((parsed.notna() & ((parsed.dt.hour != 0) | (parsed.dt.minute != 0))).any())
        states[col] = {"has_time": has_time, "medians": {}}
        df = _datetime_apply_col(df, col, parsed, states[col], learn=True)
    return df


def _datetime_apply_col(df, col, parsed, st, learn=False):
    parts = {
        f"{col}_year": parsed.dt.year, f"{col}_month": parsed.dt.month, f"{col}_day": parsed.dt.day,
        f"{col}_dayofweek": parsed.dt.dayofweek, f"{col}_is_weekend": (parsed.dt.dayofweek >= 5).astype(float).where(parsed.notna()),
    }
    if st["has_time"]:
        parts[f"{col}_hour"] = parsed.dt.hour
    for name, values in parts.items():
        values = values.astype(float)
        if learn:
            m = values.median()
            st["medians"][name] = 0.0 if pd.isna(m) else float(m)
        df[name] = values.fillna(st["medians"].get(name, 0.0))
    return df.drop(columns=[col])


def _datetime_apply(step, df, states):
    for col in step["columns"]:
        if col in df.columns and col in states:
            df = _datetime_apply_col(df, col, _to_datetime(df[col]), states[col])
    return df


def _text_fit(step, df, states):
    method = step["method"]
    for col in step["columns"]:
        if col not in df.columns:
            continue
        st = states[col] = {"method": method}
        if method == "tfidf":
            from sklearn.feature_extraction.text import TfidfVectorizer
            st["vec"] = TfidfVectorizer(max_features=20, stop_words="english").fit(df[col].fillna("").astype(str))
        df = _text_apply_col(df, col, st)
    return df


def _text_apply_col(df, col, st):
    text = df[col].fillna("").astype(str)
    df[f"{col}_len"] = text.str.len().astype(float)
    df[f"{col}_words"] = text.str.split().str.len().fillna(0).astype(float)
    if st["method"] == "tfidf":
        mat = st["vec"].transform(text).toarray()
        for i, term in enumerate(st["vec"].get_feature_names_out()):
            df[f"{col}_tfidf_{term}"] = mat[:, i]
    return df.drop(columns=[col])


def _text_apply(step, df, states):
    for col in step["columns"]:
        if col in df.columns and col in states:
            df = _text_apply_col(df, col, states[col])
    return df


# ----------------------------------------------------------------------------- encoding
def _bits(n_values):
    return max(len(bin(n_values)) - 2, 1)


def _encoding_fit(step, df, states):
    method, params = step["method"], step.get("params", {})
    for col in step["columns"]:
        if col not in df.columns:
            continue
        st = states[col] = {}
        if method == "label":
            st["classes"] = sorted(df[col].dropna().astype(str).unique())
        elif method == "onehot":
            st["cats"] = sorted(df[col].dropna().unique())
        elif method == "binary":
            st["lookup"] = {v: i for i, v in enumerate(sorted(str(v) for v in df[col].dropna().unique()))}
            st["bits"] = _bits(len(st["lookup"]))
        elif method == "target":
            target = params.get("target")
            if target in df.columns and _is_num(df[target]):
                st["means"] = df.groupby(col)[target].mean().to_dict()
                st["global"] = float(df[target].mean())
            else:                                           # no usable numeric target: label-encode instead
                st["classes"] = sorted(df[col].dropna().astype(str).unique())
                st["fallback"] = True
        df = _encoding_apply_col(df, col, method, st)
    return df


def _encoding_apply_col(df, col, method, st):
    if method == "label" or st.get("fallback"):
        lookup = {c: i for i, c in enumerate(st["classes"])}
        df[col] = df[col].map(lambda x: lookup.get(str(x), -1) if pd.notna(x) else np.nan)
    elif method == "onehot":
        dummies = pd.DataFrame({f"{col}_{cat}": (df[col] == cat).astype(int) for cat in st["cats"]}, index=df.index)
        df = pd.concat([df.drop(columns=[col]), dummies], axis=1)
    elif method == "binary":
        ints = df[col].map(lambda x: st["lookup"].get(str(x), -1) if pd.notna(x) else -1)
        for b in range(st["bits"]):
            df[f"{col}_bin_{b}"] = ints.map(lambda v, b=b: (v >> b) & 1 if v >= 0 else 0)
        df = df.drop(columns=[col])
    elif method == "target":
        df[col] = df[col].map(st["means"]).fillna(st["global"])
    return df


def _encoding_apply(step, df, states):
    for col in step["columns"]:
        if col in df.columns and col in states:
            df = _encoding_apply_col(df, col, step["method"], states[col])
    return df


# ----------------------------------------------------------------------------- scaling
def _scaling_fit(step, df, states):
    cols = [c for c in step["columns"] if _num(df, c)]
    states["cols"] = cols
    if cols:
        states["scaler"] = _SCALERS[step["method"]]()
        df[cols] = states["scaler"].fit_transform(df[cols])
    return df


def _scaling_apply(step, df, states):
    cols = states.get("cols") or []
    present = [c for c in cols if c in df.columns]
    if cols and present:
        X = df.reindex(columns=cols).astype(float)
        out = pd.DataFrame(states["scaler"].transform(X), columns=cols, index=df.index)
        for c in present:
            df[c] = out[c]
    return df


# ----------------------------------------------------------------------------- feature selection
def _select_fit(step, df, states):
    return df[[c for c in step["columns"] if c in df.columns]]


_FIT = {"missing": _missing_fit, "outlier": _outlier_fit, "duplicates": _dup_fit, "datetime": _datetime_fit,
        "text": _text_fit, "encoding": _encoding_fit, "scaling": _scaling_fit, "feature_selection": _select_fit}
_APPLY = {"missing": _missing_apply, "outlier": _outlier_apply, "duplicates": _noop_apply, "datetime": _datetime_apply,
          "text": _text_apply, "encoding": _encoding_apply, "scaling": _scaling_apply, "feature_selection": _select_fit}


# ----------------------------------------------------------------------------- the pipeline
class IDCFSSPipeline:
    """Fit on training data, then transform any new data with what was learned."""

    def __init__(self, steps):
        self.steps = [dict(s) for s in steps]
        self.states = []
        self.fitted = False

    def fit_transform(self, df: pd.DataFrame) -> pd.DataFrame:
        df = df.copy()
        self.states = []
        for step in self.steps:
            states = {}
            df = _FIT[step["module"]](step, df, states)
            self.states.append(states)
        self.fitted = True
        return df

    def fit(self, df: pd.DataFrame):
        self.fit_transform(df)
        return self

    def transform(self, df: pd.DataFrame) -> pd.DataFrame:
        if not self.fitted:
            raise RuntimeError("Call fit() or fit_transform() on training data first.")
        df = df.copy()
        for step, states in zip(self.steps, self.states):
            df = _APPLY[step["module"]](step, df, states)
        return df
