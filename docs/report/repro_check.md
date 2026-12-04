# Fresh-environment pipeline check (D2 task 1, closes the D1 full-pipeline check)

Run on **2026-12-04** by Member 1, on Windows 11 with Python 3.11, from commit `b33e382`
(`nayab-space`). The repo was cloned into a new folder with a new virtual environment.

## Commands

```powershell
git clone --branch nayab-space <repo> sc2; cd sc2
py -3.11 -m venv .venv; .venv\Scripts\activate
pip install uv
uv pip install -e ".[data,api,dev,train]" "torch==2.5.1+cpu" "lightning==2.5.0" "pytorch-forecasting==1.3.0" "mlflow==2.22.5" "scikit-learn==1.7.2" --extra-index-url https://download.pytorch.org/whl/cpu --index-strategy unsafe-best-match
copy <own .env> .env
python scripts/configure_dvc_remote.py      # OK - bucket reachable
dvc pull                                     # data, models, evaluation outputs
dvc status
pytest -q                                    # 51 passed
dvc repro validate                           # after deleting data/raw and data/processed
```

## Results

| Step | Result |
|---|---|
| Install (new venv) | OK, ~10 min including torch (CPU) |
| `dvc pull` | All outputs downloaded from DagsHub: dataset, both models, evaluation files (24 files fetched) |
| `dvc status` after pull | Training and evaluate stages **up to date** (after the `dvc.lock` line-ending fix, `97bc9b5`) |
| `pytest -q` | **51 passed** |
| Data stages from scratch (`ingest → preprocess → validate`) | **203 s**: PVGIS, Open-Meteo and NASA POWER downloaded again, 35,064 rows, 13 columns, 0 nulls, 0 imputed, validation passed, pv_model k = 0.9225, NASA cross-check r = 0.946 |
| Rebuilt dataset vs `data-v1` | **Identical content**: every value, dtype and row order; `metadata.json` byte-identical |

## Training stages

Not re-run on purpose. Retraining registers a new `solarcast-tft` version and moves the
`staging` alias in the shared DagsHub registry, which would change the model Member 2 is
serving. Instead: the trained models are retrieved with `dvc pull`, their hashes match
`dvc.lock`, and `dvc status` reports the training and evaluate stages up to date.

## Problems found and fixed

1. **Line endings in `dvc.lock`** (`97bc9b5`): the training stages had been locked from
   Windows (CRLF) copies of the code, so every checkout saw them as changed and would retrain.
2. **Python caches counted as code** (`.dvcignore`): DVC hashed the `__pycache__/*.pyc` files
   inside `src/` folders, so the same code gave different hashes on different machines. Now
   ignored.
3. **`pipeline.py` changed without updating the data stages' lock** (`b33e382`, daily code
   only): re-recorded after the rebuild above proved the dataset is unchanged.
4. **Parquet bytes depend on the pyarrow version.** The file stores the writer's version
   (`data-v1`: pyarrow 26.0.1; the team environment: 19.0.1, because `mlflow==2.22.5` requires
   pyarrow < 20). The data is identical, but the file hash differs, so a from-scratch rebuild
   on a different pyarrow version looks like new data to DVC. *Decision pending: see below.*

## Open decision

Pin pyarrow so every machine writes the same bytes (and re-record `data/processed` once), or
accept that byte-level hashes depend on the pyarrow version and compare datasets by content.
