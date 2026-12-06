"""
Test-suite setup.

Critical job: make sure pytest never writes anything to
``logs/ai_shorts_factory.log``. The production loguru sink is added by
``core.logger.setup_logger`` only when ``main.py`` / ``cli.py`` calls it,
but a stray ``logger.add(<file>)`` from any imported module (or, more
sneakily, redirected stderr captured by a parent process) would poison
the production log with test artefacts like ``_FakeQuotaError``,
``boom``, or ``video 99999`` — making real incident diagnosis painful.

We do two things at session start:
  1. ``logger.remove()`` — drop ALL handlers loguru may have attached on
     import (default stderr included, since pytest captures it anyway).
  2. Re-attach a single stderr handler at WARNING level so debug spam
     during test runs doesn't drown the pytest output.

Result: ``ai_shorts_factory.log`` stays untouched by every ``pytest`` run.
"""
from __future__ import annotations

import sys

import pytest
from loguru import logger


@pytest.fixture(scope="session", autouse=True)
def _isolate_loguru_from_production_log():
    """Strip every loguru sink at session start so tests can't write to the
    production log file, even if a module under test internally calls
    ``logger.add(...)`` against that path."""
    logger.remove()
    sink_id = logger.add(
        sys.stderr,
        level="WARNING",
        format="{time:HH:mm:ss} | {level: <8} | {name}:{function}:{line} - {message}",
    )
    yield
    try:
        logger.remove(sink_id)
    except Exception:
        pass
