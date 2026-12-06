"""
Regression: when a zombie python.exe holds the dashboard port, startup
must not blow up with a confusing ``[Errno 10048]``. Instead we hunt
for the next free port in a small range.
"""
from __future__ import annotations

import socket

import pytest

import main


def _hold_port(host: str, port: int) -> socket.socket:
    """Open and bind a socket so the OS reports the port as in-use."""
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind((host, port))
    s.listen(1)
    return s


def test_finds_preferred_port_when_free():
    """First-choice path: ``preferred`` itself is bindable.

    Picks a port dynamically by asking the OS for one — hard-coding a
    constant (e.g. 53219) caused a flake when the running dashboard
    instance happened to be bound to it on the developer machine.
    """
    # Ask the OS for a guaranteed-free ephemeral port, then close it
    # before passing the number to ``_find_free_port`` which will
    # re-bind to verify.
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    probe.bind(("127.0.0.1", 0))
    candidate = probe.getsockname()[1]
    probe.close()

    chosen = main._find_free_port(candidate, attempts=3)
    assert chosen == candidate


def test_falls_back_to_next_free_port_when_busy():
    """Zombie holds N; we pick N+1 silently."""
    busy_port = 53220
    holder = _hold_port("127.0.0.1", busy_port)
    try:
        chosen = main._find_free_port(busy_port, attempts=5)
        assert chosen is not None
        assert chosen != busy_port
        assert chosen >= busy_port + 1
        assert chosen <= busy_port + 4
    finally:
        holder.close()


def test_returns_none_when_all_ports_busy():
    """All probed ports occupied → return None so caller can log+skip."""
    base = 53230
    holders = [_hold_port("127.0.0.1", base + i) for i in range(3)]
    try:
        chosen = main._find_free_port(base, attempts=3)
        assert chosen is None
    finally:
        for h in holders:
            h.close()
