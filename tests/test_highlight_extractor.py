"""Tests for core.highlight_extractor peak finding."""
from core import highlight_extractor


def _flat_curve(n=20, base=50.0):
    return [{"t_s": i, "retention_pct": base} for i in range(n)]


def _curve_with_peak(peak_at=10, peak=80.0, base=50.0, n=20):
    return [{"t_s": i,
             "retention_pct": peak if i == peak_at else base + (i % 3)}
            for i in range(n)]


def test_smooth_window_handles_short_series():
    out = highlight_extractor._smooth([1.0, 2.0, 3.0], w=5)
    assert out == [1.0, 2.0, 3.0]


def test_smooth_averages():
    out = highlight_extractor._smooth([10, 10, 10, 10, 10], w=3)
    assert all(abs(v - 10.0) < 1e-6 for v in out)


def test_find_peaks_empty_for_flat_curve():
    out = highlight_extractor.find_peaks(_flat_curve())
    assert out == []


def test_find_peaks_finds_obvious_spike():
    curve = _curve_with_peak(peak_at=10, peak=120.0)
    out = highlight_extractor.find_peaks(curve)
    assert out
    # At least one peak near t=10 (smoothing may shift slightly).
    assert any(abs(p["t_s"] - 10) <= 2 for p in out)


def test_find_peaks_respects_min_gap():
    # Two peaks 2s apart with min_gap_s=4 → only the higher should remain.
    curve = [{"t_s": i, "retention_pct": 50.0} for i in range(20)]
    curve[10]["retention_pct"] = 100.0
    curve[12]["retention_pct"] = 90.0
    out = highlight_extractor.find_peaks(curve, min_gap_s=4.0, min_z=0.5)
    assert len(out) <= 1


def test_words_at_window_filters_by_time():
    transcript = [
        {"start": 1.0, "word": "alpha"},
        {"start": 5.0, "word": "beta"},
        {"start": 10.0, "word": "gamma"},
    ]
    text = highlight_extractor.words_at(transcript, t0=4.0, t1=6.0)
    assert "beta" in text
    assert "alpha" not in text
    assert "gamma" not in text


def test_extract_returns_window_text():
    curve = _curve_with_peak(peak_at=10, peak=120.0)
    transcript = [{"start": 9.0, "word": "ключ"},
                  {"start": 10.5, "word": "момент"}]
    out = highlight_extractor.extract("vid1", retention_curve=curve,
                                       transcript=transcript)
    assert out
    assert "ключ" in out[0]["text"] or "момент" in out[0]["text"]
    assert out[0]["window_s"][0] < out[0]["window_s"][1]


def test_persist_writes_files(tmp_path, monkeypatch):
    monkeypatch.setattr(highlight_extractor, "HIGHLIGHTS_DIR", tmp_path)
    monkeypatch.setattr(highlight_extractor, "INDEX_PATH", tmp_path / "_index.yaml")
    p = highlight_extractor.persist("vid42", [{"t_s": 5.0, "retention_pct": 70.0,
                                                "text": "alpha", "window_s": [3, 7]}])
    assert p.exists()
    assert (tmp_path / "_index.yaml").exists()
