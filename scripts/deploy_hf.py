"""[Member 3] Deploy SolarCast to Hugging Face Spaces (run by .github/workflows/cd.yml).

Two Docker Spaces are created or updated under one Hugging Face account:
  <owner>/solarcast-api   the FastAPI service (port 8000)
  <owner>/solarcast-web   the Streamlit website (port 8501), which calls the API Space

Each Space holds only a README (Space settings) and a one-line Dockerfile:
    FROM ghcr.io/<github-owner>/solarcast-<api|dashboard>:<git sha>
so the Space runs exactly the image that CI built and CD published. Rolling back = running this
again with an older --tag.

The API Space also receives the DagsHub MLflow login as Space secrets (from the environment), so
it can download the registered model at startup. Nothing secret is written into the Space files.

    HF_TOKEN=... python scripts/deploy_hf.py --owner <hf-user> --tag <git-sha>
"""

from __future__ import annotations

import argparse
import os
import re
import sys

DEFAULT_REGISTRY = "ghcr.io/nayabshahbaz"
DEFAULT_TRACKING_URI = "https://dagshub.com/NayabShahbaz/solarcast.mlflow"
DEFAULT_DAGSHUB_OWNER = "NayabShahbaz"
DEFAULT_DAGSHUB_REPO = "solarcast"
# kind -> (Space name, image name, port, title)
SPACES = {
    "api": ("solarcast-api", "solarcast-api", 8000, "SolarCast API"),
    "web": ("solarcast-web", "solarcast-dashboard", 8501, "SolarCast"),
}


def space_url(owner: str, space: str) -> str:
    """Public URL of a Space: https://<owner>-<space>.hf.space (lower case, '-' separated)."""
    sub = re.sub(r"[^a-z0-9]+", "-", f"{owner}-{space}".lower()).strip("-")
    return f"https://{sub}.hf.space"


def space_files(kind: str, owner: str, registry: str, tag: str) -> dict[str, str]:
    """README.md (Space settings) and Dockerfile for one Space."""
    _, image, port, title = SPACES[kind]
    readme = (
        "---\n"
        f"title: {title}\n"
        "emoji: ☀️\n"
        "colorFrom: yellow\n"
        "colorTo: red\n"
        "sdk: docker\n"
        f"app_port: {port}\n"
        "pinned: false\n"
        "---\n\n"
        f"# {title}\n\n"
        "Next-day hourly rooftop solar forecast for Lahore. Deployed automatically from "
        "[NayabShahbaz/solarcast](https://github.com/NayabShahbaz/solarcast) by GitHub Actions; "
        f"this Space runs the image `{registry}/{image}:{tag}`.\n"
    )
    dockerfile = f"FROM {registry}/{image}:{tag}\n"
    if kind == "web":
        dockerfile += f"ENV API_URL={space_url(owner, SPACES['api'][0])}\n"
        # Spaces show the app inside an iframe on huggingface.co, where Streamlit's XSRF check
        # blocks file uploads; the website keeps no user accounts or data, so it is switched off
        # here (only in the Space, not in the local image).
        dockerfile += "ENV STREAMLIT_SERVER_ENABLE_XSRF_PROTECTION=false\n"
    return {"README.md": readme, "Dockerfile": dockerfile}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--owner", required=True, help="Hugging Face user or organisation")
    parser.add_argument("--tag", required=True, help="image tag to deploy (the git commit SHA)")
    parser.add_argument("--registry", default=DEFAULT_REGISTRY)
    parser.add_argument("--wait", type=float, default=0,
                        help="seconds to wait for both Spaces to finish rebuilding (0 = don't)")
    args = parser.parse_args(argv)

    token = os.environ.get("HF_TOKEN")
    if not token:
        print("HF_TOKEN is not set", file=sys.stderr)
        return 2

    from huggingface_hub import CommitOperationAdd, HfApi

    api = HfApi(token=token)
    for kind, (space, _, _, _) in SPACES.items():
        repo_id = f"{args.owner}/{space}"
        api.create_repo(repo_id, repo_type="space", space_sdk="docker", exist_ok=True)
        if kind == "api":
            api.add_space_variable(repo_id, "MODEL_ALIAS", os.environ.get("MODEL_ALIAS", "production"))
            api.add_space_variable(repo_id, "MLFLOW_TRACKING_URI",
                                   os.environ.get("MLFLOW_TRACKING_URI") or DEFAULT_TRACKING_URI)
            for key in ("MLFLOW_TRACKING_USERNAME", "MLFLOW_TRACKING_PASSWORD"):
                if os.environ.get(key):
                    api.add_space_secret(repo_id, key, os.environ[key])
        if kind == "web":
            # The website reads Member 1's latest data check from the team's DagsHub bucket.
            api.add_space_variable(repo_id, "DAGSHUB_REPO_OWNER",
                                   os.environ.get("DAGSHUB_REPO_OWNER", DEFAULT_DAGSHUB_OWNER))
            api.add_space_variable(repo_id, "DAGSHUB_REPO",
                                   os.environ.get("DAGSHUB_REPO", DEFAULT_DAGSHUB_REPO))
            if os.environ.get("MLFLOW_TRACKING_PASSWORD"):  # the DagsHub token (CD secret)
                api.add_space_secret(repo_id, "DAGSHUB_TOKEN", os.environ["MLFLOW_TRACKING_PASSWORD"])
        files = space_files(kind, args.owner, args.registry, args.tag)
        api.create_commit(
            repo_id, repo_type="space", commit_message=f"Deploy {args.tag}",
            operations=[CommitOperationAdd(path, content.encode()) for path, content in files.items()],
        )
        print(f"{kind}: {space_url(args.owner, space)}  ({repo_id} -> {args.tag})")
    if args.wait:
        for space, _, _, _ in SPACES.values():
            if not wait_running(api, f"{args.owner}/{space}", args.wait):
                return 1
    return 0


def wait_running(api, repo_id: str, wait_s: float) -> bool:
    """Wait for a Space to rebuild after the deploy commit and report RUNNING."""
    import time

    deadline = time.monotonic() + wait_s
    time.sleep(30)  # give Hugging Face time to notice the commit and start the rebuild
    while True:
        stage = api.get_space_runtime(repo_id).stage
        if stage == "RUNNING":
            print(f"{repo_id}: running")
            return True
        if stage in {"BUILD_ERROR", "RUNTIME_ERROR", "CONFIG_ERROR", "NO_APP_FILE"}:
            print(f"{repo_id}: {stage} - open the Space's Logs tab on huggingface.co",
                  file=sys.stderr)
            return False
        if time.monotonic() > deadline:
            print(f"{repo_id}: still {stage} after {wait_s:.0f}s", file=sys.stderr)
            return False
        time.sleep(20)


if __name__ == "__main__":
    sys.exit(main())
