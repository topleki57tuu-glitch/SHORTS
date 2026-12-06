"""Unit tests for metadata generator title rules integration."""

import sys
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.metadata_generator import generate_metadata


@pytest.mark.asyncio
async def test_generate_metadata_integration_clean_and_score(monkeypatch):
    # Mock LLM service generate to return:
    # 1. Title that has banned opener: "Узнай, как ускорить Python за 5 секунд! 🚀"
    # 2. Title with too many emojis: "Claude лучше GPT в 3 раза! 🚀😱🔥"
    # 3. Clean and high-performing title: "3 трюка в Python, которые сэкономят 2 часа 🚀"
    # 4. Clean but low weight title: "Простой код в Python"
    json_response = (
        '{"titles": ['
        '"Узнай, как ускорить Python за 5 секунд! 🚀", '
        '"Claude лучше GPT в 3 раза! 🚀😱🔥", '
        '"3 трюка в Python, которые сэкономят 2 часа 🚀", '
        '"Простой код в Python"'
        '], '
        '"description": "Крутые фишки Python на каждый день! Подпишись!", '
        '"hashtags": ["#python", "#programming", "#shorts"]}'
    )

    # Mock llm_service.generate
    mock_generate = AsyncMock(return_value=json_response)
    import core.llm_service
    monkeypatch.setattr(core.llm_service.llm_service, "generate", mock_generate)

    # Force settings language to "ru"
    from config import settings
    monkeypatch.setattr(settings, "CONTENT_LANGUAGE", "ru")

    # Mock ab_select.pick_best_title to fail to verify the title_rules fallback pick
    import core.ab_select
    monkeypatch.setattr(core.ab_select, "pick_best_title", AsyncMock(side_effect=RuntimeError("AB select timeout")))

    # Run
    res = await generate_metadata("Python Optimization", "Write fast python code.")

    # Let's see what was selected
    # Banned starters should be filtered out.
    # Too many emojis (🚀😱🔥) should be stripped down to 1 emoji: "Claude лучше GPT в 3 раза! 🚀"
    # The high-performing title: "3 трюка в Python, которые сэкономят 2 часа 🚀" has a high score.
    # Therefore, the chosen title should be the third one because it has the highest CTR score.
    assert res["title"] == "3 трюка в Python, которые сэкономят 2 часа 🚀"
    assert "Крутые фишки Python на каждый день! Подпишись!" in res["description"]
    assert "#python" in res["hashtags"]
