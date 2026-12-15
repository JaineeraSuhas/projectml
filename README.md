# IDCFSS — Intelligent Data Cleaning & Feature Selection System

**Upload a CSV or Excel file, fix it, pick the features that matter, and take away a clean dataset *and* a Python script that reproduces every step.**

Atria Institute of Technology, VTU Bangalore · Author: Suhas Jaineera

## What it does

| Step | What you get |
|---|---|
| **1. Upload** | CSV, XLSX or XLS. Built-in sample datasets to try it without a file. |
| **2. Profile** | Quality score, missing values, duplicates, outliers and column types at a glance. |
| **3. Clean** | Missing values (mean, median, mode, **KNN**, drop rows/column), outliers (IQR, Z-score, Isolation Forest → cap or remove), duplicates, encoding (label, one-hot, binary), scaling (standard, min-max, robust). |
| **4. Features** | Rank features with Random Forest, XGBoost, Lasso, ANOVA, mutual information, correlation or variance. |
| **5. Export** | Cleaned CSV/Excel (original text kept), an HTML quality report, and a standalone **Python pipeline script**. |

The exported script is tested to produce exactly the same data as the website
(`tests/test_api.py::test_exported_script_reproduces_the_website`).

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

## Use the exported pipeline

```bash
pip install pandas numpy scikit-learn openpyxl
python idcfss_pipeline.py my_data.csv cleaned.csv
```

It reproduces the *ML-ready* dataset (encoded and scaled, only the features you selected, plus your target
column). The CSV you download from the website is the *human-readable* version (text kept, nothing encoded or scaled).

## Settings (environment variables, all optional)

| Variable | Default | Meaning |
|---|---|---|
| `PORT` | `8000` | Port to listen on |
| `MAX_FILE_SIZE` | `25` | Largest upload in MB |
| `MAX_ROWS` / `MAX_COLS` | `100000` / `500` | Largest dataset |
| `MAX_SESSIONS` | `40` | Datasets held in memory at once |
| `SESSION_TIMEOUT` | `3600` | Seconds idle before a dataset is deleted |
| `RATE_LIMIT_PER_MIN` / `UPLOAD_LIMIT_PER_MIN` | `120` / `10` | Per client IP |
| `TRUST_PROXY` | `false` | `true` behind a proxy/load balancer so limits use the real client IP |
| `ALLOWED_ORIGINS` | `*` | Websites allowed to call the API (comma-separated). Set to your Vercel address in production |
| `ALLOWED_ORIGIN_REGEX` | — | Optional pattern, e.g. `https://idcfss.*\.vercel\.app` for preview deployments |
| `LOG_LEVEL` | `INFO` | Logging level |

## API

Interactive docs at `/docs` while the server runs.

| Method | Endpoint | Description |
|---|---|---|
| GET | `/health` | Status and limits |
| POST | `/upload` | Upload a file → session id, profile, preview |
| POST | `/clean` | Apply a cleaning configuration |
| POST | `/features` | Run feature selection |
| GET | `/report/{id}` | HTML quality report |
| GET | `/download/{id}?format=csv\|xlsx` | Cleaned dataset |
| GET | `/pipeline/{id}?format=python\|json` | Reproducible pipeline |
| DELETE | `/session/{id}` | Delete your data right away |

## Privacy

Files are processed **in memory only**. Nothing is written to disk or a database, and a dataset is deleted
after `SESSION_TIMEOUT` seconds of inactivity (default one hour) or when you delete it.

## Project structure

```
backend/
  main.py                 FastAPI app: website, API, limits, sessions
  modules/                profiler, missing_handler, outlier_detector, encoder, scaler,
                          feature_selector, report_generator, pipeline_exporter
frontend/                 the website (plain HTML / CSS / JavaScript, no build step);
                          config.js says where the backend lives
tests/                    module tests + end-to-end API tests
examples/sample.csv       a small file to try
vercel.json, render.yaml, Procfile        deployment (website on Vercel, backend on Render/Railway)
```

## Tests

```bash
pip install -r requirements-dev.txt
pytest
```

More: [`CLEANING_CONFIGURATION_GUIDE.md`](CLEANING_CONFIGURATION_GUIDE.md) explains each option in plain language,
[`project_overview.md`](project_overview.md) has the design and ideas for future work.
