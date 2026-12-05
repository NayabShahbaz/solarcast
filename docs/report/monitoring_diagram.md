# Monitoring and retraining: Member 1's part of the architecture diagram

For Member 3's full diagram. Rendered as `monitoring_diagram.png`. The boxes Member 1 owns are
the Prefect flows and the files they write; the API, the dashboard and the registry are shown
only where they connect.

```mermaid
flowchart TD
    OM["Open-Meteo<br/>recent weather"]
    DVC[("DagsHub DVC storage<br/>training data 2020–2023")]

    subgraph PIPE["Pipeline container (Prefect schedules)"]
        ING["Daily ingestion · 20:00 PKT<br/>checked 168 h history,<br/>simulated generation"]
        DRIFT["Drift check · 20:30 PKT<br/>Evidently, same season,<br/>daylight only, calibrated thresholds"]
        RULE{"Drifted 3 days in a row?<br/>(7-day cooldown)"}
        TRAIN["Retrain: dvc repro<br/>train_baseline, train_tft, evaluate"]
        GATE{"Promotion gate:<br/>test MAE no worse<br/>than @production?"}
    end

    REP[["reports/monitoring/ → DagsHub bucket<br/>latest.json · history.jsonl · drift reports<br/>(every decision is logged here)"]]
    REG[("MLflow registry<br/>@staging · @production · @previous")]
    API["API /predict"]
    DASH["Dashboard"]

    OM --> ING
    ING -- "168 h request" --> API
    ING -- "measured hours" --> DRIFT
    DVC -- "reference" --> DRIFT
    DRIFT --> REP
    REP --> DASH
    DRIFT --> RULE
    RULE -- "yes: RETRAIN TRIGGERED" --> TRAIN
    TRAIN -- "new version → @staging" --> REG
    TRAIN --> GATE
    GATE -- "yes: @production moves,<br/>old one → @previous" --> REG
    REG -- "serves @production" --> API
```
