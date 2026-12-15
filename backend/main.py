"""
IDCFSS - Main FastAPI Server
Intelligent Data Cleaning & Feature Selection System
Built by Suhas Jaineera

Serves the website (frontend/) and the JSON API. Sessions live in memory, so run a
single worker process (see DEPLOYMENT.md).
"""
import asyncio
import gzip
import hashlib
import io
import json
import logging
import os
import re
import sys
import threading
import time
import traceback
import uuid
import zipfile
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict

import numpy as np
import pandas as pd
from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool

from modules.encoder import CategoricalEncoder
from modules import ml_tools
from modules.export_safety import spreadsheet_safe
from modules.feature_selector import FeatureSelector
from modules.missing_handler import MissingValueHandler
from modules.outlier_detector import OutlierDetector
from modules.pipeline_engine import IDCFSSPipeline
from modules.pipeline_exporter import PipelineExporter
from modules.profiler import COLUMN_TYPES, DataProfiler
from modules.report_generator import generate_html_report
from modules.scaler import FeatureScaler
from modules.session_store import MemoryStore, make_store


# ===== CONFIGURATION =====
def _env_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, default))
    except (TypeError, ValueError):
        return default


LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO").upper()
ENVIRONMENT = os.getenv("ENVIRONMENT", "development")
SESSION_TIMEOUT = _env_int("SESSION_TIMEOUT", 3600)          # seconds of inactivity
MAX_FILE_SIZE_MB = _env_int("MAX_FILE_SIZE", 25)             # MB per upload
MAX_FILE_SIZE = MAX_FILE_SIZE_MB * 1024 * 1024
MAX_SESSIONS = _env_int("MAX_SESSIONS", 40)
MAX_ROWS = _env_int("MAX_ROWS", 100000)
MAX_COLS = _env_int("MAX_COLS", 500)
MAX_MEMORY_MB = _env_int("MAX_MEMORY_MB", 400)               # in-memory size of one dataset
MAX_UNCOMPRESSED_MB = _env_int("MAX_UNCOMPRESSED_MB", 150)   # for .gz / .zip uploads
SESSION_BACKEND = os.getenv("SESSION_BACKEND", "memory")     # memory | disk | redis
SESSION_DIR = os.getenv("SESSION_DIR") or None
REDIS_URL = os.getenv("REDIS_URL") or None
RATE_LIMIT_PER_MIN = _env_int("RATE_LIMIT_PER_MIN", 120)     # API calls per IP per minute
UPLOAD_LIMIT_PER_MIN = _env_int("UPLOAD_LIMIT_PER_MIN", 10)  # uploads per IP per minute
TRUST_PROXY = os.getenv("TRUST_PROXY", "false").lower() in ("1", "true", "yes")

logging.basicConfig(
    level=LOG_LEVEL,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    stream=sys.stdout,
)
logger = logging.getLogger("idcfss")

# The website lives in frontend/. Find it whether we run from the repo (backend/ next
# to frontend/) or from a container layout (frontend/ next to main.py).
_HERE = Path(__file__).resolve().parent
FRONTEND_DIR = next(
    (c for c in (
        Path(os.getenv("FRONTEND_DIR")) if os.getenv("FRONTEND_DIR") else None,
        _HERE.parent / "frontend",
        _HERE / "frontend",
    ) if c and c.is_dir()),
    _HERE.parent / "frontend",
)

# ===== SESSIONS =====
# Where datasets live while someone works on them (memory by default, see modules/session_store.py).
store = make_store(SESSION_BACKEND, SESSION_DIR, REDIS_URL, SESSION_TIMEOUT)
sessions = store.data if isinstance(store, MemoryStore) else {}   # live dict for the memory backend
sessions_lock = threading.RLock()


def cleanup_expired_sessions() -> int:
    """Remove sessions that have been idle longer than SESSION_TIMEOUT."""
    removed = store.cleanup(SESSION_TIMEOUT)
    if removed:
        logger.info("Cleaned up %d expired session(s)", removed)
    return removed


def check_session_limit() -> None:
    """Make room for a new session; drop the least recently used one if still full."""
    with sessions_lock:
        if store.count() >= MAX_SESSIONS:
            cleanup_expired_sessions()
        if store.count() >= MAX_SESSIONS:
            store.evict_oldest()
            logger.warning("Session limit reached; dropped least recently used session")


def get_session(session_id: Any) -> Dict[str, Any]:
    """Return a session (and mark it as used) or raise 404."""
    session = store.get(session_id) if isinstance(session_id, str) else None
    if session is None:
        raise HTTPException(status_code=404, detail="Session not found or expired. Please upload your file again.")
    session["last_access"] = datetime.now()
    return session


def commit(session_id: str, session: Dict[str, Any]) -> None:
    """Save changes made to a session (a no-op for the memory backend, needed for disk/redis)."""
    session["last_access"] = datetime.now()
    store.put(session_id, session)


async def _janitor():
    while True:
        await asyncio.sleep(60)
        try:
            cleanup_expired_sessions()
            _prune_rate_buckets()
        except Exception:  # never let the janitor die
            logger.exception("Janitor error")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    task = asyncio.create_task(_janitor())
    logger.info("IDCFSS started | env=%s | frontend=%s", ENVIRONMENT, FRONTEND_DIR)
    try:
        yield
    finally:
        task.cancel()


app = FastAPI(
    title="IDCFSS API",
    description="Intelligent Data Cleaning & Feature Selection System",
    version="2.0.0",
    lifespan=lifespan,
)

# ===== CORS =====
def parse_origins(raw):
    """ALLOWED_ORIGINS -> list. A blank value means "any website" (the default); a trailing / is ignored."""
    items = [o.strip().rstrip("/") for o in (raw or "").split(",") if o.strip()]
    return items or ["*"]


