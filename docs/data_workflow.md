# Data workflow (Member 1)

Everything here is run from the repo root with the virtual environment active.
Data decisions and column rules: [data_contract.md](data_contract.md).

## 1. Environment (once per machine)

The project needs **Python 3.11** (3.13 is too new for PyTorch Forecasting / Evidently).

```bash
py -3.11 -m venv .venv                     # Windows; macOS/Linux: python3.11 -m venv .venv
.venv\Scripts\activate                     # macOS/Linux: source .venv/bin/activate
pip install uv                             # plain pip backtracks for 10+ minutes on this stack
uv pip install -e ".[data,api,dev]"        # Member 2 adds ,train ; Member 3 adds ,dashboard
copy .env.example .env                     # macOS/Linux: cp ; then fill in DagsHub values
pytest
```

## 2. Where data lives

| What | Path | Versioned by |
|---|---|---|
| Historical API pulls (PVGIS, Open-Meteo, NASA POWER) | `data/raw/<source>/` | **DVC**: `ingest` stage output |
| Training dataset + `metadata.json` | `data/processed/` | **DVC**: `preprocess` stage output |
| Validation report | `reports/validation.json` | **DVC metrics** (in git) |
| Daily state: recent actuals, `/predict` history, forecast inputs, daily pulls | `data/interim/` | DagsHub bucket `daily/` |
| Monitoring output for the dashboard | `reports/monitoring/` | DagsHub bucket `monitoring/` |
| Experiments and models | — | DagsHub MLflow (Member 2) |

