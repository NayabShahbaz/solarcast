"""Promotion gate against a fake MLflow client (no network, no registry changes)."""

from types import SimpleNamespace

import pytest

from solarcast.models import promote

NAME = "solarcast-tft"
KEY = "test_daylight_mae_kwh"


class FakeClient:
    """Just enough of MlflowClient for promote.py: versions, run metrics, aliases, stages."""

    def __init__(self, metrics: dict[str, float | None], aliases: dict[str, str] | None = None):
        # one registered version per run, numbered in order: run "r1" -> version "1", ...
        self.versions = {str(i): SimpleNamespace(version=str(i), run_id=run_id)
                         for i, run_id in enumerate(metrics, start=1)}
        self.metrics = {r: ({} if m is None else {KEY: m}) for r, m in metrics.items()}
        self.aliases = dict(aliases or {})
        self.stages = {v: "Staging" for v in self.versions}

    def search_model_versions(self, filter_string):
        assert filter_string == f"name='{NAME}'"
        return list(self.versions.values())

    def get_registered_model(self, name):
        return SimpleNamespace(name=name, aliases=dict(self.aliases))

    def get_model_version(self, name, version):
        return self.versions[str(version)]

    def get_run(self, run_id):
        return SimpleNamespace(data=SimpleNamespace(metrics=self.metrics[run_id]))

    def transition_model_version_stage(self, name, version, stage, archive_existing_versions):
        if archive_existing_versions:
            for v, s in self.stages.items():
                if s == stage:
                    self.stages[v] = "Archived"
        self.stages[str(version)] = stage

    def set_registered_model_alias(self, name, alias, version):
        self.aliases[alias] = str(version)


@pytest.fixture(autouse=True)
def _settings(monkeypatch):
    monkeypatch.setenv("MLFLOW_MODEL_NAME", NAME)
    monkeypatch.setattr(promote, "params", lambda: {
        "promotion": {"metric": "mae_kwh", "max_relative_degradation": 0.0}})


def _with_production(candidate_mae):
    """r1 is @production (stage Production) with MAE 0.50; r2 is the candidate."""
    c = FakeClient({"r1": 0.50, "r2": candidate_mae}, aliases={"production": "1"})
    c.stages["1"] = "Production"
    return c


def test_better_candidate_passes():
    g = promote.gate("r2", _with_production(0.45))
    assert g["promote"] is True
    assert g["candidate"] == {"version": "2", "run_id": "r2", "value": 0.45}
    assert g["production"]["version"] == "1"
    assert g["metric"] == KEY


def test_worse_candidate_is_kept_out():
    g = promote.gate("r2", _with_production(0.55))
    assert g["promote"] is False
    assert ">" in g["reason"]


def test_equal_candidate_passes():
    # the limit is "no worse than production": equal MAE is allowed
    assert promote.gate("r2", _with_production(0.50))["promote"] is True


def test_tolerance_allows_small_degradation(monkeypatch):
    monkeypatch.setattr(promote, "params", lambda: {
        "promotion": {"metric": "mae_kwh", "max_relative_degradation": 0.05}})
    assert promote.gate("r2", _with_production(0.52))["promote"] is True   # limit 0.525
    assert promote.gate("r2", _with_production(0.53))["promote"] is False


def test_no_production_needs_a_first_choice_by_hand():
    c = FakeClient({"r1": 0.47, "r2": 0.46}, aliases={"staging": "2"})
    g = promote.gate("r2", c)
    assert g["promote"] is False
    assert g["first_promotion_needed"] is True
    assert g["production"] is None


def test_candidate_already_production():
    c = FakeClient({"r1": 0.50}, aliases={"production": "1"})
    g = promote.gate("r1", c)
    assert g["promote"] is False
    assert "already" in g["reason"]


def test_candidate_without_metric_is_not_promoted():
    g = promote.gate("r2", _with_production(None))
    assert g["promote"] is False
    assert "evaluate.py" in g["reason"]


def test_production_without_metric_is_compared_by_hand():
    c = FakeClient({"r1": None, "r2": 0.40}, aliases={"production": "1"})
    g = promote.gate("r2", c)
    assert g["promote"] is False
    assert "by hand" in g["reason"]


def test_unregistered_run_raises():
    with pytest.raises(LookupError):
        promote.gate("nope", _with_production(0.45))


def test_gate_changes_nothing():
    c = _with_production(0.40)
    before = (dict(c.aliases), dict(c.stages))
    promote.gate("r2", c)
    assert (c.aliases, c.stages) == before


def test_promote_moves_aliases_and_stage():
    c = _with_production(0.45)
    out = promote.promote("r2", c)
    assert out == {"production": "2", "previous": "1"}
    assert c.aliases["production"] == "2"
    assert c.aliases["previous"] == "1"
    assert c.stages == {"1": "Archived", "2": "Production"}


def test_first_promotion_sets_no_previous():
    c = FakeClient({"r1": 0.47})
    out = promote.promote("r1", c)
    assert out == {"production": "1", "previous": None}
    assert "previous" not in c.aliases


def test_gate_and_promote_only_promotes_when_gate_passes():
    good = _with_production(0.45)
    assert promote.gate_and_promote("r2", good)["promoted"] == {"production": "2",
                                                                "previous": "1"}
    bad = _with_production(0.55)
    r = promote.gate_and_promote("r2", bad)
    assert "promoted" not in r
    assert bad.aliases == {"production": "1"}