_origins = parse_origins(os.getenv("ALLOWED_ORIGINS"))
_origin_regex = os.getenv("ALLOWED_ORIGIN_REGEX") or None     # e.g. https://.*\.vercel\.app for preview deployments
app.add_middleware(
    CORSMiddleware,
    allow_origins=_origins,
    allow_origin_regex=_origin_regex,
    allow_credentials="*" not in _origins,   # credentials are never combined with a wildcard
    allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
    allow_headers=["Content-Type", "Authorization"],
    max_age=600,
)
app.add_middleware(GZipMiddleware, minimum_size=1024)

# ===== RATE LIMITING + SECURITY HEADERS =====
_rate_lock = threading.Lock()
_rate_buckets: Dict[str, deque] = defaultdict(deque)
_API_PREFIXES = ("/upload", "/clean", "/features", "/report", "/download", "/pipeline", "/session")


def _client_ip(request: Request) -> str:
    if TRUST_PROXY:
        fwd = request.headers.get("x-forwarded-for", "")
        if fwd:
            return fwd.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def _hit(key: str, limit: int, window: float = 60.0) -> int:
    """Record a call. Returns 0 if allowed, otherwise the seconds to wait."""
    now = time.monotonic()
    with _rate_lock:
        bucket = _rate_buckets[key]
        while bucket and now - bucket[0] > window:
            bucket.popleft()
        if len(bucket) >= limit:
            return max(1, int(window - (now - bucket[0])) + 1)
        bucket.append(now)
        return 0


def _prune_rate_buckets() -> None:
    now = time.monotonic()
    with _rate_lock:
        for key in [k for k, b in _rate_buckets.items() if not b or now - b[-1] > 120]:
            del _rate_buckets[key]


@app.middleware("http")
async def protect(request: Request, call_next):
    path = request.url.path
    if request.method != "OPTIONS" and path.startswith(_API_PREFIXES):
        ip = _client_ip(request)
        wait = _hit(f"{ip}|upload", UPLOAD_LIMIT_PER_MIN) if path == "/upload" and request.method == "POST" else 0
        wait = wait or _hit(f"{ip}|api", RATE_LIMIT_PER_MIN)
        if wait:
            return JSONResponse(
                status_code=429,
                content={"detail": f"Too many requests. Please wait {wait} seconds and try again."},
                headers={"Retry-After": str(wait)},
            )
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
    response.headers.setdefault("Content-Security-Policy", "frame-ancestors 'none'")
    if path.startswith(_API_PREFIXES):
        response.headers.setdefault("Cache-Control", "no-store")
    elif path.startswith("/static"):
        response.headers.setdefault("Cache-Control", "no-cache")      # always re-check (a cheap 304 when unchanged)
    return response


if FRONTEND_DIR.is_dir():
    app.mount("/static", StaticFiles(directory=str(FRONTEND_DIR)), name="static")


def _asset_version() -> str:
    """A short fingerprint of every website file. It changes whenever any file changes."""
    digest = hashlib.sha1()
    if FRONTEND_DIR.is_dir():
        for path in sorted(p for p in FRONTEND_DIR.rglob("*") if p.is_file()):
            digest.update(str(path.relative_to(FRONTEND_DIR)).encode())
            digest.update(path.read_bytes())
    return digest.hexdigest()[:10]


ASSET_VERSION = _asset_version()
_STATIC_REF = re.compile(r'((?:src|href)="/static/[^"?#]+)"')


def render_index() -> str:
    """index.html with ?v=<fingerprint> on every script and style address.

    A browser that kept an old copy of a script then asks for a different address and fetches the new
    one, so an old script can never be mixed with a newer page."""
    html = (FRONTEND_DIR / "index.html").read_text(encoding="utf-8")
    return _STATIC_REF.sub(lambda m: f'{m.group(1)}?v={ASSET_VERSION}"', html)


def df_to_safe_dict(df: pd.DataFrame) -> list:
    """Convert dataframe to JSON-safe list of dicts."""
    return json.loads(df.head(50).to_json(orient="records", date_format="iso", default_handler=str))


def restore_original_dtypes(df: pd.DataFrame, original_df: pd.DataFrame) -> pd.DataFrame:
    """
    Restore column dtypes in df to match original_df as closely as possible.
    This is crucial after KNN/MICE imputation which converts ints to float64.
    Only touches columns that exist in both dataframes.
    """
    df = df.copy()
    for col in df.columns:
        if col not in original_df.columns:
            continue
        orig_dtype = original_df[col].dtype
        cur_dtype = df[col].dtype
        if cur_dtype == orig_dtype:
            continue
        try:
            # Restore integer columns: only if no NaNs remain (can't have NaN in int)
            if pd.api.types.is_integer_dtype(orig_dtype) and pd.api.types.is_float_dtype(cur_dtype):
                if df[col].isnull().sum() == 0:
                    df[col] = df[col].round().astype(orig_dtype)
                # else keep as float (NaN forces float)
            # Restore object/string columns that were not meant to be numeric
            elif pd.api.types.is_object_dtype(orig_dtype) and not pd.api.types.is_object_dtype(cur_dtype):
                df[col] = df[col].astype(str)
        except Exception:
            pass  # Best-effort — keep as-is if conversion fails
    return df


class UploadError(ValueError):
    """A problem with the uploaded file that is safe and useful to show to the user."""


UPLOAD_EXTENSIONS = (".csv", ".xlsx", ".xls", ".csv.gz", ".gz", ".zip")


