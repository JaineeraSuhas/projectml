"""
IDCFSS - Pipeline Exporter Module
Exports the preprocessing the user configured as JSON and as a standalone Python
script that reproduces it on the original dataset.

The steps are recorded by the API while it cleans the data (in order, with exact
parameters), so the generated script does the same thing the website did.
"""
import json
from typing import List, Dict, Any

EXPORT_VERSION = "1.1"

_HEADER = '''\
# IDCFSS - auto-generated preprocessing pipeline
# Reproduces the ML-ready dataset (missing values, outliers, duplicates, encoding,
# scaling and the selected features) that the IDCFSS website produced.
#
# Usage:   python idcfss_pipeline.py input.csv [output.csv]
# Needs:   pip install pandas numpy scikit-learn openpyxl

import sys

import numpy as np
import pandas as pd
from sklearn.ensemble import IsolationForest
from sklearn.impute import KNNImputer
from sklearn.preprocessing import MinMaxScaler, RobustScaler, StandardScaler


def _is_num(df, col):
    return col in df.columns and pd.api.types.is_numeric_dtype(df[col]) and not pd.api.types.is_bool_dtype(df[col])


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


def _cap(df, col, method):
    if method == "zscore":
        lo, hi = df[col].mean() - 3 * df[col].std(), df[col].mean() + 3 * df[col].std()
    else:
        q1, q3 = df[col].quantile(0.25), df[col].quantile(0.75)
        lo, hi = q1 - 1.5 * (q3 - q1), q3 + 1.5 * (q3 - q1)
    df[col] = df[col].clip(lower=lo, upper=hi)
    return df


def _knn_impute(df, col, k=5):
    """Fill one column from its nearest rows, measured on all numeric columns."""
    num = [c for c in df.columns if _is_num(df, c) and df[c].notna().any()]
    if col not in num or len(num) < 2:
        df[col] = df[col].fillna(df[col].median())
        return df
    scaler = StandardScaler()
    scaled = scaler.fit_transform(df[num])
    filled = scaler.inverse_transform(KNNImputer(n_neighbors=k).fit_transform(scaled))
    df[col] = filled[:, num.index(col)]
    return df


def _label_encode(df, col):
    classes = sorted(df[col].dropna().astype(str).unique())
    lookup = {c: i for i, c in enumerate(classes)}
    df[col] = df[col].map(lambda x: lookup[str(x)] if pd.notna(x) else np.nan)
    return df


def _binary_encode(df, col):
    values = sorted(str(v) for v in df[col].dropna().unique())
    lookup = {v: i for i, v in enumerate(values)}
    bits = max(len(bin(len(lookup))) - 2, 1)
    ints = df[col].map(lambda x: lookup.get(str(x), -1) if pd.notna(x) else -1)
    for b in range(bits):
        df[f"{col}_bin_{b}"] = ints.map(lambda v, b=b: (v >> b) & 1 if v >= 0 else 0)
    return df.drop(columns=[col])


def preprocess(df: pd.DataFrame) -> pd.DataFrame:
    """Apply the full preprocessing pipeline."""
    df = df.copy()
'''

_FOOTER = '''
    return df


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit("usage: python idcfss_pipeline.py input.csv [output.csv]")
    src = sys.argv[1]
    dst = sys.argv[2] if len(sys.argv) > 2 else "cleaned_dataset.csv"
    raw = pd.read_excel(src) if src.lower().endswith((".xlsx", ".xls")) else pd.read_csv(src)
    out = preprocess(raw)
    out.to_csv(dst, index=False)
    print(f"Cleaned {raw.shape} -> {out.shape}, saved to {dst}")
'''


