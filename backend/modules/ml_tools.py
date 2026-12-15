"""
IDCFSS - ML helpers: leak-free train/test split, class-imbalance handling, quick baseline model.
"""
import math
from typing import Dict, Optional, Tuple

import numpy as np
import pandas as pd
from sklearn.dummy import DummyClassifier, DummyRegressor
from sklearn.ensemble import RandomForestClassifier, RandomForestRegressor
from sklearn.impute import SimpleImputer
from sklearn.linear_model import LogisticRegression, Ridge
from sklearn.metrics import (accuracy_score, balanced_accuracy_score, confusion_matrix, f1_score,
                             mean_absolute_error, mean_squared_error, r2_score, roc_auc_score)
from sklearn.model_selection import train_test_split
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

IMBALANCE_STRATEGIES = {"none", "oversample", "undersample", "class_weight"}
MODELS = {"random_forest", "linear"}
MAX_TRAIN_ROWS = 30000          # keep the quick baseline quick on small servers


class MLError(ValueError):
    """A problem the user can fix; the message is shown to them."""


def _f(x) -> Optional[float]:
    try:
        x = float(x)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(x) or math.isinf(x) else round(x, 4)


def detect_task(y: pd.Series, requested: str = "auto") -> str:
    if requested in ("classification", "regression"):
        return requested
    if not pd.api.types.is_numeric_dtype(y) or pd.api.types.is_bool_dtype(y):
        return "classification"
    values = y.dropna()
    is_whole = bool((values % 1 == 0).all()) if len(values) else False
    return "classification" if is_whole and values.nunique() <= 10 else "regression"


def class_counts(y: pd.Series) -> Dict[str, int]:
    return {str(k): int(v) for k, v in y.value_counts(dropna=False).items()}


def split_raw(df: pd.DataFrame, target: str, task: str, test_size: float, stratify: bool,
              random_state: int) -> Tuple[pd.DataFrame, pd.DataFrame, dict]:
    """Split the RAW dataset (before any cleaning) so nothing is learned from the test rows."""
    if target not in df.columns:
        raise MLError(f"Target column '{target}' was not found.")
    info = {"rows_without_target": int(df[target].isna().sum()), "stratified": False}
    df = df[df[target].notna()]
    if len(df) < 20:
        raise MLError("Need at least 20 rows with a target value to split the data.")
    if not 0.05 <= test_size <= 0.5:
        raise MLError("test_size must be between 0.05 and 0.5.")
    strat = None
    if task == "classification" and stratify:
        counts = df[target].value_counts()
        if len(counts) < 2:
            raise MLError("The target has only one class, so a classifier cannot be trained.")
        if counts.min() >= 2:
            strat = df[target]
            info["stratified"] = True
    train, test = train_test_split(df, test_size=test_size, random_state=random_state, stratify=strat)
    return train, test, info


def resample(train: pd.DataFrame, target: str, strategy: str, random_state: int) -> pd.DataFrame:
    """Balance the TRAINING rows only (never the test set)."""
    if strategy not in ("oversample", "undersample"):
        return train
    counts = train[target].value_counts()
    if len(counts) < 2:
        return train
    size = counts.max() if strategy == "oversample" else counts.min()
    parts = []
    for cls, group in train.groupby(target, sort=False):
        parts.append(group.sample(n=size, replace=len(group) < size, random_state=random_state))
    return pd.concat(parts).sample(frac=1.0, random_state=random_state).reset_index(drop=True)


