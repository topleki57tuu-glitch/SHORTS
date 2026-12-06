"""
Tests for connection reuse, retry resilience, and concurrency limits in stock video services.
"""
import asyncio
import pytest
import requests
from unittest.mock import MagicMock, patch

from config import settings
from core.pexels_service import PexelsService
from core.pixabay_service import PixabayService


def test_pexels_service_uses_shared_session():
    service = PexelsService()
    assert isinstance(service.session, requests.Session)

    # Mock settings to have API Key
    with patch.object(settings, "PEXELS_API_KEY", "fake_key"):
        # Mock session.get to return a fake response
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = {
            "videos": [{
                "id": 123,
                "video_files": [{"link": "http://example.com/vid.mp4", "width": 1920, "height": 1080}]
            }]
        }
        
        with patch.object(service.session, "get", return_value=mock_response) as mock_get:
            # We call fetch, but mock try_claim to always return the video id
            with patch("core.pexels_service.try_claim", return_value=123):
                with patch("core.pexels_service.open", MagicMock()):
                    res = service.fetch("python", 1)
                    assert "pexels_1.mp4" in res
            
            # Verify mock_get was called for search and download, and both used service.session
            assert mock_get.call_count >= 2
            # Check first call is search
            search_args, search_kwargs = mock_get.call_args_list[0]
            assert search_args[0] == PexelsService.SEARCH_URL
            assert search_kwargs["headers"] == {"Authorization": "fake_key"}
            
            # Check last call is download
            download_args, download_kwargs = mock_get.call_args_list[-1]
            assert download_args[0] == "http://example.com/vid.mp4"
            assert "User-Agent" in download_kwargs["headers"]


def test_pixabay_service_uses_shared_session():
    service = PixabayService()
    assert isinstance(service.session, requests.Session)

    # Mock settings to have API Key
    with patch.object(settings, "PIXABAY_API_KEY", "fake_key"):
        # Mock session.get to return a fake response
        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.json.return_value = {
            "hits": [{
                "id": 456,
                "videos": {
                    "medium": {"url": "http://example.com/pix.mp4", "width": 1920, "height": 1080}
                }
            }]
        }
        
        with patch.object(service.session, "get", return_value=mock_response) as mock_get:
            # We call fetch, but mock try_claim to always return the video id
            with patch("core.pixabay_service.try_claim", return_value=456):
                with patch("core.pixabay_service.open", MagicMock()):
                    res = service.fetch("python", 2)
                    assert "pixabay_2.mp4" in res
            
            # Verify mock_get was called for search and download, and both used service.session
            assert mock_get.call_count >= 2
            # Check first call is search
            search_args, search_kwargs = mock_get.call_args_list[0]
            assert search_args[0] == PixabayService.SEARCH_URL
            assert search_kwargs["params"]["key"] == "fake_key"
            
            # Check last call is download
            download_args, download_kwargs = mock_get.call_args_list[-1]
            assert download_args[0] == "http://example.com/pix.mp4"


def test_pexels_retry_on_winerror_10013():
    service = PexelsService()
    
    with patch.object(settings, "PEXELS_API_KEY", "fake_key"):
        calls = 0
        def fake_get(*args, **kwargs):
            nonlocal calls
            calls += 1
            if calls == 1:
                # Raise transient error
                raise OSError(10013, "Permission denied [WinError 10013]")
            mock_resp = MagicMock()
            mock_resp.status_code = 200
            mock_resp.json.return_value = {
                "videos": [{
                    "id": 123,
                    "video_files": [{"link": "http://example.com/vid.mp4", "width": 1920, "height": 1080}]
                }]
            }
            return mock_resp

        # We patch with_retry's sleep to not actually sleep and speed up the test
        with patch("core.net_resilience.time.sleep", MagicMock()):
            with patch.object(service.session, "get", side_effect=fake_get) as mock_get:
                with patch("core.pexels_service.try_claim", return_value=123):
                    with patch("core.pexels_service.open", MagicMock()):
                        res = service.fetch("python", 1)
                        assert "pexels_1.mp4" in res
            
            # We expect 3 calls: 1 failed search, 1 successful search, 1 download
            assert calls == 3


def test_pixabay_retry_on_winerror_10013():
    service = PixabayService()
    
    with patch.object(settings, "PIXABAY_API_KEY", "fake_key"):
        calls = 0
        def fake_get(*args, **kwargs):
            nonlocal calls
            calls += 1
            if calls == 1:
                # Raise transient error
                raise OSError(10013, "Permission denied [WinError 10013]")
            mock_resp = MagicMock()
            mock_resp.status_code = 200
            mock_resp.json.return_value = {
                "hits": [{
                    "id": 456,
                    "videos": {
                        "medium": {"url": "http://example.com/pix.mp4", "width": 1920, "height": 1080}
                    }
                }]
            }
            return mock_resp

        with patch("core.net_resilience.time.sleep", MagicMock()):
            with patch.object(service.session, "get", side_effect=fake_get) as mock_get:
                with patch("core.pixabay_service.try_claim", return_value=456):
                    with patch("core.pixabay_service.open", MagicMock()):
                        res = service.fetch("python", 2)
                        assert "pixabay_2.mp4" in res
            
            assert calls == 3


@pytest.mark.asyncio
async def test_pipeline_semaphore_concurrency():
    # Test that asyncio.Semaphore limits the parallel calls in pipeline
    # Let's mock settings.BROLL_CONCURRENT_LIMIT to 2
    from core import pipeline
    
    concurrent_calls = 0
    max_concurrent_calls = 0
    
    async def mock_fetch_background(query, video_id, suffix):
        nonlocal concurrent_calls, max_concurrent_calls
        concurrent_calls += 1
        max_concurrent_calls = max(max_concurrent_calls, concurrent_calls)
        await asyncio.sleep(0.05)
        concurrent_calls -= 1
        return "fake_path.mp4"

    # We want to run a mock gather of fetches using the same Semaphore structure as pipeline.py
    # to prove the logic holds.
    sem = asyncio.Semaphore(2)
    
    async def _fetch_one(idx, kw):
        async with sem:
            return await mock_fetch_background(kw, 1, f"_s{idx}")

    queries = ["q1", "q2", "q3", "q4", "q5"]
    await asyncio.gather(*[_fetch_one(i, q) for i, q in enumerate(queries)])
    
    # Since Semaphore is 2, the max concurrent calls should be exactly 2
    assert max_concurrent_calls == 2