def _decompress(content: bytes, name: str):
    """Unpack .gz / .zip uploads with a hard cap so a 'zip bomb' cannot exhaust memory."""
    limit = MAX_UNCOMPRESSED_MB * 1024 * 1024
    too_big = UploadError(f"The file is larger than {MAX_UNCOMPRESSED_MB} MB once unpacked.")
    if name.endswith(".gz"):
        with gzip.GzipFile(fileobj=io.BytesIO(content)) as fh:
            data = fh.read(limit + 1)
        if len(data) > limit:
            raise too_big
        return data, name[:-3] if name[:-3].endswith((".csv", ".xlsx", ".xls")) else name[:-3] + ".csv"
    with zipfile.ZipFile(io.BytesIO(content)) as zf:
        files = [i for i in zf.infolist() if not i.is_dir() and not i.filename.startswith("__MACOSX")
                 and i.filename.lower().endswith((".csv", ".xlsx", ".xls"))]
        if len(files) != 1:
            raise UploadError("The zip file must contain exactly one CSV or Excel file.")
        if files[0].file_size > limit:
            raise too_big
        with zf.open(files[0]) as fh:
            data = fh.read(limit + 1)
        if len(data) > limit:
            raise too_big
        return data, files[0].filename.lower()


def load_dataframe(content: bytes, filename: str) -> pd.DataFrame:
    name = filename.lower()
    if name.endswith((".gz", ".zip")):
        content, name = _decompress(content, name)
    if name.endswith(".csv"):
        try:
            df = pd.read_csv(io.BytesIO(content))
        except UnicodeDecodeError:
            df = pd.read_csv(io.BytesIO(content), encoding="latin1")
    elif name.endswith((".xlsx", ".xls")):
        df = pd.read_excel(io.BytesIO(content))
    else:
        raise UploadError("Only CSV, Excel, .csv.gz and .zip files are supported")

    if len(df) > MAX_ROWS:
        raise UploadError(f"Dataset exceeds the maximum of {MAX_ROWS:,} rows. Please upload a smaller dataset.")
    mem_mb = df.memory_usage(deep=True).sum() / 1024 / 1024
    if mem_mb > MAX_MEMORY_MB:
        raise UploadError(f"This dataset needs about {mem_mb:,.0f} MB of memory; this server allows {MAX_MEMORY_MB} MB. "
                          "Try a sample of the rows or fewer columns.")
    return df


@app.get("/health")
def health_check():
    """Health check for load balancers and uptime monitors."""
    cleanup_expired_sessions()
    return {
        "status": "healthy",
        "environment": ENVIRONMENT,
        "version": app.version,
        "sessions_active": store.count(),
        "session_backend": store.name,
        "limits": {
            "max_file_mb": MAX_FILE_SIZE_MB,
            "max_rows": MAX_ROWS,
            "max_columns": MAX_COLS,
            "session_minutes": SESSION_TIMEOUT // 60,
            "accepts": ["csv", "xlsx", "xls", "csv.gz", "zip"],
        },
        "timestamp": datetime.now().isoformat(),
    }


@app.get("/")
def root():
    """Serve the website."""
    if (FRONTEND_DIR / "index.html").exists():
        return HTMLResponse(render_index(), headers={"Cache-Control": "no-cache"})
    return {"status": "ok", "service": "IDCFSS API", "environment": ENVIRONMENT}


@app.get("/favicon.ico", include_in_schema=False)
def favicon():
    icon = FRONTEND_DIR / "favicon.jpg"
    if icon.exists():
        return FileResponse(str(icon), media_type="image/jpeg")
    raise HTTPException(status_code=404)


@app.get("/robots.txt", include_in_schema=False)
def robots():
    return PlainTextResponse("User-agent: *\nAllow: /\nDisallow: /upload\nDisallow: /clean\nDisallow: /features\n"
                             "Disallow: /report\nDisallow: /download\nDisallow: /pipeline\nDisallow: /session\n")


@app.post("/upload")
async def upload_dataset(file: UploadFile = File(...)):
    """Upload a CSV/XLSX file, generate data profile, and return session ID."""
    try:
        # Validate filename
        if not file.filename:
            raise HTTPException(status_code=400, detail="No filename provided")
        
        filename = file.filename
        if not filename.lower().endswith(UPLOAD_EXTENSIONS):
            raise HTTPException(status_code=400, detail="Only CSV, Excel, .csv.gz and .zip files are supported")
        
        # Read and validate file size
        content = await file.read()
        if len(content) > MAX_FILE_SIZE:
            raise HTTPException(status_code=413, detail=f"File exceeds the {MAX_FILE_SIZE / 1024 / 1024:.0f} MB limit. Tip: compress it as .zip or .csv.gz and upload that.")
        
        if len(content) == 0:
            raise HTTPException(status_code=400, detail="Uploaded file is empty")
        
        # Load and validate dataframe
        try:
            df = await run_in_threadpool(load_dataframe, content, filename)
        except UploadError as e:                     # e.g. too many rows: a message meant for the user
            raise HTTPException(status_code=400, detail=str(e))
        except Exception:                            # unreadable / corrupt / wrong format
            logger.info("Could not parse upload", exc_info=True)
            raise HTTPException(status_code=400, detail="Could not read this file. Please upload a valid CSV or Excel (.xlsx/.xls) file.")
        
        if df.empty:
            raise HTTPException(status_code=400, detail="Uploaded file contains no data")
        
        if df.shape[1] == 0:
            raise HTTPException(status_code=400, detail="Uploaded file has no columns")

        if df.shape[1] > MAX_COLS:
            raise HTTPException(status_code=400, detail=f"Dataset has {df.shape[1]} columns; the limit is {MAX_COLS}.")
        
        # Check session limit
        check_session_limit()
        
        # Create session
        session_id = str(uuid.uuid4())
        profile = await run_in_threadpool(lambda: DataProfiler(df).get_profile())

        new_session = {
            "df": df,
            "filename": filename,
            "profile": profile,
            # export_df: human-readable cleaned data (no encoding/scaling) — used for download
            "export_df": None,
            # ml_df: fully processed data (encoded + scaled) — used for feature selection
            "ml_df": None,
            "cleaned_profile": None,
            "cleaning_log": [],
            "feature_importance": {},
            "selected_features": [],
            "pipeline_steps": [],
            "encoding_map": {},
            "type_overrides": {},
            "created_at": datetime.now(),
        }
        commit(session_id, new_session)

        logger.info(f"Session created: {session_id} | File: {filename} | Shape: {df.shape}")
        
        return {
            "session_id": session_id,
            "filename": filename,
            "profile": profile,
            "preview": df_to_safe_dict(df),
            "columns": df.columns.tolist(),
        }
    
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Upload error: {str(e)}\n{traceback.format_exc()}")
        raise HTTPException(status_code=500, detail="Failed to process uploaded file")


