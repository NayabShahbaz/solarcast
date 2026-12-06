"""[Member 3] Store the latest Lahore week for the website (run hourly by GitHub Actions).

Fetches the last 7 days of real weather from Open-Meteo, estimates panel output for a 1 kW system
with Member 1's PV model (same steps as the daily pipeline) and writes it to the team's DagsHub
bucket as live/<site>_week.json. The website reads that file and scales it to the visitor's
system size. Why not let the website call Open-Meteo itself? Free cloud hosts share outgoing
addresses, and Open-Meteo answers those with HTTP 429 (too many requests).

    python scripts/publish_live_weather.py      # needs DAGSHUB_REPO_OWNER, DAGSHUB_REPO, DAGSHUB_TOKEN
"""

from __future__ import annotations

import sys
import time

from solarcast.config import sites
from solarcast.dashboard import client

SITE_ID = "lahore_pvgis_01"  # the site the served model was trained for
ATTEMPTS = 3


def main() -> int:
    site = next(s for s in sites() if s["site_id"] == SITE_ID)
    for attempt in range(1, ATTEMPTS + 1):  # nobody is waiting, so be patient with Open-Meteo
        try:
            print(f"wrote {client.publish_live_snapshot(site)}")
            return 0
        except ValueError as e:  # weather service busy (429/503) or a gap in the data
            print(f"attempt {attempt}: {e}", file=sys.stderr)
            if attempt < ATTEMPTS:
                time.sleep(20)
        except RuntimeError as e:  # storage settings missing
            print(f"live weather not updated: {e}", file=sys.stderr)
            return 2
    return 1


if __name__ == "__main__":
    sys.exit(main())
