# Cloud deployment: Hugging Face Spaces (Member 3)

The live service runs on two free **Hugging Face Docker Spaces** (CPU basic: 2 vCPU, 16 GB RAM,
enough for CPU PyTorch):

| Space | What it runs | Link |
|---|---|---|
| `<HF_SPACE_OWNER>/solarcast-api` | FastAPI service: `/health`, `/model-info`, `/predict` | `https://<owner>-solarcast-api.hf.space` |
| `<HF_SPACE_OWNER>/solarcast-web` | Streamlit website, calls the API Space | `https://<owner>-solarcast-web.hf.space` |

## How a deployment happens

```
push to main ─► CI (lint, pytest, build both images) ─► CD
CD:  build + push  ghcr.io/nayabshahbaz/solarcast-{api,dashboard}:<commit sha>  (and :latest)
     scripts/deploy_hf.py  →  each Space's Dockerfile becomes "FROM <that image>"
     wait until both Spaces are RUNNING  →  scripts/smoke_test.py on the live API
```

- **Same image everywhere:** the Spaces don't rebuild from source; they run the exact image CI
  built and CD published.
- **Model:** the API downloads `solarcast-tft@production` from DagsHub MLflow at startup. CD copies
  the DagsHub login into the API Space as **Space secrets**; it never appears in any file.
- **Data check on the website:** the website Space reads Member 1's newest drift check
  (`monitoring/latest.json` in the DagsHub bucket). CD gives it the DagsHub token as the Space
  secret `DAGSHUB_TOKEN` (read access is enough) and `DAGSHUB_REPO_OWNER` / `DAGSHUB_REPO` as variables.
- **Rollback:** Actions → CD → *Run workflow* → enter an older commit SHA as `tag`.
- **Free tier note:** a Space sleeps after ~48 h without visits; the first visit then wakes it
  (about a minute, while the model downloads).

## One-time setup

**1. Hugging Face (Member 3).** Create a free account at huggingface.co. Then Settings → Access
Tokens → *Create new token* → type **Write**. Keep it private: it goes only into GitHub secrets.

**2. GitHub secrets and variable (repo admin: Member 1).** Repo → Settings → Secrets and
variables → Actions:

| Kind | Name | Value |
|---|---|---|
| Secret | `HF_TOKEN` | the Hugging Face write token |
| Secret | `DAGSHUB_USER` | DagsHub user name with read access to the repo |
| Secret | `DAGSHUB_TOKEN` | that user's DagsHub token (model download + the website's data check) |
| Variable | `HF_SPACE_OWNER` | the Hugging Face user name (the Spaces are created there) |

Deployment is skipped while `HF_SPACE_OWNER` is empty, so CI/CD stays green before this is done.

**3. Make the images public (repo admin, once, after the first CD run).** CD's first run publishes
`solarcast-api` and `solarcast-dashboard` under github.com/NayabShahbaz → *Packages*. New packages
are private and Hugging Face can't pull private images: open each package → Package settings →
Change visibility → **Public**. Then re-run the CD workflow (Actions → CD → Run workflow).

**4. Check it.** The CD log ends with the smoke test (health, real forecast, invalid request).
By hand:

```bash
python scripts/smoke_test.py https://<owner>-solarcast-api.hf.space --wait 600
```

Service logs (one JSON line per request with request id, model version, duration, status and
error category): open the API Space → **Logs**.