MISSING_STRATEGIES = {"mean", "median", "mode", "knn", "mice", "ffill", "bfill", "constant", "drop", "drop_row", "drop_column"}
OUTLIER_METHODS = {"iqr", "zscore", "isolation_forest"}
OUTLIER_ACTIONS = {"cap", "remove"}
ENCODING_STRATEGIES = {"label", "onehot", "binary", "target"}
SCALING_METHODS = {"standard", "minmax", "robust"}


def _bad(detail: str):
    raise HTTPException(status_code=400, detail=detail)


@app.post("/clean")
def clean_dataset(body: dict):
    """
    Apply cleaning operations to the uploaded dataset.

    Pipeline is split into two stages:
      1. export_df  — missing values + outliers + duplicates only.
                      Categorical columns are kept as original text.
                      This is what gets downloaded by the user.
      2. ml_df      — export_df further processed with encoding + scaling.
                      Used internally for feature selection / ML tasks.

    Every step that is actually applied is also recorded (in order, with its exact
    parameters) so the exported pipeline script can reproduce it.
    """
    try:
        session_id = body.get("session_id")
        session = get_session(session_id)
        if session.get("df") is None:
            _bad("No dataset in session")

        config = body.get("config") or {}
        if not isinstance(config, dict):
            _bad("config must be an object")
        target_col = config.get("target_column") or None

        df = session["df"].copy()
        log = []
        steps = []

        try:
            # ── STAGE 1: Human-readable cleaning (exported to CSV/XLSX) ──────────

            # --- Missing Value Handling ---
            handler = MissingValueHandler()
            for col, spec in (config.get("missing") or {}).items():
                strategy, value = (spec.get("strategy"), spec.get("value")) if isinstance(spec, dict) else (spec, None)
                strategy = str(strategy or "").lower()
                if strategy in ("", "none"):
                    continue
                if strategy not in MISSING_STRATEGIES:
                    _bad(f"Unknown missing-value strategy '{strategy}' for column '{col}'")
                if strategy == "constant" and value is None:
                    _bad(f"The 'constant' strategy for column '{col}' needs a value")
                if col in df.columns and df[col].isnull().sum() > 0:
                    before = int(df[col].isnull().sum())
                    df = handler.apply_strategy(df, col, strategy, constant_value=value)
                    if col in df.columns:
                        after = int(df[col].isnull().sum())
                        detail = f"Filled {before - after} nulls"
                    else:
                        detail = f"Dropped column with {before} nulls"
                    method = "drop_row" if strategy == "drop" else strategy
                    log.append({"step": "Missing Value", "column": col, "strategy": method, "detail": detail})
                    steps.append({"module": "missing", "method": method, "columns": [col],
                                  "params": {"value": value} if strategy == "constant" else {}})

            # --- Outlier Handling ---
            detector = OutlierDetector()
            for col, opts in (config.get("outliers") or {}).items():
                opts = opts if isinstance(opts, dict) else {}
                method = str(opts.get("method", "iqr")).lower()
                action = str(opts.get("action", "cap")).lower()
                if method not in OUTLIER_METHODS:
                    _bad(f"Unknown outlier method '{method}' for column '{col}'")
                if action not in OUTLIER_ACTIONS:
                    _bad(f"Unknown outlier action '{action}' for column '{col}'")
                if col in df.columns and pd.api.types.is_numeric_dtype(df[col]):
                    rows_before = len(df)
                    df = detector.apply_strategy(df, col, detect_method=method, action=action)
                    diff = rows_before - len(df)
                    log.append({"step": "Outlier Handling", "column": col,
                                "strategy": f"{method} -> {action}",
                                "detail": f"{diff} rows removed" if action == "remove" else "Values adjusted"})
                    steps.append({"module": "outlier", "method": method, "columns": [col], "params": {"action": action}})

            # --- Drop Duplicates ---
            if config.get("drop_duplicates", False):
                before = len(df)
                df = df.drop_duplicates()
                removed = before - len(df)
                steps.append({"module": "duplicates", "method": "drop", "columns": [], "params": {}})
                if removed > 0:
                    log.append({"step": "Duplicates", "column": "all", "strategy": "drop",
                                "detail": f"Removed {removed} duplicates"})

            # Save human-readable version for download (original text values preserved).
            # Restore original column dtypes so KNN/MICE float conversion doesn't leak
            # into the CSV (e.g. int column 25 → 25.0 → back to 25).
            export_df = restore_original_dtypes(df, session["df"])

            # ── STAGE 2: ML preprocessing (encoding + scaling) for feature selection ─
            ml_df = df.copy()

            # --- Dates and free text -> numeric features (applied to ml_df only) ---
            dt_cols = [c for c in (config.get("datetime") or []) if c in ml_df.columns]
            if dt_cols:
                step = {"module": "datetime", "method": "parts", "columns": dt_cols, "params": {}}
                ml_df = IDCFSSPipeline([step]).fit_transform(ml_df)
                steps.append(step)
                log.append({"step": "Date features", "column": ", ".join(dt_cols[:3]) + ("..." if len(dt_cols) > 3 else ""),
                            "strategy": "year, month, day, weekday", "detail": f"{len(dt_cols)} date column(s) expanded (ML only)"})
            text_cfg = config.get("text") or {}
            for method in ("basic", "tfidf"):
                tcols = [c for c, m in text_cfg.items() if str(m).lower() == method and c in ml_df.columns]
                if tcols:
                    step = {"module": "text", "method": method, "columns": tcols, "params": {}}
                    ml_df = IDCFSSPipeline([step]).fit_transform(ml_df)
                    steps.append(step)
                    log.append({"step": "Text features", "column": ", ".join(tcols[:3]) + ("..." if len(tcols) > 3 else ""),
                                "strategy": "length + word count" + (" + top words" if method == "tfidf" else ""),
                                "detail": f"{len(tcols)} text column(s) turned into numbers (ML only)"})

            # --- Categorical Encoding (applied to ml_df only) ---
            encoder = CategoricalEncoder()
            for col, strategy in (config.get("encoding") or {}).items():
                strategy = str(strategy or "").lower()
                if strategy in ("none", ""):
                    continue
                if strategy not in ENCODING_STRATEGIES:
                    _bad(f"Unknown encoding '{strategy}' for column '{col}'")
                if strategy == "target" and not target_col:
                    _bad(f"Target encoding for column '{col}' needs a target column")
                if col in ml_df.columns:
                    ml_df = encoder.apply_strategy(ml_df, col, strategy, target_col=target_col)
                    orig_unique = session['df'][col].nunique() if col in session['df'].columns else '?'
                    log.append({"step": "Encoding", "column": col, "strategy": strategy,
                                "detail": f"{orig_unique} unique values encoded (ML only)"})
                    steps.append({"module": "encoding", "method": strategy, "columns": [col],
                                  "params": {"target": target_col} if strategy == "target" else {}})

            # --- Feature Scaling (applied to ml_df only) ---
            scaling_cfg = config.get("scaling") or {}
            if scaling_cfg:
                scale_method = str(scaling_cfg.get("method", "standard")).lower()
                if scale_method not in SCALING_METHODS and scale_method not in ("none", ""):
                    _bad(f"Unknown scaling method '{scale_method}'")
                cols_to_scale = scaling_cfg.get("columns", []) or []
                valid_cols = [c for c in cols_to_scale
                              if c in ml_df.columns and pd.api.types.is_numeric_dtype(ml_df[c])]
                if valid_cols and scale_method in SCALING_METHODS:
                    ml_df = FeatureScaler().apply_strategy(ml_df, valid_cols, scale_method)
                    display_cols = ", ".join(valid_cols[:3]) + ("..." if len(valid_cols) > 3 else "")
                    log.append({"step": "Scaling", "column": display_cols, "strategy": scale_method,
                                "detail": f"{len(valid_cols)} columns scaled (ML only)"})
                    steps.append({"module": "scaling", "method": scale_method, "columns": valid_cols, "params": {}})

            # ── Profile is based on export_df so column types stay readable ────────
            cleaned_profile = DataProfiler(export_df, session.get("type_overrides")).get_profile()

            session["export_df"] = export_df          # human-readable → download
            session["ml_df"] = ml_df                  # encoded+scaled → feature selection
            session["cleaned_df"] = export_df         # alias kept for backwards compatibility
            session["cleaned_profile"] = cleaned_profile
            session["cleaning_log"] = log
            session["pipeline_steps"] = steps
            session["target_column"] = target_col
            session["encoding_map"] = encoder.get_encoding_map()
            # a fresh clean invalidates any earlier feature selection
            session["feature_importance"] = {}
            session["selected_features"] = []
            session["split"] = None            # an earlier split used the old settings
            commit(session_id, session)

            logger.info(
                f"Dataset cleaned: {session_id} | Steps: {len(log)} "
                f"| Export shape: {export_df.shape} | ML shape: {ml_df.shape}"
            )

            return {
                "session_id": session_id,
                "cleaned_profile": cleaned_profile,
                "cleaning_log": log,
                "preview": df_to_safe_dict(export_df),
                "columns": export_df.columns.tolist(),
            }

        except HTTPException:
            raise
        except Exception as e:
            logger.error(f"Cleaning pipeline error in session {session_id}: {str(e)}\n{traceback.format_exc()}")
            raise HTTPException(status_code=400, detail=f"Cleaning failed: {str(e)}")

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Clean endpoint error: {str(e)}\n{traceback.format_exc()}")
        raise HTTPException(status_code=500, detail="Internal server error during cleaning")


