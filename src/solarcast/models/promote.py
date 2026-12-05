"""[Member 2 + 3, gate written by Member 1] Promotion gate for `solarcast-tft` (DagsHub MLflow).

Labels in the registry:
  @staging     every newly trained version (set by train_tft.py, stage "Staging")
  @production  the version the API serves (MODEL_ALIAS=production)
  @previous    the version that was @production before the last promotion (rollback target)

Gate: a candidate replaces @production only if its test daylight MAE (logged to its MLflow run
by evaluate.py as `test_daylight_<promotion.metric>`) is no worse than production's, within
`promotion.max_relative_degradation`. Both are measured on the same test hours.
If there is no @production version yet, nothing is promoted automatically: the first
production model is chosen by a person, with this module's CLI.

  python -m solarcast.models.promote --run-id <id>           # show the comparison only
  python -m solarcast.models.promote --run-id <id> --apply   # promote if the gate passes
  python -m solarcast.models.promote --run-id <id> --first   # first @production, no comparison
"""

from __future__ import annotations

import logging

from solarcast.config import env, params

log = logging.getLogger(__name__)

PRODUCTION, PREVIOUS = "production", "previous"


def _client(client=None):
    if client is not None:
        return client
    from mlflow.tracking import MlflowClient

    return MlflowClient()


def model_name() -> str:
    return env("MLFLOW_MODEL_NAME", "solarcast-tft")


def metric_key() -> str:
    return f"test_daylight_{params()['promotion']['metric']}"


def _version_of_run(client, run_id: str):
    matches = [v for v in client.search_model_versions(f"name='{model_name()}'")
               if v.run_id == run_id]
    if not matches:
        raise LookupError(f"no registered {model_name()} version for run {run_id}")
    return max(matches, key=lambda v: int(v.version))


def _production(client):
    """The @production version, or None. Reads the alias list: DagsHub answers a lookup of a
    missing alias with a bare INVALID_PARAMETER_VALUE, which can't be told apart from a real
    error."""
    version = client.get_registered_model(model_name()).aliases.get(PRODUCTION)
    return None if version is None else client.get_model_version(model_name(), str(version))


def _metric(client, run_id: str) -> float | None:
    return client.get_run(run_id).data.metrics.get(metric_key())


def gate(candidate_run_id: str, client=None) -> dict:
    """Compare a candidate with @production. Reads the registry only; changes nothing."""
    client = _client(client)
    cand = _version_of_run(client, candidate_run_id)
    cand_metric = _metric(client, candidate_run_id)
    out = {"metric": metric_key(), "lower_is_better": True,
           "candidate": {"version": str(cand.version), "run_id": candidate_run_id,
                         "value": cand_metric}}
    prod = _production(client)
    if cand_metric is None:
        return out | {"promote": False, "production": None,
                      "reason": f"candidate has no {metric_key()} (evaluate.py didn't log it)"}
    if prod is None:
        return out | {"promote": False, "production": None, "first_promotion_needed": True,
                      "reason": "no @production version yet: choose the first one by hand"}
    prod_metric = _metric(client, prod.run_id)
    out["production"] = {"version": str(prod.version), "run_id": prod.run_id,
                         "value": prod_metric}
    if str(prod.version) == str(cand.version):
        return out | {"promote": False, "reason": "candidate is already @production"}
    if prod_metric is None:
        return out | {"promote": False,
                      "reason": f"production has no {metric_key()}: compare by hand"}
    limit = prod_metric * (1 + params()["promotion"]["max_relative_degradation"])
    ok = cand_metric <= limit
    verdict = "<=" if ok else ">"
    return out | {"promote": ok, "limit": limit,
                  "reason": f"candidate {cand_metric:.4f} {verdict} limit {limit:.4f} "
                            f"(production {prod_metric:.4f})"}


def compare_with_production(candidate_run_id: str, client=None) -> bool:
    return gate(candidate_run_id, client)["promote"]


def promote(candidate_run_id: str, client=None) -> dict:
    """Make the candidate @production (stage Production); the old one becomes @previous."""
    client = _client(client)
    name = model_name()
    cand = _version_of_run(client, candidate_run_id)
    old = _production(client)
    client.transition_model_version_stage(name=name, version=cand.version, stage="Production",
                                          archive_existing_versions=True)
    client.set_registered_model_alias(name, PRODUCTION, cand.version)
    if old is not None and str(old.version) != str(cand.version):
        client.set_registered_model_alias(name, PREVIOUS, old.version)
    log.info("%s v%s is now @production (previous: %s)", name, cand.version,
             old.version if old is not None else None)
    return {"production": str(cand.version),
            "previous": str(old.version) if old is not None else None}


def gate_and_promote(candidate_run_id: str, client=None) -> dict:
    """What the retraining flow calls: compare, then promote only if the gate passes."""
    client = _client(client)
    result = gate(candidate_run_id, client)
    if result["promote"]:
        result["promoted"] = promote(candidate_run_id, client)
    return result


if __name__ == "__main__":
    import argparse
    import json

    import solarcast.config  # noqa: F401  (loads .env for MLflow)

    logging.basicConfig(level=logging.INFO)
    ap = argparse.ArgumentParser(description="Promotion gate for solarcast-tft")
    ap.add_argument("--run-id", required=True)
    ap.add_argument("--apply", action="store_true", help="promote if the gate passes")
    ap.add_argument("--first", action="store_true",
                    help="no @production yet: make this run the first one (a person's choice)")
    a = ap.parse_args()
    result = gate(a.run_id)
    if a.first and result.get("first_promotion_needed"):
        result["promoted"] = promote(a.run_id)
    elif a.first:
        raise SystemExit("--first is only for when no @production version exists")
    elif a.apply and result["promote"]:
        result["promoted"] = promote(a.run_id)
    print(json.dumps(result, indent=2))
