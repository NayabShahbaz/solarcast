# D2: containers, CI/CD, deployment and website (Member 3)

## Containers

Two images are built from the repository:

| Image | Base | What it runs | Health check |
|---|---|---|---|
| `docker/api.Dockerfile` | `python:3.11-slim`, CPU-only PyTorch | FastAPI on :8000 | `GET /health` (ready only once the model has loaded) |
| `docker/dashboard.Dockerfile` | `python:3.11-slim` | Streamlit website on :8501 | Streamlit's `/_stcore/health` |

- `docker/serve-constraints.txt` pins the model libraries to the versions used in training, so the
  saved TFT and its preprocessing load exactly as trained.
- **No data, models or secrets are in the images.** `.dockerignore` keeps out `data/`, `models/`,
  `mlruns/`, `.env`, `.dvc/config.local` and every report except `reports/eval.json`.
- At start-up the API downloads `solarcast-tft@production` (version 2) from DagsHub MLflow. The
  DagsHub login comes from environment variables, never from a file in the image.
- **Volumes** (`docker-compose.yml`):
  - `model_artifacts:/app/models` caches the downloaded model.
  - `api_logs:/app/logs` keeps the service logs.
  - `./data/interim:/app/data/interim` holds the forecast log that the monitoring pipeline reads.
  - `./reports` is mounted read-only into the website.
- Containers run as a non-root user (uid 1000).

`docker compose up --build` was tested from a **fresh clone** with only `.env` added:

- both containers were `healthy`;
- the API loaded model version 2;
- the smoke test passed (health, a real 24-hour forecast, a 167-hour request rejected with 422);
- the forecast log was written for monitoring.

## CI/CD (GitHub Actions)

```
every push / PR ─► CI: ruff ─► pytest ─► build API + website images (no push)
main, CI green  ─► CD: push ghcr.io/nayabshahbaz/solarcast-{api,dashboard}:<commit sha>
                       ─► point both Render services at those images (scripts/deploy_render.py)
                       ─► wait until running ─► smoke-test the live API (scripts/smoke_test.py)
```

- **CD runs only after CI succeeds on `main`.** Pull requests only test and build.
- `main` is protected: changes go in only through a PR with green CI.
- Credentials are GitHub secrets: `RENDER_API_KEY`, `DAGSHUB_USER`, `DAGSHUB_TOKEN`. CD stores the
  DagsHub login as Render environment variables of the two services.
- **Rollback:** run CD by hand with an older commit SHA.

## Deployment (Render)

Two free Render web services (512 MB RAM, 0.1 CPU each; the API needs about 450 MB):

- `solarcast-api` (https://solarcast-api.onrender.com);
- `solarcast-web` (https://solarcast-web.onrender.com), which calls the API.

Each service pulls the published `ghcr.io/...:<sha>` image. The cloud therefore runs **the
same image that CI built and tested**; nothing is rebuilt from source. The API writes one JSON
log line per request with:

- request id;
- model version;
- duration;
- HTTP status;
- success flag;
- error category.

These lines appear under the service's *Logs* tab on Render. Setup and checks:
[infra/render/README.md](../../infra/render/README.md).

## Website

The website was written for someone with a rooftop system, not a data scientist. The visitor:

1. enters the size of their system in kW;
2. keeps the default, the latest 7 days of real Lahore weather from Open-Meteo (panel output
   estimated with Member 1's PV model, as in the daily pipeline), or picks an example week or
   uploads their own readings (Open-Meteo rate-limits Render's shared address, so the hourly
   `Live weather` GitHub Actions job stores that week in the DagsHub bucket and the website reads it);
3. presses **Show tomorrow's forecast**.

The page then shows:

- a one-line answer, e.g. "about 22 kWh tomorrow, most of it between 9 am and 4 pm";
- three numbers: expected total, likely range, sunniest hour;
- an hourly chart with a shaded "likely range";
- the hourly table and a CSV download.

Two more tabs:

- **How accurate is it?** Average error on test data for the forecast model and a simple
  comparison method.
- **System check.** Is the service online, which model version is served, did the latest weather
  check find unusual changes, and was a model update requested? This is the monitoring summary.
  It reads Member 1's newest daily check from the team's DagsHub bucket and uses the same rule:
  a site has drifted only when more than half of its inputs drift
  (`website_system_check.jpg`).

The website calls the real API. If the API is down it says so in plain words and disables the
button.

## Problems faced

- **Docker paths.** The API and website images installed the package into site-packages, so
  every path pointed to the wrong folder. Fixed by installing the code in editable mode from
  `/app/src`, after a cached dependency layer.
- **Permissions.** Named volumes were created owned by root, so the non-root API could not write
  its logs. Fixed by creating and chowning the folders in the image.
- **Missing `forecast_date`.** After the API contract changed, the website still sent requests
  without `forecast_date`. Fixed, with a test that runs the website against the real FastAPI app.
- **Slow installs.** pip backtracked for over 10 minutes on this dependency set. CI and
  `requirements.txt` use uv instead.
- **Cloud choice.** We moved from the planned AWS EC2 to Hugging Face Spaces, then found Docker
  Spaces now need a paid plan. Render's free plan runs our published images without a card; the
  trade-off is 512 MB / 0.1 CPU and sleeping after 15 idle minutes. We checked beforehand that
  the API fits: in a container limited to 512 MB and 0.1 CPU it stayed under 230 MB while loading.
