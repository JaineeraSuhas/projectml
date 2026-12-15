"""
IDCFSS - Safe spreadsheet export.

Excel and LibreOffice treat a cell that starts with = + - @ (or a tab/CR) as a formula, so a
value like  =HYPERLINK("http://evil",...)  in a downloaded CSV/XLSX could run when someone opens it.
Text cells that start with one of those characters get a leading apostrophe, which spreadsheets
show as plain text. Numbers are never touched.
"""
import pandas as pd

_TRIGGERS = ("=", "+", "-", "@", "\t", "\r")


def _safe_value(v):
    return "'" + v if isinstance(v, str) and v.startswith(_TRIGGERS) else v


def spreadsheet_safe(df: pd.DataFrame) -> pd.DataFrame:
    out = df.copy()
    for col in out.columns:
        s = out[col]
        if pd.api.types.is_numeric_dtype(s) or pd.api.types.is_datetime64_any_dtype(s):
            continue
        out[col] = s.map(_safe_value)
    out.columns = [_safe_value(c) if isinstance(c, str) else c for c in out.columns]
    return out
