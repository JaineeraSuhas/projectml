# IDCFSS — Intelligent Data Cleaning & Feature Selection System

**Upload a CSV or Excel file, fix it, pick the features that matter, test a quick model, and take away a clean
dataset *and* a Python pipeline you can reuse on new data without leaking information.**

Atria Institute of Technology, VTU Bangalore · Author: Suhas Jaineera · [MIT licence](LICENSE)

![Cleaning screen](docs/screenshots/3-clean.png)

## What it does

| Step | What you get |
|---|---|
| **1. Upload** | CSV, Excel (`.xlsx`, `.xls`), `.csv.gz` or `.zip`. Six built-in sample datasets to try it without a file. |
| **2. Profile** | Quality score, missing values, duplicates, outliers. Dates and free-text columns are detected, and you can **correct any column's type** (a ZIP code is a category, not a number). |
| **3. Clean** | Missing values (mean, median, mode, **KNN**, drop rows/column), outliers (IQR, Z-score, Isolation Forest → cap or remove), duplicates, encoding (label, one-hot, binary), scaling (standard, min-max, robust), **dates → year/month/day/weekday**, **text → length, word count, top words**. **Undo/redo**, and **save/load your settings** as a file. |
| **4. Features** | **Before/after charts** of what cleaning changed. Rank features with Random Forest, XGBoost, Lasso, ANOVA, mutual information, correlation or variance. A **leak-free train/test split** (with options for rare classes) and a **quick baseline model** that tells you whether your data holds a real signal. |
| **5. Export** | Cleaned CSV/Excel (original text kept), ML-ready train and test files, an HTML quality report, and a **reusable Python pipeline**. |

| Before / after | Baseline model |
|---|---|
| ![](docs/screenshots/4-before-after.png) | ![](docs/screenshots/5-baseline.png) |

### No leakage

Most cleaning tools fit on the whole dataset and then split, so the test rows quietly influence the training
data (their mean, their scale, their categories). IDCFSS splits the **raw** rows first, learns every cleaning
rule from the training rows only, and applies those rules to the test rows. Rows are only ever dropped from
the training set; new data keeps every row.

### Reusable pipeline

The downloaded script contains the same engine the server uses:

```bash
pip install pandas numpy scikit-learn openpyxl

python idcfss_pipeline.py my_data.csv cleaned.csv                       # clean one file

python idcfss_pipeline.py fit train.csv --save model.joblib             # learn from training data
python idcfss_pipeline.py transform new.csv --model model.joblib --out new_clean.csv   # clean new data
```

```python
from idcfss_pipeline import build
pipe = build()
train_clean = pipe.fit_transform(train_df)
test_clean = pipe.transform(test_df)          # uses what was learned from train_df
```

It is tested to produce exactly the same data as the website
(`tests/test_api.py::test_exported_script_reproduces_the_website`).

### Safe downloads

Spreadsheet programs run text that starts with `=`, `+`, `-` or `@` as a formula. Downloads put a leading `'`
in front of such text so it shows as text. Numbers are untouched. Add `&safe=false` to a download address if you
need the raw file.

## Run it

```bash
git clone https://github.com/JaineeraSuhas/projectml.git
cd projectml
pip install -r requirements.txt
cd backend
uvicorn main:app --reload
```

Open **http://localhost:8000**. The server serves both the website and the API.

To put it on the internet for everyone (website on Vercel, backend on Render), see **[DEPLOYMENT.md](DEPLOYMENT.md)**.

## Settings (environment variables, all optional)

| Variable | Default | Meaning |
|---|---|---|
| `PORT` | `8000` | Port to listen on |
| `MAX_FILE_SIZE` | `25` | Largest upload in MB (compressed size for `.gz`/`.zip`) |
| `MAX_UNCOMPRESSED_MB` | `150` | Largest `.gz`/`.zip` once unpacked (protects against zip bombs) |
| `MAX_MEMORY_MB` | `400` | Largest dataset in memory |
| `MAX_ROWS` / `MAX_COLS` | `100000` / `500` | Largest dataset |
| `MAX_SESSIONS` | `40` | Datasets held at once |
| `SESSION_TIMEOUT` | `3600` | Seconds idle before a dataset is deleted |
| `SESSION_BACKEND` | `memory` | Where datasets live: `memory`, `disk` or `redis` (see [DEPLOYMENT.md](DEPLOYMENT.md)) |
| `SESSION_DIR` / `REDIS_URL` | — | For the `disk` / `redis` backends |
| `RATE_LIMIT_PER_MIN` / `UPLOAD_LIMIT_PER_MIN` | `120` / `10` | Per client IP |
| `TRUST_PROXY` | `false` | `true` behind a proxy/load balancer so limits use the real client IP |
| `ALLOWED_ORIGINS` | `*` | Websites allowed to call the API (comma-separated). Set to your Vercel address in production |
| `ALLOWED_ORIGIN_REGEX` | — | Optional pattern, e.g. `https://idcfss.*\.vercel\.app` for preview deployments |
| `LOG_LEVEL` | `INFO` | Logging level |

## API

Interactive docs at `/docs` while the server runs.

| Method | Endpoint | Description |
|---|---|---|
| GET | `/health` | Status, limits, session backend |
| POST | `/upload` | Upload a file → session id, profile, preview |
| POST | `/retype` | Change a column's type |
| POST | `/clean` | Apply a cleaning configuration |
| GET | `/compare/{id}?column=` | Before/after distribution of one column |
| POST | `/features` | Run feature selection |
| POST | `/split` | Leak-free train/test split (optional class balancing) |
| POST | `/baseline` | Train a quick model and score it on the test rows |
| GET | `/report/{id}` | HTML quality report |
| GET | `/download/{id}?format=csv\|xlsx&part=cleaned\|train\|test` | Datasets |
| GET | `/pipeline/{id}?format=python\|json` | Reusable pipeline |
| DELETE | `/session/{id}` | Delete your data right away |

## Privacy

Files are processed **in memory only** (unless you choose the disk or Redis backend for your own server).
A dataset is deleted when you leave the page or start over, after `SESSION_TIMEOUT` seconds of inactivity, or
when you delete it. Nothing is stored in a database.

## Project structure

```
backend/
  main.py                 FastAPI app: website, API, limits, sessions
  modules/                profiler, missing_handler, outlier_detector, encoder, scaler, feature_selector,
                          pipeline_engine (the reusable engine), pipeline_exporter, ml_tools (split, balancing,
                          baseline), session_store (memory / disk / Redis), export_safety, report_generator
frontend/                 the website (plain HTML / CSS / JavaScript, no build step);
                          config.js says where the backend lives
tests/                    module, engine, API and feature tests; tests/e2e drives a real browser
docs/                     screenshots (regenerate with `python docs/make_screenshots.py`)
examples/sample.csv       a small file to try
vercel.json, render.yaml, Procfile        deployment (website on Vercel, backend on Render/Railway)
```

## Tests

```bash
pip install -r requirements-dev.txt
playwright install chromium        # only needed for the browser tests
pytest
```

The tests cover every cleaning option, the leakage guarantees, safe exports, compressed uploads, the disk and
Redis session stores, security behaviour and a full visitor journey in a real browser. GitHub Actions runs
them on every push.

More: [`CLEANING_CONFIGURATION_GUIDE.md`](CLEANING_CONFIGURATION_GUIDE.md) explains each option in plain language,
[`project_overview.md`](project_overview.md) has the design and ideas for future work.