@app.post("/features")
def select_features(body: dict):
    """Run feature selection on the ML-processed (encoded+scaled) dataset."""
    try:
        session_id = body.get("session_id")
        session = get_session(session_id)
        # Prefer ml_df (encoded+scaled) for feature selection; fall back to export_df or raw df
        df = session.get("ml_df")
        if df is None:
            df = session.get("export_df")
        if df is None:
            df = session.get("cleaned_df")
        if df is None:
            df = session.get("df")
        
        if df is None:
            raise HTTPException(status_code=400, detail="No dataset available in session")
        
        config = body.get("config") or {}
        if not isinstance(config, dict):
            _bad("config must be an object")

        target_col = config.get("target_column") or session.get("target_column")
        method = str(config.get("method", "random_forest")).lower()
        try:
            requested = int(config.get("n_features", 10))
        except (TypeError, ValueError):
            requested = 10
        n_features = max(1, min(requested, max(1, len(df.columns) - 1)))

        num_cols = df.select_dtypes(include=np.number).columns.tolist()
        X_cols = [c for c in num_cols if c != target_col]

        if not X_cols:
            raise HTTPException(status_code=400, detail="No numeric feature columns found after preprocessing")

        selector = FeatureSelector()

        try:
            if method == "random_forest":
                if target_col and target_col in df.columns:
                    importance = selector.random_forest_importance(df, X_cols, target_col)
                else:
                    importance = {c: float(df[c].var()) for c in X_cols}
            elif method == "xgboost":
                if target_col and target_col in df.columns:
                    importance = selector.xgboost_importance(df, X_cols, target_col)
                else:
                    importance = {c: float(df[c].var()) for c in X_cols}
            elif method == "lasso":
                if target_col and target_col in df.columns:
                    selector.lasso_select(df, X_cols, target_col)
                    importance = {c: selector.get_importance_scores().get(c, 0.0) for c in X_cols}
                else:
                    importance = {c: float(df[c].var()) for c in X_cols}
            elif method == "anova":
                if target_col and target_col in df.columns:
                    selector.anova_f_select(df, X_cols, target_col, k=n_features)
                    importance = {c: selector.get_importance_scores().get(c, 0.0) for c in X_cols}
                else:
                    importance = {c: float(df[c].var()) for c in X_cols}
            elif method == "mutual_info":
                if target_col and target_col in df.columns:
                    selector.mutual_info_select(df, X_cols, target_col, k=n_features)
                    importance = {c: selector.get_importance_scores().get(c, 0.0) for c in X_cols}
                else:
                    importance = {c: float(df[c].var()) for c in X_cols}
            elif method == "correlation":
                kept = selector.correlation_filter(df)
                importance = {c: 1.0 if c in kept else 0.0 for c in X_cols}
            else:
                importance = {c: float(df[c].var()) for c in X_cols}

            sorted_features = sorted(importance.items(), key=lambda x: -x[1])
            selected_features = [f[0] for f in sorted_features[:n_features]]

            session["feature_importance"] = importance
            session["selected_features"] = selected_features
            session["target_column"] = target_col
            session["split"] = None
            commit(session_id, session)
            
            logger.info(f"Features selected: {session_id} | Method: {method} | Count: {len(selected_features)}")

            return {
                "session_id": session_id,
                "feature_importance": importance,
                "selected_features": selected_features,
                "all_features": X_cols,
            }
        
        except Exception as e:
            logger.error(f"Feature selection error: {str(e)}")
            raise HTTPException(status_code=400, detail=f"Feature selection failed: {str(e)}")

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Features endpoint error: {str(e)}\n{traceback.format_exc()}")
        raise HTTPException(status_code=500, detail="Internal server error during feature selection")