Everything remote lives in **one DagsHub repo**,
[NayabShahbaz/solarcast](https://dagshub.com/NayabShahbaz/solarcast), connected to the GitHub repo.

### Looking at the data

The files are parquet (binary), so open them with the peek script rather than a text editor:

```bash
python scripts/peek_data.py                         # every data file with its row/column count
python scripts/peek_data.py data/raw/open_meteo     # columns, types, date range, daytime sample
python scripts/peek_data.py data/raw --csv          # export to data/interim/preview/*.csv (git-ignored, opens in Excel)
```

Raw files are stored *after* parsing: the API JSON is already turned into our column names
(`schemas.py`) with UTC start-of-hour timestamps, but no cleaning has been applied yet.
On the web, DagsHub shows the DVC-tracked `data/` folder in the repo's file browser.

## 3. Get the exact dataset someone else used

```bash
git checkout <commit-or-tag>      # e.g. data-v1, or the dataset_version logged in MLflow
dvc pull
```

## 4. Run the pipeline

### Reproducible batch pipeline (`dvc.yaml`)

```bash
dvc repro            # ingest -> preprocess -> validate -> train_baseline, train_tft -> evaluate
dvc repro validate   # just the data stages (Member 1)
dvc dag              # draw the pipeline
dvc metrics show     # validation.json + eval.json
```

| Stage | Command | Output |
|---|---|---|
| `ingest` | `python -m solarcast.data.stages ingest` | `data/raw/` |
| `preprocess` | `python -m solarcast.data.stages preprocess` | `data/processed/` |
| `validate` | `python -m solarcast.data.stages validate` | `reports/validation.json`; **non-zero exit stops the pipeline** |
| `train_baseline`, `train_tft` | `python -m solarcast.models.train --model …` (Member 2) | `models/<model>/` + MLflow runs |
| `evaluate` | `python -m solarcast.models.evaluate` (Member 2) | `reports/eval.json` |

Activate the venv first, because stages call `python`. DVC reruns a stage only when its code,
params (`params.yaml`) or inputs change. `dvc repro --force` rebuilds everything from scratch.

### Prefect flows (scheduling, retries, retraining)

| Command | What it does | When |
|---|---|---|
| `python -m solarcast.flows.ingestion_flow --mode history` | runs `dvc repro validate` under Prefect | once, or when sites/dates change |
| `python -m solarcast.flows.ingestion_flow --mode daily` | the last 15 days of weather + pseudo-actuals (further back, up to 92 days, to fill any missing hours) → `data/interim/recent/`, measured hours only; the evening hours after the run, which exist only as a forecast → `data/interim/recent_forecast/`; the checked 168 h for tomorrow's `/predict` → `data/interim/history/`; tomorrow's weather forecast → `data/interim/forecast_inputs/` | daily, 20:00 PKT |
| `python -m solarcast.data.history [--fetch] [--date YYYY-MM-DD]` | just the `/predict` history (no Prefect); `--fetch` runs the daily ingestion first | by hand / debugging |
| `python -m solarcast.flows.retraining_flow` | Evidently drift + forecast errors → `reports/monitoring/latest.json` → retrain if triggered | daily, 20:30 PKT |
| `python -m solarcast.flows.retraining_flow --demo-drift` | same, with a controlled smog-like shift: shows drift → retraining | demo |
| `python -m solarcast.flows.retraining_flow --dry-run` | decides and logs `RETRAIN TRIGGERED` / `NOT TRIGGERED`, but never trains or touches the registry | testing / evidence |
| `python -m solarcast.monitoring.drift [--demo-drift]` | drift + errors + retrain decision → `reports/monitoring/` only. **Never trains** and never touches MLflow | by hand / evidence |
| `python -m solarcast.flows.training_flow [--force]` | runs `dvc repro evaluate` (training stages); `--force` retrains even if nothing changed | on demand / triggered |
| `python -m solarcast.flows.schedules` | serves the two daily deployments (needs `prefect server start`) | on the server |

**The single workflow command** (completion check): `dvc repro` gets, validates and produces
the dataset, then runs training on it.

Each flow starts a temporary local Prefect server if `PREFECT_API_URL` is not set. To see runs
in the UI, run `prefect server start`, open http://127.0.0.1:4200 and set
`PREFECT_API_URL=http://127.0.0.1:4200/api` in `.env`.

### Real rooftop data (Member 1's machine only)

Raw portal exports go in `data/inverter/home_01/` exactly as downloaded (git-ignored, never
pushed: they contain the serial number and user name). Any mix of Device MonthlyReport,
Owner MonthlyReport and Device DailyReport files works, and overlaps are removed.

```bash
python -m solarcast.data.real          # -> data/real/lahore_home_01/{hourly,daily}.parquet + summary.json
dvc add data/real                      # version the cleaned data (no identifiers)
dvc push
git add data/real.dvc && git commit -m "data: real site, exports up to <date>"
```

It's a separate command, not a `dvc.yaml` stage: teammates don't have the raw exports, so a
stage would break their `dvc repro`. They get the cleaned files with `dvc pull`. Rules and
evidence: [data_contract.md](data_contract.md#real-site-lahore_home_01-test-data-only).

## 5. After rebuilding the dataset: version it

```bash
dvc repro validate                    # or the full `dvc repro`
git add dvc.lock reports/validation.json
git commit -m "data: rebuild processed dataset (<what changed>)"
dvc push
git tag data-v<N> && git push --tags
```

`dvc.lock` records the exact hash of every stage's inputs and outputs. Checking out a commit
and running `dvc pull` restores that exact data.

`metadata.json` records row counts, date range, the `pv_model` scale factor `k` and the NASA
cross-check. Mention big changes in the commit message.

## 6. How retraining is triggered

### What the drift check compares

- **Reference = training data, same season.** Rows up to `split.train_end` (2020–2022) whose
  day of year is within ±`current_window_days` (14) of the current dates, in every training
  year. Late November is compared with late November, not with the whole year.
- **Current = the latest 14 days** of `data/interim/recent/<site>.parquet` (Open-Meteo weather
  plus `pv_model` generation, `is_simulated=True`). Without a recent file it falls back to the
  end of the test split and says so (`current.input`). Hours after the run time are left out
  (the daily file also holds the rest of today from the forecast), and missing hours are
  counted (`current.hours_missing`).
- **Daylight only, on both sides** (GHI ≥ `night_ghi_threshold_wm2`). Night hours are all
  zero irradiance: they are never compared, so they cannot cause or hide drift. The summary
  counts how many were left out.
- **Per column:** Evidently's normed Wasserstein distance on each of the six weather inputs.
  The column has drifted when its score is at or above **its own threshold**.
- **Thresholds are calibrated from past years on every run.** The same score is computed for
  normal past windows: the same dates in 2020–2023, also shifted by ±7 and ±14 days, each
  compared with the same season in the *other* training years. A column's threshold is the
  95th percentile of those normal scores (`drift_threshold_quantile`), never below 0.1
  (`drift_threshold_floor`). So a column only counts as drifted when it differs more than
  ordinary year-to-year weather does. With a flat 0.1, a week of normal 2023 weather already
  counted as drift on every column.
- **Drift decision for the run:** the site has drifted when the share of drifted columns is
  above `drift_share_threshold` (0.5). This is a signal, not a retrain (see below).

### What it writes (`reports/monitoring/`, also uploaded to the bucket's `monitoring/`)

| File | Contents |
|---|---|
| `drift_<site>.html` / `.json` | Evidently's report and its raw result |
| `drift_<site>_summary.json` | `reference` (years, day-of-year range, from/to, rows, rows without nights, source), `current` (from/to, rows, missing and future hours, source, `is_simulated`, demo shift on/off), per-column `columns` (score, threshold, drifted), `calibration` (past windows used, each column's normal median/max and threshold), and `decision` (`drifted`, `drift_share`, `threshold`, `rule`) |
| `latest.json` | the same per site under `drift.sites`, plus `drift.drift_detected`, forecast errors, the retrain `decision` and `training.status` |
| `history.jsonl` | one `latest.json` record per run (the retrain rule reads it for streaks) |

A `--demo-drift` run is marked `simulated_drift: true` and writes `drift_<site>_demo.*`, so
it never counts towards a real streak.

### When retraining is triggered

`monitoring/errors.should_retrain` returns `{"retrain", "reasons", "notes"}`:

- **Data drift:** Evidently drift share > `drift_share_threshold` (0.5) on
  `drift_consecutive_runs` (3) **consecutive calendar days** (UTC), today included. One
  unusual week is not enough. A day without a run, or a calm day, restarts the count, and
  the latest run of a day decides for that day.
  The reference is the *same season* in 2020–2022, daylight hours only.
- **Forecast error:** daylight MAE > `mae_threshold_kwh`. This stays off until the first
  production model sets a baseline.
- **Cooldown:** no automatic retrain within `retrain_cooldown_days` (7) of the last one.
  `--force` overrides it.
- **The trigger only starts training.** Member 2's evaluation and the promotion gate decide
  whether the new model is deployed.

The flow logs `RETRAIN TRIGGERED: <reasons>` or `RETRAIN NOT TRIGGERED: <notes>` on every
run, and `training.status` in `latest.json` is one of `not_triggered`, `dry_run`, `trained`
or `pending_member2` (training could not run; the flow still completes).

### The promotion gate (`models/promote.py`)

Registry labels for `solarcast-tft`: `@staging` is every newly trained version (set by
`train_tft.py`), `@production` is the version the API loads (`MODEL_ALIAS=production`), and
`@previous` is the one it replaced (rollback = point `@production` back at it).

After a triggered retrain, the candidate becomes `@production` (stage Production) only if
its `test_daylight_mae_kwh` (logged by `evaluate.py`) is **no worse than production's**,
within `promotion.max_relative_degradation` (0.0: equal is allowed, worse is not). Otherwise
`@production` is left alone and the reason goes into `training.promotion`. If the gate itself
fails (registry down, metric missing), the error is recorded in `training.promotion.error`
and production stays unchanged; the run does not crash.

**The first `@production` is chosen by a person, not by the gate.** With no production model
the gate returns `first_promotion_needed: true` and promotes nothing.

```bash
python -m solarcast.models.promote --run-id <id>           # compare only, changes nothing
python -m solarcast.models.promote --run-id <id> --apply   # promote if the gate passes
python -m solarcast.models.promote --run-id <id> --first   # first @production (by hand)
python -m solarcast.flows.retraining_flow --demo-drift --dry-run
    # shows the trigger firing; never trains or touches the registry
```

## 7. Diagnosing a failed run

| Where it failed | What you see | Usual cause → fix |
|---|---|---|
| `ingest-*` task | `SourceError: <source>: HTTP 4xx/5xx …` | API down or bad parameters. Tasks retry twice; rerun later. PVGIS years must be 2005–2023 |
| `validate-and-build-processed` | `Pandera validation failed:` then one line per check, with row counts | Bad upstream values. Open the raw parquet for that source and check the named column |
| `ingest-daily-*` | `expected 24 next-day rows, got N` | Forecast API returned a short horizon; rerun |
| `ingest-daily-*` | `metadata.json missing` | Run the history build or `dvc pull` first |
| `ingest-daily-*` | `HistoryError: … missing N of 168 hours: <ranges>` | Open-Meteo returned a short past window, or the recent file has a gap. Rerun; if it persists, check `data/interim/raw_daily/` for those hours |
| `drift-report` | `hourly.parquet missing` | `dvc pull` |
| training subflow | `TrainingNotAvailable` | Expected until Member 2's code lands |

Prefect keeps every run's logs. With a Prefect server running, open the flow run in the UI.
Without one, the console output is the log.

## 8. DagsHub access (once per member)

1. **Repo owner (Member 1):** add the member on DagsHub: repo → **Settings → Collaborators**
   (write access, so they can `dvc push` and log MLflow runs).
2. **The member:** create a DagsHub account (sign in with GitHub), then go to
   **User settings → Tokens** and create a token.
3. In `.env`, set `DAGSHUB_USER` and `DAGSHUB_TOKEN` to **your own** values. Keep
   `DAGSHUB_REPO_OWNER=NayabShahbaz` and `DAGSHUB_REPO=solarcast`.
4. Run:
   ```bash
   python scripts/configure_dvc_remote.py   # writes your token to .dvc/config.local (git-ignored)
   dvc pull
   ```

The DVC remote uses DagsHub's S3-compatible endpoint (`s3://dvc` at
`https://dagshub.com/NayabShahbaz/solarcast.s3`). That's only the protocol: no AWS account is involved.

## 9. Troubleshooting

| Symptom | Fix |
|---|---|
| `pip install` runs for ages | Use `uv pip install` (step 1) |
| `dvc pull`/`push` → 403 / AccessDenied | Rerun `scripts/configure_dvc_remote.py`. If it persists, you're not a collaborator on the DagsHub repo yet |
| `storage not configured - kept … local only` | `.env` still has `<placeholders>` in the `DAGSHUB_*` lines |
| Token leaked or expired | Create a new token on DagsHub, update `DAGSHUB_TOKEN` in `.env`, rerun the configure script |
