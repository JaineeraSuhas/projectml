"""
IDCFSS - Missing Value Handler Module
Handles detection and imputation of missing values using multiple strategies.
"""
import pandas as pd
import numpy as np
from sklearn.impute import KNNImputer
from sklearn.experimental import enable_iterative_imputer  # noqa: F401
from sklearn.impute import IterativeImputer
from sklearn.preprocessing import StandardScaler
from typing import Optional


class MissingValueHandler:
    def detect(self, df: pd.DataFrame) -> dict:
        return {col: int(df[col].isnull().sum()) for col in df.columns if df[col].isnull().sum() > 0}

    def impute_mean(self, df: pd.DataFrame, col: str) -> pd.DataFrame:
        df = df.copy()
        if pd.api.types.is_numeric_dtype(df[col]):
            df[col] = df[col].fillna(df[col].mean())
        return df

    def impute_median(self, df: pd.DataFrame, col: str) -> pd.DataFrame:
        df = df.copy()
        if pd.api.types.is_numeric_dtype(df[col]):
            df[col] = df[col].fillna(df[col].median())
        return df

    def impute_mode(self, df: pd.DataFrame, col: str) -> pd.DataFrame:
        df = df.copy()
        mode_val = df[col].mode()
        if len(mode_val) > 0:
            df[col] = df[col].fillna(mode_val[0])
        return df

    def impute_constant(self, df: pd.DataFrame, col: str, value) -> pd.DataFrame:
        df = df.copy()
        df[col] = df[col].fillna(value)
        return df

    def impute_knn(self, df: pd.DataFrame, cols: list, k: int = 5) -> pd.DataFrame:
        """
        Fill the given numeric column(s) from the k most similar rows.

        Similarity is measured on ALL numeric columns (standardised first so a
        large-scale column such as income does not dominate). Only the requested
        column(s) are written back. With fewer than two usable numeric columns
        there is nothing to compare, so the median is used instead.
        """
        df = df.copy()
        is_num = lambda c: pd.api.types.is_numeric_dtype(df[c]) and not pd.api.types.is_bool_dtype(df[c])
        targets = [c for c in cols if c in df.columns and is_num(c)]
        if not targets:
            return df
        num = [c for c in df.columns if is_num(c) and df[c].notna().any()]
        for col in targets:
            if col not in num or len(num) < 2:
                df[col] = df[col].fillna(df[col].median())
                continue
            scaler = StandardScaler()
            scaled = scaler.fit_transform(df[num])
            filled = scaler.inverse_transform(KNNImputer(n_neighbors=k).fit_transform(scaled))
            df[col] = filled[:, num.index(col)]
        return df

    def impute_mice(self, df: pd.DataFrame) -> pd.DataFrame:
        df = df.copy()
        num_cols = df.select_dtypes(include=np.number).columns.tolist()
        if not num_cols:
            return df
        imputer = IterativeImputer(random_state=42, max_iter=10)
        df[num_cols] = imputer.fit_transform(df[num_cols])
        return df

    def fill_forward(self, df: pd.DataFrame, col: str) -> pd.DataFrame:
        df = df.copy()
        df[col] = df[col].ffill()
        return df

    def fill_backward(self, df: pd.DataFrame, col: str) -> pd.DataFrame:
        df = df.copy()
        df[col] = df[col].bfill()
        return df

    def drop_rows(self, df: pd.DataFrame, threshold: float = 0.5) -> pd.DataFrame:
        df = df.copy()
        min_valid = int(df.shape[1] * (1 - threshold))
        return df.dropna(thresh=min_valid)

    def drop_column(self, df: pd.DataFrame, col: str) -> pd.DataFrame:
        df = df.copy()
        if col in df.columns:
            return df.drop(columns=[col])
        return df

    def drop_rows_for_col(self, df: pd.DataFrame, col: str) -> pd.DataFrame:
        df = df.copy()
        return df.dropna(subset=[col])

    def apply_strategy(self, df: pd.DataFrame, col: str, strategy: str, constant_value=None, k: int = 5) -> pd.DataFrame:
        strategy = strategy.lower()
        if strategy == "mean":
            return self.impute_mean(df, col)
        elif strategy == "median":
            return self.impute_median(df, col)
        elif strategy == "mode":
            return self.impute_mode(df, col)
        elif strategy == "knn":
            return self.impute_knn(df, [col], k=k)
        elif strategy == "mice":
            return self.impute_mice(df)
        elif strategy == "ffill":
            return self.fill_forward(df, col)
        elif strategy == "bfill":
            return self.fill_backward(df, col)
        elif strategy == "constant" and constant_value is not None:
            return self.impute_constant(df, col, constant_value)
        elif strategy in ["drop", "drop_row"]:
            return self.drop_rows_for_col(df, col)
        elif strategy == "drop_column":
            return self.drop_column(df, col)
        else:
            if pd.api.types.is_numeric_dtype(df[col]):
                return self.impute_median(df, col)
            return self.impute_mode(df, col)
