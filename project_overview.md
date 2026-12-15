# IDCFSS — Intelligent Data Cleaning & Feature Selection System
**Project Overview & Future Enhancements**

## 📖 Project Overview

The **Intelligent Data Cleaning & Feature Selection System (IDCFSS)** is an automated Machine Learning pipeline optimization platform. It is designed to take raw datasets (CSV/Excel), automatically profile their quality, and provide an interactive workflow to clean the data, handle missing values and outliers, encode categorical variables, scale features, and ultimately select the most important features for predictive modeling.

### Core Objectives
- **Automate the Data Preprocessing Pipeline**: Reduce the manual, repetitive code data scientists write for basic cleaning.
- **Provide Actionable Insights**: Automatically profile data to highlight nulls, outliers, and class imbalances.
- **Reproducibility**: Generate downloadable Python code and JSON configurations that represent the exact pipeline the user constructed visually.

### Tech Stack
- **Frontend**: Pure Vanilla JavaScript, HTML5, and CSS3. The UI is built without heavy frameworks to ensure blazing fast load times and precise control over complex cinematic animations.
- **Backend**: Python with **FastAPI** for high-performance, asynchronous REST APIs.
- **Data Processing**: **Pandas**, **NumPy**, and **Scikit-learn** for executing all statistical operations and machine learning tasks.
- **State Management**: Currently utilizing in-memory dictionaries for session management, allowing temporary processing without database overhead.

---

## 🏗️ Architecture & Modules

The backend is highly modularized inside the `backend/modules/` directory:
1. `profiler.py`: Analyzes the dataset to calculate missing percentages, cardinality, and data types.
2. `missing_handler.py`: Implements 8 different imputation strategies (Mean, Median, Mode, KNN, Forward Fill, etc.).
3. `outlier_detector.py`: Detects and handles anomalies using techniques like IQR, Z-Score, and Isolation Forests.
4. `encoder.py`: Manages Categorical data transformation (One-Hot, Label, Target Encoding).
5. `scaler.py`: Normalizes numerical data (Standard, MinMax, Robust Scaling).
6. `feature_selector.py`: Identifies the most impactful predictive features using Random Forests, XGBoost, Lasso Regression, ANOVA, and Mutual Information.
7. `pipeline_exporter.py`: Translates the user's GUI actions into a reusable standalone `.py` script.
8. `report_generator.py`: Creates a comparative "Before & After" HTML report of data quality.

---

## Roadmap

### Done in v2
- **Reusable, leak-free pipeline.** One engine (`pipeline_engine.py`) learns from training data and cleans new data; the exported script contains it, so the script and the website behave identically.
- **Train/test split, class-imbalance handling and a quick baseline model** (random forest or linear), with a plain-language verdict against a "no skill" guess.
- **Dates and free text** become model-ready numbers; **column types can be corrected** by the user.
- **Before/after charts**, **undo/redo**, and **saving/loading settings**.
- **Safe downloads** (spreadsheet formula injection) and **compressed uploads** (`.csv.gz`, `.zip`) with zip-bomb and memory guards.
- **Pluggable session storage:** memory (default), disk (shared folder) or Redis, so several workers or copies can run.
- Security and operations: escaped output, rate limits, security headers, session expiry, deletion when the visitor leaves, health endpoint.
- **Quality:** unit, API and real-browser tests, run by GitHub Actions on every push; MIT licence; screenshots.

### Still open
1. **Disk-backed processing for very large files.** Datasets still have to fit in memory (about 400 MB by default). Real "big data" needs chunked or out-of-core processing (for example Polars or DuckDB).
2. **Background jobs for slow work.** Long feature selection or baseline runs block a request. A task queue (Celery or RQ with Redis) with progress polling would remove timeouts.
3. **More charts.** Correlation heatmap, box plots for outliers and a missing-value map.
4. **Model tuning.** The baseline is deliberately quick. Cross-validation, hyper-parameter search and SMOTE-style synthetic oversampling (needs `imbalanced-learn`) could be added.
5. **Accounts.** Logging in to keep datasets, settings and pipelines between visits.
6. **A visual pipeline builder** (drag and connect steps) instead of the five-step wizard.
7. **Shared rate limits.** Limits are currently counted per server copy; with Redis they could be shared.
