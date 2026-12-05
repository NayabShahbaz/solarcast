"""[Member 3] Deploy SolarCast to Render (free plan) through Render's REST API.

Two web services run the images that CI built and CD published to GitHub Container Registry:
  solarcast-api   FastAPI service      ghcr.io/<owner>/solarcast-api:<git sha>
  solarcast-web   Streamlit website    ghcr.io/<owner>/solarcast-dashboard:<git sha>

The images are public, so Render pulls them without registry credentials. Nothing is rebuilt: the
cloud runs exactly the tested image. Render sets PORT, which both images already listen on.
Rolling back = running this again with an older --tag.

Settings, including the DagsHub login (model download at start-up, and the website's data check),
are stored as Render environment variables; they are never printed or written to a file. Values
come from the environment (CD: GitHub secrets) or, when run by hand, from .env:
  RENDER_API_KEY, DAGSHUB_USER, DAGSHUB_TOKEN

    python scripts/deploy_render.py --tag <git sha> [--wait 1200]

Prints the two public URLs. Service logs: Render dashboard -> the service -> Logs.
Free plan: 512 MB, 0.1 CPU; a service sleeps after 15 minutes without visits and the next visit
wakes it (about a minute for the API, which downloads the model at start-up).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time

API = "https://api.render.com/v1"
DEFAULT_REGISTRY = "ghcr.io/nayabshahbaz"
DEFAULT_REGION = "singapore"  # closest Render region to Lahore
DEFAULT_TRACKING_URI = "https://dagshub.com/NayabShahbaz/solarcast.mlflow"
DAGSHUB_OWNER, DAGSHUB_REPO = "NayabShahbaz", "solarcast"
# kind -> (service name, image name, health check path)
SERVICES = {
    "api": ("solarcast-api", "solarcast-api", "/health"),
    "web": ("solarcast-web", "solarcast-dashboard", "/_stcore/health"),
}
FAILED = {"build_failed", "update_failed", "canceled", "deactivated", "pre_deploy_failed"}


def image_ref(registry: str, kind: str, tag: str) -> str:
    return f"{registry.rstrip('/')}/{SERVICES[kind][1]}:{tag}"


def env_vars(kind: str, login: dict[str, str], *, api_url: str = "",
             tracking_uri: str = DEFAULT_TRACKING_URI) -> list[dict[str, str]]:
    """Environment variables for one service (secret values included, never printed)."""
    if kind == "api":
        pairs = {"MLFLOW_TRACKING_URI": tracking_uri, "MODEL_ALIAS": "production",
                 "MLFLOW_TRACKING_USERNAME": login["user"],
                 "MLFLOW_TRACKING_PASSWORD": login["token"],
                 # fewer threads and malloc arenas keep CPU PyTorch inside 512 MB / 0.1 CPU
                 "OMP_NUM_THREADS": "1", "MKL_NUM_THREADS": "1", "MALLOC_ARENA_MAX": "2"}
    else:
        pairs = {"API_URL": api_url, "DAGSHUB_REPO_OWNER": DAGSHUB_OWNER,
                 "DAGSHUB_REPO": DAGSHUB_REPO, "DAGSHUB_TOKEN": login["token"]}
    return [{"key": k, "value": v} for k, v in pairs.items()]


def create_body(kind: str, *, owner_id: str, image: str, region: str,
                envs: list[dict[str, str]]) -> dict:
    name, _, health = SERVICES[kind]
    return {
        "type": "web_service", "name": name, "ownerId": owner_id, "autoDeploy": "no",
        "image": {"ownerId": owner_id, "imagePath": image},
        "envVars": envs,
        "serviceDetails": {"runtime": "image", "plan": "free", "region": region,
                           "healthCheckPath": health},
    }


def settings() -> dict[str, str]:
    try:
        from dotenv import dotenv_values
        local = dotenv_values(".env")
    except ImportError:
        local = {}

    def get(*names: str) -> str:
        for n in names:
            v = os.environ.get(n) or local.get(n)
            if v and "<" not in v:
                return v
        return ""

    return {"key": get("RENDER_API_KEY"),
            "user": get("MLFLOW_TRACKING_USERNAME", "DAGSHUB_USER"),
            "token": get("MLFLOW_TRACKING_PASSWORD", "DAGSHUB_TOKEN")}


class Render:
    def __init__(self, key: str) -> None:
        import requests

        self.s = requests.Session()
        self.s.headers.update({"Authorization": f"Bearer {key}", "Accept": "application/json"})

    def call(self, method: str, path: str, body=None):
        r = self.s.request(method, API + path, json=body, timeout=60)
        if r.status_code >= 400:
            raise SystemExit(f"Render API {method} {path}: {r.status_code} {r.text[:300]}")
        return r.json() if r.content else None

    def find_service(self, name: str) -> dict | None:
        for item in self.call("GET", f"/services?name={name}&limit=20") or []:
            svc = item.get("service", item)
            if svc.get("name") == name:
                return svc
        return None


def deploy_service(render: Render, kind: str, *, owner_id: str, image: str, region: str,
                   envs: list[dict[str, str]]) -> dict:
    name = SERVICES[kind][0]
    svc = render.find_service(name)
    if svc is None:
        print(f"creating {name} <- {image}", flush=True)
        created = render.call("POST", "/services", create_body(
            kind, owner_id=owner_id, image=image, region=region, envs=envs))
        return created.get("service", created)
    print(f"updating {name} <- {image}", flush=True)
    render.call("PUT", f"/services/{svc['id']}/env-vars", envs)
    render.call("POST", f"/services/{svc['id']}/deploys", {"imageUrl": image})
    return svc


def wait_live(render: Render, svc: dict, wait_s: float) -> bool:
    deadline = time.monotonic() + wait_s
    while True:
        deploys = render.call("GET", f"/services/{svc['id']}/deploys?limit=1") or []
        status = (deploys[0].get("deploy", deploys[0]) if deploys else {}).get("status", "?")
        if status == "live":
            print(f"{svc['name']}: live", flush=True)
            return True
        if status in FAILED:
            print(f"{svc['name']}: {status} - open the service's Logs on dashboard.render.com",
                  file=sys.stderr)
            return False
        if time.monotonic() > deadline:
            print(f"{svc['name']}: still {status} after {wait_s:.0f}s", file=sys.stderr)
            return False
        time.sleep(15)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--tag", required=True, help="image tag to deploy (the git commit SHA)")
    ap.add_argument("--registry", default=DEFAULT_REGISTRY)
    ap.add_argument("--region", default=DEFAULT_REGION)
    ap.add_argument("--wait", type=float, default=0, help="seconds to wait for both to be live")
    args = ap.parse_args(argv)

    cfg = settings()
    if not cfg["key"]:
        print("RENDER_API_KEY is not set (environment or .env)", file=sys.stderr)
        return 2
    if not (cfg["user"] and cfg["token"]):
        print("DagsHub user/token missing (DAGSHUB_USER / DAGSHUB_TOKEN)", file=sys.stderr)
        return 2

    render = Render(cfg["key"])
    owners = render.call("GET", "/owners?limit=1") or []
    owner_id = owners[0].get("owner", owners[0])["id"]

    api = deploy_service(render, "api", owner_id=owner_id, region=args.region,
                         image=image_ref(args.registry, "api", args.tag),
                         envs=env_vars("api", cfg))
    api_url = (api.get("serviceDetails") or {}).get("url", "")
    web = deploy_service(render, "web", owner_id=owner_id, region=args.region,
                         image=image_ref(args.registry, "web", args.tag),
                         envs=env_vars("web", cfg, api_url=api_url))
    web_url = (web.get("serviceDetails") or {}).get("url", "")
    print(json.dumps({"api": api_url, "web": web_url, "tag": args.tag}), flush=True)
    if args.wait:
        for svc in (api, web):
            if not wait_live(render, svc, args.wait):
                return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