# ===== COLUMN TYPE OVERRIDE =====
def _convert_column(series: pd.Series, new_type: str) -> pd.Series:
    if new_type == "numeric":
        return pd.to_numeric(series, errors="coerce")
    if new_type == "datetime":
        try:
            return pd.to_datetime(series, errors="coerce", format="mixed")
        except (TypeError, ValueError):
            return pd.to_datetime(series, errors="coerce")
    # categorical / text: keep the original text, make whole-number floats read as 90210, not 90210.0
    if pd.api.types.is_float_dtype(series) and series.dropna().mod(1).eq(0).all():
        series = series.astype("Int64")
    return series.astype(str).where(series.notna(), None).astype(object)


@app.post("/retype")
def change_column_type(body: dict):
    """Tell IDCFSS what a column really is (for example a ZIP code is a category, not a number)."""
    session_id = body.get("session_id")
    session = get_session(session_id)
    col, new_type = body.get("column"), str(body.get("type", "")).lower()
    df = session["df"]
    if col not in df.columns:
        raise HTTPException(status_code=404, detail=f"Column '{col}' was not found.")
    if new_type not in COLUMN_TYPES:
        raise HTTPException(status_code=400, detail=f"Type must be one of: {', '.join(COLUMN_TYPES)}.")
    converted = _convert_column(df[col], new_type)
    lost = int(converted.isna().sum() - df[col].isna().sum())
    if new_type in ("numeric", "datetime") and lost > 0.5 * max(1, int(df[col].notna().sum())):
        raise HTTPException(status_code=400, detail=f"Most values in '{col}' cannot be read as {new_type}; the column was left unchanged.")
    df = df.copy()
    df[col] = converted
    session["df"] = df
    overrides = dict(session.get("type_overrides") or {})
    overrides[col] = new_type
    session["type_overrides"] = overrides
    session["profile"] = DataProfiler(df, overrides).get_profile()
    # everything computed from the old types is out of date
    for key in ("export_df", "ml_df", "cleaned_df", "cleaned_profile", "split"):
        session[key] = None
    session.update(cleaning_log=[], pipeline_steps=[], feature_importance={}, selected_features=[], encoding_map={})
    commit(session_id, session)
    return {"session_id": session_id, "profile": session["profile"], "preview": df_to_safe_dict(df),
            "columns": df.columns.tolist(), "values_lost": max(0, lost)}


