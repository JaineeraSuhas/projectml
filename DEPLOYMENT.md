# Deploying IDCFSS

IDCFSS has two parts:

* **the website** (`frontend/`): plain HTML/CSS/JavaScript, no build step
* **the backend** (`backend/`): the Python server that cleans your data

The recommended setup is **website on Vercel + backend on Render** (both have free plans).
You can also run everything on one server, see the end of this page.

## Why the backend is not on Vercel too

* Vercel functions accept at most about **4.5 MB per request**, so real CSV files would not upload.
* Your dataset is kept **in memory** between the five steps. Vercel runs each request on a short-lived
  instance, so the data would randomly disappear.
* pandas + scikit-learn + XGBoost are too big for a Vercel function.

So Vercel serves the pages and a Python host runs the server. The website talks to the backend directly.

## Step 1: the backend on Render

1. Go to [render.com](https://render.com) → **New → Blueprint** → choose this repository.
   It reads `render.yaml` (Python 3.12, one worker, health check on `/health`).
2. Render asks for **`ALLOWED_ORIGINS`**. For now type `*`; you will tighten it in step 4.
3. Wait for the first build (a few minutes). Copy the address Render gives you,
   for example `https://idcfss-api.onrender.com`.
4. Open `https://idcfss-api.onrender.com/health`: you should see `"status": "healthy"`.

The free plan sleeps when idle; the first visit afterwards takes about a minute to wake up.

*Railway or any host that reads a `Procfile` works too. Set `TRUST_PROXY=true`.*

## Step 2: tell the website where the backend is

Put the backend's address in [`frontend/config.js`](frontend/config.js) (the `BACKEND` line) and commit it.
The website uses that address everywhere except on your own computer, where it uses the local server:

```js
var BACKEND = "https://idcfss-api.onrender.com";
```

## Step 3: the website on Vercel

1. On [vercel.com](https://vercel.com): **Add New → Project** → import this repository.
2. Leave the settings alone. `vercel.json` already says: serve the `frontend` folder as a static site.
3. Deploy. You get an address like `https://idcfss.vercel.app`.

## Step 4: let only your website call the backend

In Render → your service → **Environment**, change `ALLOWED_ORIGINS` to your Vercel address:

```
https://idcfss.vercel.app
```

To also allow Vercel preview deployments, add `ALLOWED_ORIGIN_REGEX` = `https://idcfss.*\.vercel\.app`.

## Check that it works

Open the Vercel address, upload a small CSV and go through all five steps, then download the CSV,
the Python script and open the quality report. The footer shows the live limits from the backend.

## Custom domain

Add it in Vercel (website) and, if you want, in Render (backend, for example `api.yourdomain.com`),
then create the DNS records they show. Update `config.js` and `ALLOWED_ORIGINS` to the new addresses.

## Commit author shown on Vercel

Vercel shows the git author of each commit. Commits are credited to whichever GitHub account owns the
author's e-mail address, so set your git identity to your own account before committing:

```bash
git config --global user.name  "Your Name"
git config --global user.email "<id>+<username>@users.noreply.github.com"   # GitHub → Settings → Emails
```

## One server for everything (alternative)

The Python server also serves the website, so you can host just that one service:

```bash
cd backend
uvicorn main:app --host 0.0.0.0 --port $PORT --workers 1 --proxy-headers
```

Leave `frontend/config.js` empty and open the server's address. This is also how you run it locally.

## Running more than one copy (scaling)

By default datasets live in the server's memory, so run **one** instance. To run several workers or several
copies, move the datasets somewhere they can all reach, with one setting:

| `SESSION_BACKEND` | Use it when | Also set |
|---|---|---|
| `memory` (default) | One instance, simplest and fastest | nothing |
| `disk` | Several workers on one machine, or you want sessions to survive a restart | `SESSION_DIR` (a folder all workers share) |
| `redis` | Several machines/containers behind a load balancer | `REDIS_URL` (Render Key Value, Upstash, Railway Redis, ...) |

Then you can raise the worker count, for example `--workers 4`. Rate limits are counted per copy.
The disk and Redis backends keep each dataset until it expires, so size the disk or Redis accordingly.

## Rules for the backend

* **Memory:** a pandas DataFrame takes several times its file size. Plan roughly **512 MB RAM** for the defaults
  (25 MB files, 40 sessions). On a smaller machine lower `MAX_FILE_SIZE`, `MAX_MEMORY_MB` and `MAX_SESSIONS`.
* **Why 25 MB?** A CSV becomes a table in memory that is several times bigger than the file, and the free
  Render plan has about 512 MB of memory in total. 25 MB keeps the server from running out of memory when a
  few people use it at once. The limit protects the site; it is not a technical ceiling.
* **Raising it:** in Render → your service → **Environment**, change these together, then redeploy:

  | Instance memory | `MAX_FILE_SIZE` | `MAX_MEMORY_MB` | `MAX_UNCOMPRESSED_MB` | `MAX_SESSIONS` |
  |---|---|---|---|---|
  | 512 MB (free) | 25 (default) | 400 | 150 | 40 |
  | 2 GB (paid) | 100 | 1200 | 500 | 20 |
  | 4 GB (paid) | 200 | 2400 | 1000 | 20 |

  Uploads go straight from the browser to this backend, so Vercel's own 4.5 MB limit does not apply.
* **Larger files without paying:** compressed uploads (`.csv.gz`, `.zip`) let people send up to `MAX_UNCOMPRESSED_MB` of data
  through the `MAX_FILE_SIZE` limit. Raise `MAX_MEMORY_MB` only together with the instance's RAM.

## Troubleshooting

| Symptom | Likely cause |
|---|---|
| Website loads but upload fails right away | `frontend/config.js` still empty, or `ALLOWED_ORIGINS` does not match your Vercel address exactly (no trailing slash). |
| First click takes a minute | The free Render plan was asleep. |
| "Too many requests" | Rate limit. On Render keep `TRUST_PROXY=true`. |
| "Session not found or expired" | Idle longer than `SESSION_TIMEOUT`, or the backend restarted, or several workers run with `SESSION_BACKEND=memory`. |
| Out-of-memory restarts | Lower `MAX_FILE_SIZE`, `MAX_ROWS`, `MAX_SESSIONS`, or use a bigger instance. |
