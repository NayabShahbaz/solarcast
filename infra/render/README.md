# Cloud deployment: Render (Member 3)

The live service runs on two free **Render** web services, from the images CI built and CD
published:

| Service | What it runs | Link |
|---|---|---|
| `solarcast-web` | Streamlit website, calls the API | https://solarcast-web.onrender.com |
| `solarcast-api` | FastAPI: `/health`, `/model-info`, `/predict` | https://solarcast-api.onrender.com |

## How a deployment happens

```
push to main ─► CI (lint, pytest, build both images) ─► CD
CD:  build + push  ghcr.io/nayabshahbaz/solarcast-{api,dashboard}:<commit sha>  (and :latest)
     scripts/deploy_render.py  →  both services deploy exactly that image
     wait until both are live  →  scripts/smoke_test.py on the live API
```

- **Same image everywhere:** Render pulls the public GHCR image; nothing is rebuilt from source.
- **Model:** the API downloads `solarcast-tft@production` from DagsHub MLflow at start-up, using
  the DagsHub login stored as Render environment variables (never in a file or the image).
- **Data check:** the website reads Member 1's latest drift check from the DagsHub bucket with
  the same DagsHub token.
- **Rollback:** Actions → CD → *Run workflow* → enter an older commit SHA as `tag`.
- **Free plan:** 512 MB RAM, 0.1 CPU. A service sleeps after 15 minutes without visits; the next
  visit wakes it. The API then takes a few minutes, because it downloads and loads the model on
  a small CPU. The website shows "isn't available right now" with a *Check again* button until
  it's ready.
- We first planned Hugging Face Spaces, but Docker Spaces now need a paid plan.

## One-time setup

1. **Render account (Member 3):** sign up at render.com with GitHub (no card). Account
   Settings → API Keys → create a key with *Services: read & write*, *Deploys: read*,
   *Monitoring: read*.
2. **First deployment (Member 3, by hand):** put `RENDER_API_KEY` in `.env` (git-ignored), then
   `python scripts/deploy_render.py --tag <commit sha on main> --wait 1500`. This creates both
   services.
3. **Automatic deployments (repo admin):** add the GitHub secret `RENDER_API_KEY` (Settings →
   Secrets and variables → Actions). `DAGSHUB_USER` and `DAGSHUB_TOKEN` are already there. Until
   the key is added, CD publishes the images and skips the deploy step.

## Check it

```bash
python scripts/smoke_test.py https://solarcast-api.onrender.com --wait 900
```

Service logs (one JSON line per request with request id, model version, duration, status and
error category): Render dashboard → `solarcast-api` → **Logs**.
