# Deploying IDCFSS

IDCFSS is **one container**: the Python server serves the website and the API on the same address,
so there is nothing else to host.

## Read this first

* **Run exactly one worker/instance.** Datasets are kept in memory, so a second process would not see
  the first one's uploads. The Dockerfile, Procfile and `render.yaml` already do this.
* **Memory:** a pandas DataFrame takes several times its file size. Plan roughly **512 MB RAM** for the
  defaults (25 MB files, 40 sessions). On a smaller machine lower `MAX_FILE_SIZE` and `MAX_SESSIONS`.
* **Not Vercel / Netlify.** Serverless functions forget in-memory sessions between requests, and
  pandas + scikit-learn + XGBoost are too large for their bundle limits. Use a container host.

## Option A — Render (easiest, has a free plan)

1. Push this repo to GitHub (already done).
2. On render.com: **New → Blueprint** → pick the repo. It reads `render.yaml`.
3. Wait for the build. Your site is at `https://idcfss.onrender.com` (or similar).

The free plan sleeps after inactivity; the first visit afterwards takes about a minute to wake up.

## Option B — Railway / any Procfile host

1. New project → deploy from the GitHub repo. `Procfile` and `requirements.txt` are detected.
2. Add the variable `TRUST_PROXY=true`.
3. Generate a public domain.

## Option C — Your own server or VPS (Docker)

```bash
git clone https://github.com/JaineeraSuhas/projectml.git && cd projectml
docker compose up -d --build
curl http://localhost:8000/health
```

Put HTTPS in front. With [Caddy](https://caddyserver.com) this is the whole config
(set `TRUST_PROXY=true` in `docker-compose.yml` as well):

```
idcfss.yourdomain.com {
    reverse_proxy localhost:8000
    request_body {
        max_size 30MB
    }
}
```

## Custom domain

Add the domain in your host's dashboard, then create the DNS record it shows (usually a `CNAME`).
HTTPS certificates are issued automatically by Render and Railway.

## Checking that it works

* `GET /health` returns `{"status": "healthy", ...}` and the active limits.
* Open the site, click a sample dataset and go through all five steps.
* Logs show one line per upload, clean and export (no file contents).

## Troubleshooting

| Symptom | Likely cause |
|---|---|
| Upload says "Too many requests" | You hit the rate limit. Behind a proxy set `TRUST_PROXY=true`, otherwise everyone shares one limit. |
| "Session not found or expired" | The dataset was idle past `SESSION_TIMEOUT`, or the server restarted or has several workers. |
| Out-of-memory restarts | Lower `MAX_FILE_SIZE`, `MAX_ROWS` and `MAX_SESSIONS`, or use a bigger instance. |
| Page loads but is unstyled | The `frontend/` folder was not copied next to `backend/` (or set `FRONTEND_DIR`). |

## Growing beyond one instance

Move sessions out of memory (Redis for the metadata, object storage for the data frames), then run
several workers behind a load balancer. Until then, a single instance comfortably serves many users.
