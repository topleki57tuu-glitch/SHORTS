"""Tests for core.net_resilience: transient error classification and retry behaviors."""
import pytest
from core.net_resilience import _is_transient, with_retry


def test_winerror_10013_is_transient():
    exc = OSError(10013, "Permission denied [WinError 10013] Сделана попытка доступа к сокету методом, запрещенным правами доступа")
    assert _is_transient(exc) is True


def test_with_retry_on_winerror_10013():
    attempts = 0
    def failing_func():
        nonlocal attempts
        attempts += 1
        if attempts < 3:
            raise OSError(10013, "Permission denied [WinError 10013]")
        return "success"

    res = with_retry(failing_func, max_attempts=3, base_delay=0.01, label="test_retry")
    assert res == "success"
    assert attempts == 3