class PipelineExporter:
    def __init__(self):
        self.steps: List[Dict[str, Any]] = []

    def add_step(self, module: str, method: str, columns: list, params: dict = None):
        self.steps.append({
            "module": module,
            "method": method,
            "columns": list(columns),
            "params": params or {},
        })

    def to_json(self) -> str:
        return json.dumps({"pipeline": self.steps, "version": EXPORT_VERSION}, indent=2, default=str)

    # ------------------------------------------------------------------ code
    def _step_lines(self, step: Dict[str, Any]) -> List[str]:
        mod, method = step["module"], step["method"]
        cols, params = step["columns"], step.get("params", {})
        out: List[str] = []
        ind = "    "

        if mod == "missing":
            for col in cols:
                c = repr(col)
                if method in ("mean", "median"):
                    out += [f"if _is_num(df, {c}):", f"    df[{c}] = df[{c}].fillna(df[{c}].{method}())"]
                elif method == "mode":
                    out += [f"if {c} in df.columns and not df[{c}].mode().empty:",
                            f"    df[{c}] = df[{c}].fillna(df[{c}].mode()[0])"]
                elif method == "knn":
                    out += [f"if _is_num(df, {c}):", f"    df = _knn_impute(df, {c}, k={int(params.get('k', 5))})"]
                elif method == "ffill":
                    out += [f"if {c} in df.columns:", f"    df[{c}] = df[{c}].ffill()"]
                elif method == "bfill":
                    out += [f"if {c} in df.columns:", f"    df[{c}] = df[{c}].bfill()"]
                elif method == "constant":
                    out += [f"if {c} in df.columns:", f"    df[{c}] = df[{c}].fillna({params.get('value')!r})"]
                elif method in ("drop", "drop_row"):
                    out += [f"if {c} in df.columns:", f"    df = df.dropna(subset=[{c}])"]
                elif method == "drop_column":
                    out += [f"df = df.drop(columns=[{c}], errors='ignore')"]
            if method == "mice":
                out += ["num = df.select_dtypes(include=np.number).columns.tolist()",
                        "if num:",
                        "    from sklearn.experimental import enable_iterative_imputer  # noqa: F401",
                        "    from sklearn.impute import IterativeImputer",
                        "    df[num] = IterativeImputer(random_state=42, max_iter=10).fit_transform(df[num])"]
        elif mod == "outlier":
            action = params.get("action", "cap")
            detect = {"iqr": "_iqr_idx", "zscore": "_z_idx", "isolation_forest": "_if_idx"}.get(method, "_iqr_idx")
            cap_method = "zscore" if method == "zscore" else "iqr"
            for col in cols:
                c = repr(col)
                out += [f"if _is_num(df, {c}):"]
                if action == "remove":
                    out += [f"    df = df.drop(index={detect}(df, {c}))"]
                else:
                    out += [f"    df = _cap(df, {c}, {cap_method!r})"]
        elif mod == "duplicates":
            out += ["df = df.drop_duplicates()"]
        elif mod == "encoding":
            for col in cols:
                c = repr(col)
                if method == "label":
                    out += [f"if {c} in df.columns:", f"    df = _label_encode(df, {c})"]
                elif method == "onehot":
                    out += [f"if {c} in df.columns:",
                            f"    dummies = pd.get_dummies(df[{c}], prefix={c}, drop_first=False).astype(int)",
                            f"    df = pd.concat([df.drop(columns=[{c}]), dummies], axis=1)"]
                elif method == "binary":
                    out += [f"if {c} in df.columns:", f"    df = _binary_encode(df, {c})"]
                elif method == "target":
                    t = repr(params.get("target"))
                    out += [f"if {c} in df.columns and {t} in df.columns and pd.api.types.is_numeric_dtype(df[{t}]):",
                            f"    df[{c}] = df[{c}].map(df.groupby({c})[{t}].mean()).fillna(df[{t}].mean())"]
        elif mod == "scaling":
            scaler = {"standard": "StandardScaler", "minmax": "MinMaxScaler", "robust": "RobustScaler"}.get(method)
            if scaler:
                out += [f"cols = [c for c in {list(cols)!r} if _is_num(df, c)]",
                        "if cols:",
                        f"    df[cols] = {scaler}().fit_transform(df[cols])"]
        elif mod == "feature_selection":
            out += [f"keep = [c for c in {list(cols)!r} if c in df.columns]",
                    "df = df[keep]"]

        return [ind + line for line in out] + [""]

    def to_python_code(self) -> str:
        lines = [_HEADER]
        for step in self.steps:
            lines += self._step_lines(step)
        return "\n".join(lines) + _FOOTER
