"""[Member 1] Monitoring -> retraining.

1. Drift report: recent inputs vs the same season in the training data (Evidently).
2. Forecast errors, if forecasts and actuals exist for the same hours.
3. should_retrain() decides. If yes: training_flow -> promotion gate (models/promote.py).
   Evaluation, not drift, decides whether the new model is deployed: the candidate becomes
   @production only if its test MAE is no worse than production's. A gate error is recorded,
   not raised, so the monitoring summary is always written.

Run locally:
  python -m solarcast.flows.retraining_flow              # normal check
  python -m solarcast.flows.retraining_flow --demo-drift # controlled drift demo (smog-like shift)
  python -m solarcast.flows.retraining_flow --force      # retrain regardless
  python -m solarcast.flows.retraining_flow --demo-drift --dry-run
      # shows the trigger firing, but never trains or touches MLflow (evidence / testing)
"""

from __future__ import annotations

import argparse

from prefect import flow, get_run_logger, task

from solarcast.monitoring import drift, errors


@task(task_run_name="drift-report")
def run_drift(demo_drift: bool) -> dict:
    return drift.run_for_all_sites(simulate_drift=demo_drift)


@task(task_run_name="forecast-errors")
def run_errors() -> dict | None:
    return errors.run_for_all_sites()


@task(task_run_name="promotion-gate")
def promotion_gate(run_id: str) -> dict:
    from solarcast.models import promote
    return promote.gate_and_promote(run_id)


def retrain_and_gate(decision: dict, logger, dry_run: bool = False) -> dict:
    """Act on a retrain decision. Returns the `training` record for the monitoring summary."""
    if not decision["retrain"]:
        logger.info("RETRAIN NOT TRIGGERED: %s", "; ".join(decision["notes"]) or "no drift")
        return {"status": "not_triggered"}
    logger.warning("RETRAIN TRIGGERED: %s", "; ".join(decision["reasons"]))
    if dry_run:
        logger.warning("dry run: training and the promotion gate are skipped")
        return {"status": "dry_run", "detail": "retrain triggered; --dry-run skipped training"}

    from solarcast.flows.training_flow import TrainingNotAvailable, training_flow
    try:
        trained = training_flow(force=True)  # retrain even if the data is unchanged
    except TrainingNotAvailable as e:
        logger.warning("retrain triggered but training is not available: %s", e)
        return {"status": "pending_member2", "detail": str(e)}
    try:
        promotion = promotion_gate(trained["run_id"])
    except Exception as e:  # noqa: BLE001 - registry down, missing metric: keep old model, log why
        promotion = {"promote": False, "error": f"{type(e).__name__}: {e}"}
        logger.error("promotion gate failed, @production unchanged: %s", promotion["error"])
    logger.info("candidate %s: promote=%s (%s)", trained["run_id"], promotion["promote"],
                promotion.get("reason") or promotion.get("error"))
    return {"status": "trained", "promoted": "promoted" in promotion,
            "promotion": promotion, **trained}


@flow(name="solarcast-monitor-and-retrain", log_prints=True)
def monitor_and_retrain_flow(force: bool = False, demo_drift: bool = False,
                             dry_run: bool = False) -> dict:
    logger = get_run_logger()
    drift_summary = run_drift(demo_drift)
    for sid, s in drift_summary["sites"].items():
        logger.info("drift %s: share %.2f (threshold %s), drifted columns %s -> drifted=%s",
                    sid, s["drift_share"], s["decision"]["threshold"], s["drifted_columns"],
                    s["decision"]["drifted"])
    error_summary = run_errors()
    decision = errors.should_retrain(
        drift_summary, error_summary, force=force, history=errors.load_history()
    )
    logger.info("retrain decision: %s", decision)
    training = retrain_and_gate(decision, logger, dry_run)
    errors.write_monitoring_summary(drift_summary, error_summary, decision, training)
    return {"drift": drift_summary, "errors": error_summary, "decision": decision,
            "training": training}


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--demo-drift", action="store_true")
    ap.add_argument("--dry-run", action="store_true",
                    help="decide and log, but never train or touch the model registry")
    a = ap.parse_args()
    monitor_and_retrain_flow(force=a.force, demo_drift=a.demo_drift, dry_run=a.dry_run)
