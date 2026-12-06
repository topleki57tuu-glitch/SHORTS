"""
Regression tests for ``core.vlm_judge``.

The judge integrates moviepy + PIL + OpenAI. We stub all three so
the tests stay hermetic and fast. The shape pinned here:

* When disabled, ``judge`` returns a no-op report with a clear
  ``error`` field — never raises, never calls the API.
* When the API key is missing, behaves the same way.
* When the cost estimate exceeds the cap, the call is aborted
  *before* any frame extraction / API call.
* On a successful call, ``score`` and ``issues`` are parsed from
  the strict-JSON response and clamped to valid ranges.
* Any API/parse failure ends up in ``error``, not as an exception.
"""
from __future__ import annotations

import base64
import json
import sys
import types
from unittest.mock import MagicMock, patch

import pytest


def _fake_completion(content: str, prompt_tokens=800, completion_tokens=120):
    """Build an object that quacks like ``openai.ChatCompletion``."""
    msg = types.SimpleNamespace(content=content)
    choice = types.SimpleNamespace(message=msg)
    usage = types.SimpleNamespace(prompt_tokens=prompt_tokens,
                                   completion_tokens=completion_tokens)
    return types.SimpleNamespace(choices=[choice], usage=usage)


def _install_fake_openai(monkeypatch, completion):
    """Replace ``openai.OpenAI`` with a stub returning ``completion``."""
    fake_module = types.ModuleType("openai")
    client = MagicMock()
    client.chat.completions.create.return_value = completion
    fake_module.OpenAI = MagicMock(return_value=client)
    monkeypatch.setitem(sys.modules, "openai", fake_module)
    return client


# ─── Disabled / unconfigured ────────────────────────────────────────────────

def test_disabled_returns_noop_report(monkeypatch):
    from core import vlm_judge
    monkeypatch.setattr(vlm_judge, "_cfg",
                         lambda name, default: False if name == "VLM_JUDGE_ENABLED"
                         else default)
    report = vlm_judge.judge(video_path="x.mp4", script="hello world")
    assert report.enabled is False
    assert "disabled" in (report.error or "").lower()
    assert report.score == 0.0


def test_missing_api_key_returns_error(monkeypatch):
    from core import vlm_judge

    def _cfg(name, default):
        if name == "VLM_JUDGE_ENABLED":
            return True
        if name in ("OPENAI_API_KEY", "LLM_API_KEY"):
            return ""
        return default

    monkeypatch.setattr(vlm_judge, "_cfg", _cfg)
    report = vlm_judge.judge(video_path="x.mp4", script="hello")
    assert report.enabled is True
    assert "key" in (report.error or "").lower()


# ─── Cost cap ───────────────────────────────────────────────────────────────

def test_cost_cap_aborts_call(monkeypatch):
    """If estimate > cap, no frames are extracted and no API is called."""
    from core import vlm_judge

    def _cfg(name, default):
        if name == "VLM_JUDGE_ENABLED":
            return True
        if name in ("OPENAI_API_KEY", "LLM_API_KEY"):
            return "sk-fake"
        if name == "VLM_JUDGE_MAX_COST_USD":
            return 0.0  # zero cap → always exceeds
        if name == "VLM_JUDGE_MODEL":
            return "gpt-4o-mini"
        return default

    monkeypatch.setattr(vlm_judge, "_cfg", _cfg)
    extracted = MagicMock()
    monkeypatch.setattr(vlm_judge, "_extract_keyframes", extracted)

    report = vlm_judge.judge(video_path="x.mp4", script="hello")
    assert "cost" in (report.error or "").lower()
    extracted.assert_not_called()  # fail-fast before frame extraction


# ─── Frame extraction failure ───────────────────────────────────────────────

def test_no_frames_returns_error(monkeypatch):
    from core import vlm_judge

    def _cfg(name, default):
        if name == "VLM_JUDGE_ENABLED":
            return True
        if name in ("OPENAI_API_KEY", "LLM_API_KEY"):
            return "sk-fake"
        if name == "VLM_JUDGE_MAX_COST_USD":
            return 1.0
        if name == "VLM_JUDGE_MODEL":
            return "gpt-4o-mini"
        return default

    monkeypatch.setattr(vlm_judge, "_cfg", _cfg)
    monkeypatch.setattr(vlm_judge, "_extract_keyframes", lambda p, n: [])

    report = vlm_judge.judge(video_path="x.mp4", script="hello")
    assert "keyframes" in (report.error or "").lower()


# ─── Happy path ─────────────────────────────────────────────────────────────