def run_baseline(train: pd.DataFrame, test: pd.DataFrame, target: str, task: str, model: str,
                 imbalance: str, random_state: int) -> dict:
    if model not in MODELS:
        raise MLError(f"Unknown model '{model}'.")
    if target not in train.columns or target not in test.columns:
        raise MLError(f"The target '{target}' is no longer a column after preprocessing. "
                      "Keep it as 'No encoding' in step 3 so it can be predicted.")
    features = [c for c in train.columns if c != target and pd.api.types.is_numeric_dtype(train[c])
                and not pd.api.types.is_bool_dtype(train[c])]
    left_out = [c for c in train.columns if c != target and c not in features]
    if not features:
        raise MLError("No numeric feature columns are available. Encode your text columns in step 3 first.")

    if len(train) > MAX_TRAIN_ROWS:
        train = train.sample(n=MAX_TRAIN_ROWS, random_state=random_state)
    Xtr, ytr, Xte, yte = train[features], train[target], test[features], test[target]
    nan_filled = int(Xtr.isna().sum().sum() + Xte.isna().sum().sum())
    imputer = SimpleImputer(strategy="median", keep_empty_features=True).fit(Xtr)     # learned on train only
    Xtr = pd.DataFrame(imputer.transform(Xtr), columns=features, index=Xtr.index)
    Xte = pd.DataFrame(imputer.transform(Xte), columns=features, index=Xte.index)

    weight = "balanced" if imbalance == "class_weight" and task == "classification" else None
    if task == "classification":
        if ytr.nunique() < 2:
            raise MLError("The training data has only one class, so a classifier cannot be trained.")
        core = (RandomForestClassifier(n_estimators=100, random_state=random_state, n_jobs=1, class_weight=weight)
                if model == "random_forest" else
                make_pipeline(StandardScaler(), LogisticRegression(max_iter=1000, class_weight=weight)))
        dummy = DummyClassifier(strategy="most_frequent")
    else:
        core = (RandomForestRegressor(n_estimators=100, random_state=random_state, n_jobs=1)
                if model == "random_forest" else make_pipeline(StandardScaler(), Ridge()))
        dummy = DummyRegressor(strategy="mean")

    core.fit(Xtr, ytr)
    dummy.fit(Xtr, ytr)
    pred, dpred = core.predict(Xte), dummy.predict(Xte)

    result = {"task": task, "model": model, "target": target, "train_rows": int(len(Xtr)), "test_rows": int(len(Xte)),
              "features_used": features, "features_left_out": left_out, "missing_values_filled": nan_filled}
    est = core[-1] if hasattr(core, "steps") else core
    if hasattr(est, "feature_importances_"):
        imp = est.feature_importances_
    else:
        coef = np.abs(np.atleast_2d(est.coef_))
        imp = coef.mean(axis=0)
    total = float(np.sum(imp)) or 1.0
    result["top_features"] = [{"feature": f, "importance": _f(v / total)}
                              for f, v in sorted(zip(features, imp), key=lambda t: -t[1])[:10]]

    if task == "classification":
        labels = sorted(pd.unique(pd.concat([yte, pd.Series(pred)])), key=str)
        metrics = {"accuracy": _f(accuracy_score(yte, pred)), "balanced_accuracy": _f(balanced_accuracy_score(yte, pred)),
                   "f1_macro": _f(f1_score(yte, pred, average="macro", zero_division=0))}
        if yte.nunique() == 2 and hasattr(core, "predict_proba"):
            try:
                proba = core.predict_proba(Xte)[:, 1]
                metrics["roc_auc"] = _f(roc_auc_score(yte == core.classes_[1], proba))
            except Exception:
                pass
        base = {"accuracy": _f(accuracy_score(yte, dpred)), "balanced_accuracy": _f(balanced_accuracy_score(yte, dpred))}
        result["confusion"] = {"labels": [str(l) for l in labels],
                               "matrix": confusion_matrix(yte, pred, labels=labels).tolist()}
        gain = (metrics["balanced_accuracy"] or 0) - (base["balanced_accuracy"] or 0)
        result["verdict"] = (f"Balanced accuracy {metrics['balanced_accuracy']:.0%} vs {base['balanced_accuracy']:.0%} for "
                             f"always guessing the most common class: " + ("a real signal." if gain > 0.05 else "barely better than guessing."))
    else:
        rmse = math.sqrt(mean_squared_error(yte, pred))
        metrics = {"r2": _f(r2_score(yte, pred)), "mae": _f(mean_absolute_error(yte, pred)), "rmse": _f(rmse)}
        base = {"r2": _f(r2_score(yte, dpred)), "mae": _f(mean_absolute_error(yte, dpred)),
                "rmse": _f(math.sqrt(mean_squared_error(yte, dpred)))}
        result["verdict"] = (f"R² {metrics['r2']:.2f} (1.0 is perfect, 0 is no better than predicting the average): "
                             + ("a real signal." if (metrics["r2"] or 0) > 0.1 else "barely better than predicting the average."))
    result["metrics"], result["dummy_metrics"] = metrics, base
    return result
