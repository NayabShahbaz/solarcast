"""Deployment helpers (deploy_render.py, smoke_test.py, make_submission_zip.py), no network."""

import importlib.util
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"


def _load(name):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_smoke_test_sample_request_exists():
    pytest.importorskip("requests")
    smoke = _load("smoke_test")
    assert smoke.SAMPLE.is_file()


def test_submission_zip_leaves_out_secrets_data_and_weights():
    zipper = _load("make_submission_zip")
    kept, dropped = zipper.select([
        "README.md", ".env.example", "src/solarcast/api/main.py", "data/interim/.gitkeep",
        ".env", "src/.env", ".dvc/config.local", "data/raw/weather.parquet",
        "models/serving/2/model.ckpt", "src/solarcast/__pycache__/x.pyc", ".venv/lib/a.py",
    ])
    assert kept == ["README.md", ".env.example", "src/solarcast/api/main.py",
                    "data/interim/.gitkeep"]
    assert len(dropped) == 7
    assert zipper.NAME == "23L-3008_23L-1018_23L-0565_Phase2"




render = _load("deploy_render")
LOGIN = {"key": "k", "user": "u", "token": "s3cr3t"}


def test_render_runs_the_published_image():
    assert render.image_ref("ghcr.io/nayabshahbaz", "api", "abc") ==         "ghcr.io/nayabshahbaz/solarcast-api:abc"
    assert render.image_ref("ghcr.io/nayabshahbaz/", "web", "abc") ==         "ghcr.io/nayabshahbaz/solarcast-dashboard:abc"


def test_render_service_settings():
    api = {e["key"]: e["value"] for e in render.env_vars("api", LOGIN)}
    assert api["MODEL_ALIAS"] == "production" and api["MLFLOW_TRACKING_PASSWORD"] == "s3cr3t"
    assert api["OMP_NUM_THREADS"] == "1"
    web = {e["key"]: e["value"] for e in render.env_vars("web", LOGIN, api_url="https://a")}
    assert web["API_URL"] == "https://a" and web["DAGSHUB_TOKEN"] == "s3cr3t"


def test_render_create_body_uses_the_free_plan_and_health_check():
    body = render.create_body("api", owner_id="o", image="img:1", region="singapore",
                              envs=[])
    assert body["type"] == "web_service" and body["image"]["imagePath"] == "img:1"
    assert body["serviceDetails"]["plan"] == "free"
    assert body["serviceDetails"]["healthCheckPath"] == "/health"
    web = render.create_body("web", owner_id="o", image="img:2", region="singapore", envs=[])
    assert web["serviceDetails"]["healthCheckPath"] == "/_stcore/health"


def test_render_deploy_refuses_without_an_api_key(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)  # no .env here
    monkeypatch.delenv("RENDER_API_KEY", raising=False)
    assert render.main(["--tag", "t"]) == 2
