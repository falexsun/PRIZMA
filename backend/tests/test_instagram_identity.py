import pytest

from app.parsers import instagram
from app.parsers.base import Metrics, ParserUnavailableError
from app.parsers.instagram_media import extract_target_metrics, instagram_shortcode, media_id_from_shortcode
from instagram_calcxi_parser import stats_from_json


def test_shortcode_ignores_share_query_and_profile_prefix():
    assert instagram_shortcode("https://www.instagram.com/user/reels/ABC12/?igsh=xyz") == "ABC12"


def test_recommended_reels_and_comment_likes_are_not_post_metrics():
    payload = {"items": [
        {"code": "another", "product_type": "clips", "like_count": 1916, "comment_count": 612, "share_count": 357},
        {"like_count": 35, "view_count": 35},
        {"shortcode": "target", "like_count": 13, "comment_count": 0},
    ]}
    assert extract_target_metrics(payload, "target") == {"likes": 13, "comments": 0}
    assert extract_target_metrics(payload, "missing") == {}


def test_matching_media_id_and_split_responses_keep_explicit_zero():
    payload = [
        {"pk": media_id_from_shortcode("ABC12") + "_123", "like_count": 0, "play_count": 500},
        {"shortcode": "ABC12", "edge_media_to_parent_comment": {"count": 4}, "share_count": 7},
    ]
    assert extract_target_metrics(payload, "ABC12") == {"likes": 0, "views": 500, "comments": 4, "shares": 7}


def test_calcxi_rejects_unrelated_example_and_accepts_verified_url():
    url = "https://www.instagram.com/reel/ABC12/"
    assert stats_from_json({"likes": 1916, "comments": 612, "shares": 357}, url) is None
    result = stats_from_json({"url": url, "likes": 13, "views": 450}, url)
    assert (result.likes, result.views) == (13, 450)
    assert stats_from_json({"url": url, "code": "wrong", "likes": 1916}, url) is None


@pytest.mark.asyncio
async def test_verified_browser_counters_are_not_replaced_by_other_sources(tmp_path, monkeypatch):
    session = tmp_path / "session.json"
    session.touch()
    monkeypatch.setattr(instagram, "_instagram_storage_state_path", lambda: session)
    monkeypatch.setattr(instagram, "_fetch_reel_via_playwright", lambda *args: (35, 1, 1734, 11, None))
    monkeypatch.setattr(instagram, "_fetch_via_direct_graphql", lambda url: Metrics(likes=999, hashtags=["news"]))
    result = await instagram.fetch("https://www.instagram.com/reel/ABC12/?igsh=xyz")
    assert (result.likes, result.comments, result.views, result.reposts) == (35, 1, 1734, 11)
    assert result.hashtags == ["news"]


@pytest.mark.asyncio
async def test_partial_browser_result_fills_views_and_preserves_zero(tmp_path, monkeypatch):
    session = tmp_path / "session.json"
    session.touch()
    monkeypatch.setattr(instagram, "_instagram_storage_state_path", lambda: session)
    monkeypatch.setattr(instagram, "_fetch_reel_via_playwright", lambda *args: (13, 0, None, None, None))
    async def calcxi(url):
        return Metrics(likes=12, comments=9, views=450, reposts=7)
    monkeypatch.setattr(instagram, "_fetch_via_calcxi", calcxi)
    monkeypatch.setattr(instagram, "_fetch_via_direct_graphql", lambda url: Metrics(likes=14, comments=10, views=451))
    result = await instagram.fetch("https://www.instagram.com/reel/ABC12/?igsh=xyz")
    assert (result.likes, result.comments, result.views, result.reposts) == (13, 0, 451, 7)


@pytest.mark.asyncio
async def test_partial_calcxi_does_not_skip_direct_source(tmp_path, monkeypatch):
    monkeypatch.setattr(instagram, "_instagram_storage_state_path", lambda: tmp_path / "missing")
    async def calcxi(url):
        return Metrics(likes=318, reposts=7, saves=12, views=46900)
    monkeypatch.setattr(instagram, "_fetch_via_calcxi", calcxi)
    monkeypatch.setattr(instagram, "_fetch_via_direct_graphql", lambda url: Metrics(likes=320, comments=4))
    result = await instagram.fetch("https://www.instagram.com/reel/ABC12/")
    assert (result.likes, result.comments, result.views, result.reposts) == (320, 4, 46900, 7)


@pytest.mark.asyncio
async def test_unavailable_sources_do_not_create_successful_zero_metrics(tmp_path, monkeypatch):
    monkeypatch.setattr(instagram, "_instagram_storage_state_path", lambda: tmp_path / "missing")
    def unavailable(*args):
        raise ParserUnavailableError("No target media")
    async def no_calcxi(url):
        raise ParserUnavailableError("No target media")
    monkeypatch.setattr(instagram, "_fetch_via_calcxi", no_calcxi)
    monkeypatch.setattr(instagram, "_fetch_via_direct_graphql", unavailable)
    monkeypatch.setattr(instagram, "_fetch_public_sync", unavailable)
    with pytest.raises(ParserUnavailableError):
        await instagram.fetch("https://www.instagram.com/reel/ABC12/")
