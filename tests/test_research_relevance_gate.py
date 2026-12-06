"""Regression: research relevance gate must drop off-topic snippets.

Reproduces the prod bug where a video about "Топ-3 команды Git" cited
a Habr article on prompting techniques. Reason: the old keyword filter
matched on the substring "git" anywhere in the body, so any prompting
post that incidentally mentioned `git push` slipped through.
"""
from __future__ import annotations

from core import research


def test_relevance_gate_drops_offtopic_substring_match():
    items = [
        # On-topic: a Git tutorial.
        {"title": "10 команд git, которые должен знать каждый",
         "snippet": "git status, git commit, git push, git pull, git rebase",
         "url": "https://example.com/git", "source": "rss"},
        # Off-topic: prompting article that incidentally mentions git.
        {"title": "Шесть техник промптинга для LLM",
         "snippet": "few-shot, chain of thought, ReAct. Код можно держать в "
                    "git, но статья не об этом.",
         "url": "https://habr.com/p", "source": "rss"},
    ]
    kept = research._filter_by_relevance(items, "Топ-3 команды Git", limit=4)
    titles = [it["title"] for it in kept]
    assert any("git" in t.lower() for t in titles), \
        "on-topic git article must survive the gate"
    assert not any("промптинга" in t.lower() for t in titles), \
        "off-topic prompting article must be dropped (was the prod bug)"


def test_relevance_gate_returns_empty_when_all_offtopic():
    items = [
        {"title": "Рецепт борща", "snippet": "свёкла, капуста, картошка",
         "url": "https://x", "source": "rss"},
        {"title": "Как ухаживать за кошкой",
         "snippet": "кормление, лоток, игрушки", "url": "https://y", "source": "rss"},
    ]
    kept = research._filter_by_relevance(
        items, "Топ-3 команды Git", limit=4, threshold=0.15,
    )
    assert kept == [], "totally unrelated items must all be rejected"


def test_relevance_gate_orders_by_similarity_desc():
    items = [
        {"title": "слегка про git", "snippet": "git упомянут вскользь",
         "url": "https://low", "source": "rss"},
        {"title": "git rebase, git merge — полное руководство",
         "snippet": "git checkout, git branch, git stash, git rebase",
         "url": "https://high", "source": "rss"},
    ]
    kept = research._filter_by_relevance(items, "git rebase", limit=2)
    assert kept, "expected at least one match"
    assert kept[0]["url"] == "https://high", \
        "stronger semantic match must come first"
