"""Deployment helpers (scripts/deploy_hf.py, scripts/smoke_test.py) without network access."""

import importlib.util
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"


def _load(name):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


deploy = _load("deploy_hf")


def test_space_url_follows_hugging_face_naming():
    assert deploy.space_url("izza14", "solarcast-api") == "https://izza14-solarcast-api.hf.space"
    assert deploy.space_url("Izza_F", "solarcast.web") == "https://izza-f-solarcast-web.hf.space"


def test_space_files_pin_the_published_image():
    api = deploy.space_files("api", "izza14", "ghcr.io/nayabshahbaz", "abc123")
    assert api["Dockerfile"] == "FROM ghcr.io/nayabshahbaz/solarcast-api:abc123\n"
    assert "sdk: docker" in api["README.md"] and "app_port: 8000" in api["README.md"]

    web = deploy.space_files("web", "izza14", "ghcr.io/nayabshahbaz", "abc123")
    assert web["Dockerfile"].splitlines() == [
        "FROM ghcr.io/nayabshahbaz/solarcast-dashboard:abc123",
        "ENV API_URL=https://izza14-solarcast-api.hf.space",
        "ENV STREAMLIT_SERVER_ENABLE_XSRF_PROTECTION=false",
    ]
    assert "app_port: 8501" in web["README.md"]


def test_space_files_contain_no_secrets():
    for kind in deploy.SPACES:
        text = "".join(deploy.space_files(kind, "o", "r", "t").values())
        assert "TOKEN" not in text and "PASSWORD" not in text


def test_deploy_refuses_to_run_without_a_token(monkeypatch):
    monkeypatch.delenv("HF_TOKEN", raising=False)
    assert deploy.main(["--owner", "o", "--tag", "t"]) == 2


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