# ===== LEAK-FREE SPLIT AND QUICK BASELINE MODEL =====
def _build_split(session: Dict[str, Any], cfg: Dict[str, Any]) -> Dict[str, Any]:
    """Split the RAW rows first, then learn the cleaning rules from the training rows only."""
    target = cfg.get("target_column") or session.get("target_column")
    if not target:
        raise ml_tools.MLError("Choose a target column first.")
    raw = session["df"]
    if target not in raw.columns:
        raise ml_tools.MLError(f"Target column '{target}' was not found.")
    task = ml_tools.detect_task(raw[target].dropna(), str(cfg.get("task", "auto")).lower())
    imbalance = str(cfg.get("imbalance", "none")).lower()
    if imbalance not in ml_tools.IMBALANCE_STRATEGIES:
        raise ml_tools.MLError(f"imbalance must be one of: {', '.join(sorted(ml_tools.IMBALANCE_STRATEGIES))}.")
    try:
        test_size = float(cfg.get("test_size", 0.2))
        seed = int(cfg.get("random_state", 42))
    except (TypeError, ValueError):
        raise ml_tools.MLError("test_size and random_state must be numbers.")
    train_raw, test_raw, info = ml_tools.split_raw(raw, target, task, test_size, bool(cfg.get("stratify", True)), seed)

    steps = [dict(s) for s in session.get("pipeline_steps", [])]
    selected = list(session.get("selected_features") or [])
    if selected and cfg.get("use_selected_features", True):
        steps.append({"module": "feature_selection", "method": "select",
                      "columns": selected + ([target] if target not in selected else []), "params": {}})
    pipe = IDCFSSPipeline(steps)
    train_ml = pipe.fit_transform(train_raw)          # learned from training rows only
    test_ml = pipe.transform(test_raw)                # re-uses what was learned: no leakage
    before = ml_tools.class_counts(train_ml[target]) if task == "classification" and target in train_ml else None
    train_final = ml_tools.resample(train_ml, target, imbalance, seed) if task == "classification" and target in train_ml else train_ml
    after = ml_tools.class_counts(train_final[target]) if before is not None else None
    return {"train": train_final, "test": test_ml, "target": target, "task": task, "imbalance": imbalance, "seed": seed,
            "summary": {"task": task, "target": target, "train_rows": int(len(train_final)), "test_rows": int(len(test_ml)),
                        "train_rows_before_balancing": int(len(train_ml)),
                        "rows_dropped_from_training": int(len(train_raw) - len(train_ml)),
                        "rows_without_target": info["rows_without_target"], "stratified": info["stratified"],
                        "columns": train_final.columns.tolist(), "imbalance": imbalance,
                        "class_counts_before": before, "class_counts_after": after,
                        "note": "Cleaning rules were learned from the training rows only and then applied to the test rows."}}


@app.post("/split")
def split_dataset(body: dict):
    session_id = body.get("session_id")
    session = get_session(session_id)
    try:
        result = _build_split(session, body.get("config") or {})
    except ml_tools.MLError as e:
        raise HTTPException(status_code=400, detail=str(e))
    session["split"] = result
    commit(session_id, session)
    return {"session_id": session_id, **result["summary"]}


@app.post("/baseline")
def baseline_model(body: dict):
    """Train a quick model on the training rows and score it on the held-out rows."""
    session_id = body.get("session_id")
    session = get_session(session_id)
    cfg = body.get("config") or {}
    try:
        split = _build_split(session, cfg)
        out = ml_tools.run_baseline(split["train"], split["test"], split["target"], split["task"],
                                    str(cfg.get("model", "random_forest")).lower(), split["imbalance"], split["seed"])
    except ml_tools.MLError as e:
        raise HTTPException(status_code=400, detail=str(e))
    session["split"] = split
    commit(session_id, session)
    return {"session_id": session_id, "split": split["summary"], **out}


# ===== BEFORE / AFTER COMPARISON =====
@app.get("/compare/{session_id}")
def compare_column(session_id: str, column: str):
    session = get_session(session_id)
    before, after = session["df"], session.get("export_df")
    if after is None:
        raise HTTPException(status_code=400, detail="Run the cleaning step first.")
    if column not in before.columns:
        raise HTTPException(status_code=404, detail=f"Column '{column}' was not found.")
    if column not in after.columns:
        return {"column": column, "removed": True}
    b, a = before[column], after[column]
    out = {"column": column, "rows_before": int(len(b)), "rows_after": int(len(a)),
           "missing_before": int(b.isna().sum()), "missing_after": int(a.isna().sum())}
    if pd.api.types.is_numeric_dtype(b) and pd.api.types.is_numeric_dtype(a) and not pd.api.types.is_bool_dtype(b):
        both = pd.concat([b.dropna(), a.dropna()]).astype(float)
        if both.empty:
            return {**out, "type": "numeric", "edges": [], "before": [], "after": []}
        edges = np.histogram_bin_edges(both, bins=20)
        hb, _ = np.histogram(b.dropna().astype(float), bins=edges)
        ha, _ = np.histogram(a.dropna().astype(float), bins=edges)
        stat = lambda x: {"mean": None if x.dropna().empty else round(float(x.mean()), 4),
                          "std": None if x.dropna().size < 2 else round(float(x.std()), 4)}
        return {**out, "type": "numeric", "edges": [round(float(e), 4) for e in edges], "before": hb.tolist(),
                "after": ha.tolist(), "stats_before": stat(b), "stats_after": stat(a)}
    top = pd.concat([b.astype(str), a.astype(str)]).value_counts().head(8).index
    cnt = lambda x: x.astype(str).value_counts()
    cb, ca = cnt(b), cnt(a)
    return {**out, "type": "categorical", "labels": [str(t) for t in top],
            "before": [int(cb.get(t, 0)) for t in top], "after": [int(ca.get(t, 0)) for t in top]}


