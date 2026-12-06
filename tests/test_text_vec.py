"""Tests for core.text_vec TF-IDF cosine."""
from core import text_vec


def test_char_ngrams_basic():
    grams = text_vec.char_ngrams("hello", n=3)
    assert "hel" in grams
    assert "llo" in grams


def test_char_ngrams_empty():
    assert text_vec.char_ngrams("") == []


def test_vectorise_l2_normalised():
    v = text_vec.vectorise("How to use ChatGPT for code review")
    assert v
    norm = sum(x * x for x in v.values()) ** 0.5
    assert abs(norm - 1.0) < 1e-6


def test_cosine_self_is_one():
    v = text_vec.vectorise("AI Python tutorial")
    assert abs(text_vec.cosine(v, v) - 1.0) < 1e-6


def test_cosine_orthogonal_low():
    a = text_vec.vectorise("cooking pasta carbonara")
    b = text_vec.vectorise("Python list comprehension")
    sim = text_vec.cosine(a, b)
    assert sim < 0.3


def test_cosine_similar_pair_high():
    a = text_vec.vectorise("How to use ChatGPT for code review")
    b = text_vec.vectorise("Using ChatGPT to review your code")
    sim = text_vec.cosine(a, b)
    assert sim > 0.5


def test_top_similar_returns_best_first():
    corpus = [
        "Python list comprehension",
        "Python dict comprehension tricks",
        "Vegan pasta recipe",
    ]
    out = text_vec.top_similar("List comprehension Python tutorial", corpus, top_k=2)
    assert len(out) == 2
    assert out[0][1] >= out[1][1]
    # Top hit should be one of the Python entries.
    assert out[0][0] in (0, 1)


def test_centroid_aggregates():
    vs = [text_vec.vectorise("AI tools"), text_vec.vectorise("AI software")]
    c = text_vec.centroid(vs)
    assert c
    norm = sum(x * x for x in c.values()) ** 0.5
    assert abs(norm - 1.0) < 1e-6