def test_successful_call_parses_score_and_issues(monkeypatch):
    from core import vlm_judge

    def _cfg(name, default):
        if name == "VLM_JUDGE_ENABLED":
            return True
        if name in ("OPENAI_API_KEY", "LLM_API_KEY"):
            return "sk-fake"
        if name == "VLM_JUDGE_MAX_COST_USD":
            return 1.0
        if name == "VLM_JUDGE_MODEL":
            return "gpt-4o-mini"
        if name == "VLM_JUDGE_FRAMES":
            return 4
        return default

    monkeypatch.setattr(vlm_judge, "_cfg", _cfg)
    # Simulate 4 successful keyframes (raw bytes content unused
    # because the OpenAI client is stubbed).
    monkeypatch.setattr(vlm_judge, "_extract_keyframes",
                         lambda p, n: [b"jpegA", b"jpegB", b"jpegC", b"jpegD"])

    completion = _fake_completion(json.dumps({
        "score": 0.83,
        "issues": ["frame 2 stock footage doesn't match Tesla mention"],
    }))
    _install_fake_openai(monkeypatch, completion)

    report = vlm_judge.judge(video_path="x.mp4",
                              script="The 2024 Tesla Model Y has...")
    assert report.error is None
    assert report.score == pytest.approx(0.83, abs=1e-3)
    assert report.n_frames == 4
    assert any("Tesla" in i for i in report.issues)
    assert report.cost_usd > 0


def test_score_clamped_to_unit_interval(monkeypatch):
    """A buggy LLM returning score=1.5 must be clamped to 1.0."""
    from core import vlm_judge

    def _cfg(name, default):
        return {"VLM_JUDGE_ENABLED": True, "OPENAI_API_KEY": "sk-fake",
                 "VLM_JUDGE_MAX_COST_USD": 1.0,
                 "VLM_JUDGE_MODEL": "gpt-4o-mini",
                 "VLM_JUDGE_FRAMES": 1}.get(name, default)
    monkeypatch.setattr(vlm_judge, "_cfg", _cfg)
    monkeypatch.setattr(vlm_judge, "_extract_keyframes",
                         lambda p, n: [b"jpegA"])
    completion = _fake_completion(json.dumps({"score": 1.5, "issues": []}))
    _install_fake_openai(monkeypatch, completion)

    report = vlm_judge.judge(video_path="x.mp4", script="x")
    assert report.score == 1.0


def test_invalid_json_response_falls_through_to_error(monkeypatch):
    from core import vlm_judge

    def _cfg(name, default):
        return {"VLM_JUDGE_ENABLED": True, "OPENAI_API_KEY": "sk-fake",
                 "VLM_JUDGE_MAX_COST_USD": 1.0,
                 "VLM_JUDGE_MODEL": "gpt-4o-mini",
                 "VLM_JUDGE_FRAMES": 1}.get(name, default)
    monkeypatch.setattr(vlm_judge, "_cfg", _cfg)
    monkeypatch.setattr(vlm_judge, "_extract_keyframes",
                         lambda p, n: [b"jpegA"])
    completion = _fake_completion("not json at all")
    _install_fake_openai(monkeypatch, completion)

    report = vlm_judge.judge(video_path="x.mp4", script="x")
    assert "parse" in (report.error or "").lower()
    assert report.score == 0.0  # default kept


def test_api_exception_does_not_raise(monkeypatch):
    from core import vlm_judge

    def _cfg(name, default):
        return {"VLM_JUDGE_ENABLED": True, "OPENAI_API_KEY": "sk-fake",
                 "VLM_JUDGE_MAX_COST_USD": 1.0,
                 "VLM_JUDGE_MODEL": "gpt-4o-mini",
                 "VLM_JUDGE_FRAMES": 1}.get(name, default)
    monkeypatch.setattr(vlm_judge, "_cfg", _cfg)
    monkeypatch.setattr(vlm_judge, "_extract_keyframes",
                         lambda p, n: [b"jpegA"])

    fake_module = types.ModuleType("openai")
    client = MagicMock()
    client.chat.completions.create.side_effect = RuntimeError("rate limit")
    fake_module.OpenAI = MagicMock(return_value=client)
    monkeypatch.setitem(sys.modules, "openai", fake_module)

    # Must not raise — error captured in report.
    report = vlm_judge.judge(video_path="x.mp4", script="x")
    assert "rate limit" in (report.error or "")


# ─── Cost estimator math ────────────────────────────────────────────────────

def test_cost_estimate_scales_with_frame_count():
    from core.vlm_judge import _estimate_cost
    one = _estimate_cost(1, "gpt-4o-mini")
    four = _estimate_cost(4, "gpt-4o-mini")
    eight = _estimate_cost(8, "gpt-4o-mini")
    # More frames → more tokens → higher cost (monotonic).
    assert one < four < eight
    # Mini must be substantially cheaper than full gpt-4o.
    assert _estimate_cost(4, "gpt-4o-mini") < _estimate_cost(4, "gpt-4o") / 5


# ─── Build messages includes images correctly ──────────────────────────────

def test_build_messages_encodes_images_as_data_urls():
    from core.vlm_judge import _build_messages

    msgs = _build_messages("hello narration", [b"\xff\xd8raw_jpeg_1",
                                                b"\xff\xd8raw_jpeg_2"])
    assert len(msgs) == 2
    user = msgs[1]
    assert user["role"] == "user"
    image_parts = [p for p in user["content"]
                    if isinstance(p, dict) and p.get("type") == "image_url"]
    assert len(image_parts) == 2
    for p in image_parts:
        url = p["image_url"]["url"]
        assert url.startswith("data:image/jpeg;base64,")
        # Decode round-trips back to original bytes.
        b64 = url.split(",", 1)[1]
        decoded = base64.b64decode(b64)
        assert decoded.startswith(b"\xff\xd8")
