"""Tests for core.budget_guard caps + status."""
import pytest

from core import budget_guard
from config import settings


@pytest.fixture(autouse=True)
def _isolate(monkeypatch, tmp_path):
    monkeypatch.setattr(budget_guard, "LOG_PATH", tmp_path / "bg.yaml")
    yield


def test_disabled_allows_everything(monkeypatch):
    monkeypatch.setattr(settings, "BUDGET_GUARD_ENABLED", False)
    assert budget_guard.is_allowed() is True
    budget_guard.check_or_raise()  # must not raise


def test_under_cap_allowed(monkeypatch):
    monkeypatch.setattr(settings, "BUDGET_GUARD_ENABLED", True)
    monkeypatch.setattr(settings, "BUDGET_DAILY_USD", 100.0)
    monkeypatch.setattr(settings, "BUDGET_MONTHLY_USD", 1000.0)
    monkeypatch.setattr(budget_guard, "_current_spend", lambda: (10.0, 50.0))
    assert budget_guard.is_allowed() is True


def test_hard_cap_blocks(monkeypatch):
    monkeypatch.setattr(settings, "BUDGET_GUARD_ENABLED", True)
    monkeypatch.setattr(settings, "BUDGET_DAILY_USD", 5.0)
    monkeypatch.setattr(settings, "BUDGET_MONTHLY_USD", 1000.0)
    monkeypatch.setattr(budget_guard, "_current_spend", lambda: (10.0, 10.0))
    assert budget_guard.is_allowed() is False
    with pytest.raises(budget_guard.BudgetExceeded):
        budget_guard.check_or_raise()


def test_monthly_cap_blocks(monkeypatch):
    monkeypatch.setattr(settings, "BUDGET_GUARD_ENABLED", True)
    monkeypatch.setattr(settings, "BUDGET_DAILY_USD", 100.0)
    monkeypatch.setattr(settings, "BUDGET_MONTHLY_USD", 50.0)
    monkeypatch.setattr(budget_guard, "_current_spend", lambda: (5.0, 100.0))
    assert budget_guard.is_allowed() is False
    with pytest.raises(budget_guard.BudgetExceeded):
        budget_guard.check_or_raise()


def test_soft_cap_warns_but_allows(monkeypatch, caplog):
    monkeypatch.setattr(settings, "BUDGET_GUARD_ENABLED", True)
    monkeypatch.setattr(settings, "BUDGET_DAILY_USD", 10.0)
    monkeypatch.setattr(settings, "BUDGET_MONTHLY_USD", 1000.0)
    monkeypatch.setattr(settings, "BUDGET_SOFT_CAP_FRAC", 0.80)
    monkeypatch.setattr(budget_guard, "_current_spend", lambda: (8.5, 50.0))
    assert budget_guard.is_allowed() is True
    budget_guard.check_or_raise()  # no raise


def test_status_snapshot(monkeypatch):
    monkeypatch.setattr(settings, "BUDGET_DAILY_USD", 10.0)
    monkeypatch.setattr(settings, "BUDGET_MONTHLY_USD", 100.0)
    monkeypatch.setattr(budget_guard, "_current_spend", lambda: (4.0, 20.0))
    st = budget_guard.status()
    assert st["spend_24h_usd"] == 4.0
    assert st["daily_cap_usd"] == 10.0
    assert st["hard_breached"] is False
    assert st["soft_breached"] is False