@app.get("/report/{session_id}", response_class=HTMLResponse)
async def get_report(session_id: str):
    """Return the HTML quality report for a session."""
    try:
        session = get_session(session_id)
        html = generate_html_report(
            session["profile"],
            session.get("cleaned_profile") or session["profile"],
            session.get("cleaning_log", []),
            session.get("feature_importance", {}),
            session.get("selected_features", []),
            session.get("encoding_map", {}),
        )
        logger.info(f"Report generated: {session_id}")
        return HTMLResponse(content=html)
    
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Report generation error: {str(e)}")
        raise HTTPException(status_code=500, detail="Failed to generate report")


@app.get("/download/{session_id}")
async def download_cleaned(session_id: str, format: str = "csv", part: str = "cleaned", safe: bool = True):
    """
    Download the cleaned (human-readable) dataset as CSV or XLSX.

    part=train|test gives the ML-ready (encoded and scaled) split made in step 5.
    safe=true (default) stops spreadsheet programs from running text that starts with = + - @ as a formula.
    """
    try:
        session = get_session(session_id)
        if format not in ["csv", "xlsx"]:
            raise HTTPException(status_code=400, detail="Format must be 'csv' or 'xlsx'")

        if part not in ("cleaned", "train", "test"):
            raise HTTPException(status_code=400, detail="part must be 'cleaned', 'train' or 'test'")
        if part != "cleaned":
            split = session.get("split")
            if not split:
                raise HTTPException(status_code=400, detail="Create a train/test split first (step 5).")
            df = split[part]
        else:
            # Always export the human-readable version (original categorical text preserved,
            # no encoding or scaling applied).  Fall back to raw df if cleaning hasn't run yet.
            df = session.get("export_df")
            if df is None:
                df = session.get("cleaned_df")
            if df is None:
                df = session.get("df")

        if df is None:
            raise HTTPException(status_code=400, detail="No dataset available in session")
        if safe:
            df = spreadsheet_safe(df)
        stem = "idcfss_cleaned" if part == "cleaned" else f"idcfss_{part}_ml_ready"

        try:
            if format == "xlsx":
                output = io.BytesIO()
                with pd.ExcelWriter(output, engine="openpyxl") as writer:
                    df.to_excel(writer, index=False)
                output.seek(0)
                logger.info(f"Dataset exported: {session_id} | Format: xlsx | Size: {len(output.getvalue())} bytes")
                return StreamingResponse(
                    output,
                    media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f'attachment; filename="{stem}.xlsx"'}
                )
            else:
                output = io.StringIO()
                df.to_csv(output, index=False)
                output.seek(0)
                content = output.getvalue().encode()
                logger.info(f"Dataset exported: {session_id} | Format: csv | Size: {len(content)} bytes")
                return StreamingResponse(
                    io.BytesIO(content),
                    media_type="text/csv",
                    headers={"Content-Disposition": f'attachment; filename="{stem}.csv"'}
                )
        except Exception as e:
            logger.error(f"Export error for {session_id}: {str(e)}")
            raise HTTPException(status_code=500, detail="Failed to export dataset")
    
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Download endpoint error: {str(e)}")
        raise HTTPException(status_code=500, detail="Internal server error")


@app.get("/pipeline/{session_id}")
async def download_pipeline(session_id: str, format: str = "json"):
    """Download the preprocessing pipeline as JSON or Python code."""
    try:
        session = get_session(session_id)
        if format not in ["json", "python"]:
            raise HTTPException(status_code=400, detail="Format must be 'json' or 'python'")

        try:
            exporter = PipelineExporter()
            for step in session.get("pipeline_steps", []):
                exporter.add_step(step["module"], step["method"], step["columns"], step.get("params"))

            selected = list(session.get("selected_features", []))
            if selected:
                target = session.get("target_column")
                if target and target not in selected:
                    selected.append(target)       # keep the label next to the chosen features
                exporter.add_step("feature_selection", "select", selected)

            if format == "python":
                code = exporter.to_python_code()
                logger.info(f"Pipeline exported: {session_id} | Format: python")
                return StreamingResponse(
                    io.BytesIO(code.encode()),
                    media_type="text/x-python",
                    headers={"Content-Disposition": 'attachment; filename="idcfss_pipeline.py"'}
                )
            else:
                json_str = exporter.to_json()
                logger.info(f"Pipeline exported: {session_id} | Format: json")
                return StreamingResponse(
                    io.BytesIO(json_str.encode()),
                    media_type="application/json",
                    headers={"Content-Disposition": 'attachment; filename="idcfss_pipeline.json"'}
                )
        except Exception as e:
            logger.error(f"Pipeline export error: {str(e)}")
            raise HTTPException(status_code=500, detail="Failed to export pipeline")
    
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Pipeline endpoint error: {str(e)}")
        raise HTTPException(status_code=500, detail="Internal server error")


@app.delete("/session/{session_id}")
async def delete_session(session_id: str):
    """Delete a session and its data immediately."""
    try:
        existed = store.delete(session_id)
        if existed:
            logger.info("Session deleted")
            return {"status": "deleted", "session_id": session_id}
        raise HTTPException(status_code=404, detail="Session not found")
    
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Session deletion error: {str(e)}")
        raise HTTPException(status_code=500, detail="Failed to delete session")


if __name__ == "__main__":
    import uvicorn

    host = os.getenv("HOST", "0.0.0.0")
    port = _env_int("PORT", 8000)
    logger.info(f"Starting IDCFSS | Environment: {ENVIRONMENT} | {host}:{port}")
    uvicorn.run("main:app", host=host, port=port, reload=ENVIRONMENT == "development")
