"""retrain_and_gate with fake training and gate: never trains, never touches MLflow."""

import logging

import pytest

from solarcast.flows import retraining_flow as rf
from solarcast.flows import training_flow as tf

LOG = logging.getLogger("test-retrain")
TRIGGER = {"retrain": True, "reasons": ["site: drift share > 0.5 for 3 consecutive daily runs"],
           "notes": []}


@pytest.fixture
def no_training(monkeypatch):
    """Fail the test if training or the gate is reached."""
    def boom(*a, **k):
        raise AssertionError("must not train or gate here")
    monkeypatch.setattr(tf, "training_flow", boom)
    monkeypatch.setattr(rf, "promotion_gate", boom)


def test_not_triggered(no_training, caplog):
    caplog.set_level(logging.INFO)
    d = {"retrain": False, "reasons": [], "notes": ["site: drift share 0.6 > 0.5, streak 1/3"]}
    assert rf.retrain_and_gate(d, LOG) == {"status": "not_triggered"}
    assert "RETRAIN NOT TRIGGERED: site: drift share 0.6" in caplog.text


def test_dry_run_logs_trigger_but_skips_training(no_training, caplog):
    caplog.set_level(logging.INFO)
    out = rf.retrain_and_gate(TRIGGER, LOG, dry_run=True)
    assert out["status"] == "dry_run"
    assert "RETRAIN TRIGGERED: site: drift share > 0.5" in caplog.text


def test_training_not_available(monkeypatch):
    def unavailable(force):
        raise tf.TrainingNotAvailable("not implemented")
    monkeypatch.setattr(tf, "training_flow", unavailable)
    out = rf.retrain_and_gate(TRIGGER, LOG)
    assert out == {"status": "pending_member2", "detail": "not implemented"}


def _trained(monkeypatch, gate):
    calls = {}

    def fake_training(force):
        calls["force"] = force
        return {"run_id": "r9", "model": "tft"}
    monkeypatch.setattr(tf, "training_flow", fake_training)
    monkeypatch.setattr(rf, "promotion_gate", gate)
    return calls


def test_trained_and_promoted(monkeypatch):
    calls = _trained(monkeypatch, lambda run_id: {
        "promote": True, "reason": "ok", "promoted": {"production": "3", "previous": "2"}})
    out = rf.retrain_and_gate(TRIGGER, LOG)
    assert calls["force"] is True
    assert out["status"] == "trained"
    assert out["promoted"] is True
    assert out["run_id"] == "r9"


def test_trained_but_gate_keeps_production(monkeypatch):
    _trained(monkeypatch, lambda run_id: {"promote": False, "reason": "worse"})
    out = rf.retrain_and_gate(TRIGGER, LOG)
    assert out["status"] == "trained"
    assert out["promoted"] is False


def test_gate_error_is_recorded_not_raised(monkeypatch, caplog):
    def broken(run_id):
        raise ConnectionError("registry down")
    _trained(monkeypatch, broken)
    out = rf.retrain_and_gate(TRIGGER, LOG)
    assert out["promoted"] is False
    assert out["promotion"]["error"] == "ConnectionError: registry down"
    assert "@production unchanged" in caplog.text
