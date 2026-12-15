"""
IDCFSS - Pipeline Exporter Module
Exports the preprocessing the user configured as JSON and as a standalone Python script.

The API records every step it applies (in order, with exact parameters). The script embeds
the very same engine (pipeline_engine.py) that the server uses, followed by those steps, so
the script behaves exactly like the website - and, unlike a one-off recipe, it can learn from
training data and then clean new data (see the usage text at the top of the script).
"""
import json
import pprint
from pathlib import Path
from typing import Any, Dict, List

EXPORT_VERSION = "2.0"

_ENGINE_SOURCE = (Path(__file__).with_name("pipeline_engine.py")).read_text(encoding="utf-8")

_HEADER = '''\
# IDCFSS - auto-generated preprocessing pipeline  (needs: pip install pandas numpy scikit-learn openpyxl)
#
# Clean a dataset and learn the rules from it:
#     python idcfss_pipeline.py input.csv cleaned.csv
#
# Learn from TRAINING data, save what was learned, then clean NEW data with the same rules
# (nothing is re-learned from the new data, so there is no leakage):
#     python idcfss_pipeline.py fit train.csv --save model.joblib [--out train_clean.csv]
#     python idcfss_pipeline.py transform new.csv --model model.joblib --out new_clean.csv
#
# From Python:
#     from idcfss_pipeline import build
#     pipe = build();  train_clean = pipe.fit_transform(train_df);  test_clean = pipe.transform(test_df)
#
# Rows are only dropped on the data you fit on (duplicates, outlier removal, "drop rows").
# New data always keeps all its rows.
# ---------------------------------------------------------------------------------------

'''

_FOOTER = '''

def build():
    """A fresh, unfitted pipeline with the steps you configured on the website."""
    return IDCFSSPipeline(STEPS)


def preprocess(df):
    """Fit on df and return the cleaned data (same result as the website)."""
    return build().fit_transform(df)


def _read(path):
    return pd.read_excel(path) if path.lower().endswith((".xlsx", ".xls")) else pd.read_csv(path)


def _main(argv):
    import argparse
    import importlib
    import sys
    from pathlib import Path

    import joblib

    here = Path(__file__).resolve()
    sys.path.insert(0, str(here.parent))
    me = importlib.import_module(here.stem)       # import ourselves so saved models can be loaded later

    if argv and argv[0] in ("fit", "transform"):
        ap = argparse.ArgumentParser(prog=f"{here.name} {argv[0]}")
        ap.add_argument("input")
        ap.add_argument("--out")
        ap.add_argument("--save" if argv[0] == "fit" else "--model", dest="model", required=argv[0] == "transform")
        args = ap.parse_args(argv[1:])
        raw = _read(args.input)
        if argv[0] == "fit":
            pipe = me.build()
            out = pipe.fit_transform(raw)
            if args.model:
                joblib.dump(pipe, args.model)
                print(f"Saved the fitted pipeline to {args.model}")
        else:
            out = joblib.load(args.model).transform(raw)
        if args.out:
            out.to_csv(args.out, index=False)
        print(f"{raw.shape} -> {out.shape}" + (f", saved to {args.out}" if args.out else ""))
        return

    ap = argparse.ArgumentParser(prog=here.name)
    ap.add_argument("input")
    ap.add_argument("output", nargs="?", default="cleaned_dataset.csv")
    args = ap.parse_args(argv)
    raw = _read(args.input)
    out = preprocess(raw)
    out.to_csv(args.output, index=False)
    print(f"Cleaned {raw.shape} -> {out.shape}, saved to {args.output}")


if __name__ == "__main__":
    import sys
    _main(sys.argv[1:])
'''


class PipelineExporter:
    def __init__(self):
        self.steps: List[Dict[str, Any]] = []

    def add_step(self, module: str, method: str, columns: list, params: dict = None):
        self.steps.append({"module": module, "method": method, "columns": list(columns), "params": params or {}})

    def to_json(self) -> str:
        return json.dumps({"pipeline": self.steps, "version": EXPORT_VERSION}, indent=2, default=str)

    def to_python_code(self) -> str:
        steps = pprint.pformat(self.steps, width=110, sort_dicts=False)
        # drop the engine's own docstring header comment so the script reads top-down
        return f"{_HEADER}{_ENGINE_SOURCE.strip()}\n\n\n# The steps you configured on the website (in order)\nSTEPS = {steps}\n{_FOOTER}"
