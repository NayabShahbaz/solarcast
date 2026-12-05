"""[Member 3] Build the D2 submission ZIP from the committed repository.

    python scripts/make_submission_zip.py            # -> dist/23L-3008_23L-1018_23L-0565_Phase2.zip

Takes every file committed at HEAD (so nothing untracked or ignored can slip in) and, as a second
safety net, drops anything that must never be submitted: data, model weights, caches, virtual
environments, `.env` and `.dvc/config.local`. It fails if a required file (README, requirements.txt,
Dockerfiles, compose, workflows, DVC config, diagram, PDF, ...) is missing. Model weights are not
included: docs/serving_workflow.md explains how the API downloads them from the MLflow registry and
`dvc pull` fetches the data.
"""

from __future__ import annotations

import argparse
import fnmatch
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NAME = "23L-3008_23L-1018_23L-0565_Phase2"
MAX_BYTES = 5 * 1024 * 1024  # anything bigger is data or a checkpoint, not source

REQUIRED = [
    "README.md",
    "requirements.txt",
    "pyproject.toml",
    ".env.example",
    "docker-compose.yml",
    "docker/api.Dockerfile",
    "docker/dashboard.Dockerfile",
    ".dockerignore",
    ".github/workflows/ci.yml",
    ".github/workflows/cd.yml",
    "dvc.yaml",
    "dvc.lock",
    ".dvc/config",
    "params.yaml",
    "docs/serving_workflow.md",
    "docs/report/architecture.png",
    "docs/report/D2_report.pdf",
    "infra/huggingface/README.md",
]

# Never submitted, even if someone commits them by mistake.
EXCLUDE = [
    ".env", "*/.env", ".dvc/config.local", ".dvc/cache/*", ".dvc/tmp/*",
    ".venv/*", "venv/*", "*/__pycache__/*", "*.pyc", ".pytest_cache/*", ".ruff_cache/*",
    "data/raw/*", "data/processed/*", "data/real/*", "data/interim/*/*",
    "models/*.ckpt", "models/*/*", "mlruns/*", "mlartifacts/*", "lightning_logs/*",
    "*.ckpt", "*.pt", "*.pth", "*.parquet", "*.pkl", "*.joblib", ".claude/*",
]


def committed_files(ref: str = "HEAD") -> list[str]:
    out = subprocess.run(["git", "ls-tree", "-r", "--name-only", ref], cwd=ROOT,
                         capture_output=True, text=True, check=True).stdout
    return [line for line in out.splitlines() if line]


def excluded(path: str) -> bool:
    return any(fnmatch.fnmatch(path, pattern) for pattern in EXCLUDE)


def select(paths: list[str]) -> tuple[list[str], list[str]]:
    """Split paths into (kept, dropped)."""
    kept, dropped = [], []
    for p in paths:
        too_big = (ROOT / p).is_file() and (ROOT / p).stat().st_size > MAX_BYTES
        (dropped if excluded(p) or too_big else kept).append(p)
    return kept, dropped


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", type=Path, default=ROOT / "dist" / f"{NAME}.zip")
    args = ap.parse_args(argv)

    dirty = subprocess.run(["git", "status", "--porcelain", "--untracked-files=no"], cwd=ROOT,
                           capture_output=True, text=True, check=True).stdout.strip()
    if dirty:
        print("note: uncommitted changes are NOT in the ZIP (it uses HEAD):\n" + dirty)

    kept, dropped = select(committed_files())
    missing = [r for r in REQUIRED if r not in kept]
    if missing:
        print("missing required files:", ", ".join(missing), file=sys.stderr)
        return 1

    args.out.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(args.out, "w", zipfile.ZIP_DEFLATED) as zf:
        for p in kept:
            # committed content, not the working copy
            data = subprocess.run(["git", "show", f"HEAD:{p}"], cwd=ROOT, capture_output=True,
                                  check=True).stdout
            zf.writestr(f"{NAME}/{p}", data)

    size_mb = args.out.stat().st_size / 1e6
    print(f"wrote {args.out} ({len(kept)} files, {size_mb:.1f} MB)")
    for p in dropped:
        print("  left out:", p)
    return 0


if __name__ == "__main__":
    sys.exit(main())
