"""[Member 3] Check a running SolarCast API end to end (local Docker or the live Space).

1. waits until GET /health says "ready" (the model has loaded),
2. sends one real forecast request (the agreed sample history) and checks the answer,
3. sends one invalid request and checks it is rejected with 422 (so the logs show both).

    python scripts/smoke_test.py http://localhost:8000
    python scripts/smoke_test.py https://<owner>-solarcast-api.hf.space --wait 900

Exits non-zero if any check fails, so CD can use it as a deployment gate.
"""

from __future__ import annotations

import argparse
import copy
import json
import sys
import time
from pathlib import Path

import requests

SAMPLE = Path(__file__).resolve().parents[1] / "tests/fixtures/history_request_lahore_pvgis_01.json"


def wait_ready(base: str, wait_s: float) -> dict:
    deadline = time.monotonic() + wait_s
    last = "no answer yet"
    while True:
        try:
            r = requests.get(f"{base}/health", timeout=10)
            last = f"{r.status_code} {r.text[:200]}"
            if r.ok and r.json().get("status") == "ready":
                return r.json()
        except requests.RequestException as e:
            last = str(e)
        if time.monotonic() > deadline:
            raise SystemExit(f"FAIL /health never became ready: {last}")
        time.sleep(15)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="SolarCast API smoke test")
    parser.add_argument("base_url")
    parser.add_argument("--wait", type=float, default=120, help="seconds to wait for readiness")
    args = parser.parse_args(argv)
    base = args.base_url.rstrip("/")

    health = wait_ready(base, args.wait)
    print(f"ok   /health ready, model version {health.get('model_version')}")

    body = json.loads(SAMPLE.read_text(encoding="utf-8"))
    started = time.monotonic()
    r = requests.post(f"{base}/predict", json=body, timeout=120)
    took = time.monotonic() - started
    if r.status_code != 200:
        print(f"FAIL /predict returned {r.status_code}: {r.text[:300]}")
        return 1
    forecasts = r.json()["forecasts"]
    ordered = all(f["p10_kwh"] <= f["p50_kwh"] <= f["p90_kwh"] for f in forecasts)
    if len(forecasts) != 24 or not ordered:
        print(f"FAIL /predict gave {len(forecasts)} hours, quantiles ordered: {ordered}")
        return 1
    total = sum(f["p50_kwh"] for f in forecasts)
    print(f"ok   /predict 24 hours in {took:.1f}s, expected total {total:.1f} kWh, "
          f"model version {r.json()['model_version']}")

    bad = copy.deepcopy(body)
    bad["history"] = bad["history"][:-1]  # one hour missing
    r = requests.post(f"{base}/predict", json=bad, timeout=60)
    if r.status_code != 422:
        print(f"FAIL invalid request returned {r.status_code}, expected 422")
        return 1
    print("ok   invalid request (167 hours) rejected with 422")
    return 0


if __name__ == "__main__":
    sys.exit(main())
