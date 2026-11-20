import asyncio
import json
import re
from pathlib import Path
from urllib.parse import urlparse

import httpx
from bs4 import BeautifulSoup

from app.core.config import settings
from app.parsers.base import Metrics, ParserNotFoundError, ParserUnavailableError
from app.parsers.instagram_media import extract_target_metrics, instagram_shortcode, media_id_from_shortcode, is_target_media
from app.services.hashtag_extractor import extract_hashtags
from app.services.proxy import normalize_proxy
from app.services.proxy_routing import get_proxy_for_platform


def _instagram_storage_state_path() -> Path:
    return Path("uploads") / "instagram_storage_state.json"


def _playwright_proxy(proxy_url: str | None) -> dict | None:
    if not proxy_url:
        return None
    parsed = urlparse(proxy_url)
    if not parsed.scheme or not parsed.hostname:
        return {"server": proxy_url}
    result = {"server": f"{parsed.scheme}://{parsed.hostname}:{parsed.port}"}
    if parsed.username:
        result["username"] = parsed.username
    if parsed.password:
        result["password"] = parsed.password
    return result

def _parse_public_count(value: str) -> int:
    """Parse Instagram's English public meta description counters."""
    cleaned = value.lower().replace("\xa0", " ").replace(",", "")
    match = re.search(r"(\d+(?:\.\d+)?)\s*([km]?)", cleaned)
    if not match:
        return 0
    count = float(match.group(1))
    if match.group(2) == "k":
        count *= 1_000
    elif match.group(2) == "m":
        count *= 1_000_000
    return int(count)


def _fetch_public_sync(url: str) -> Metrics:
    """Read public post counters from Instagram.

    Strategy:
    1. Try embed page via httpx (exact numbers for posts/carousels).
    2. Fall back to og:description parsing for posts with stats.
    3. For Reels: use Playwright to render the page and extract like_count/comment_count from HTML.
    """
    proxy_url = get_proxy_for_platform("instagram") or normalize_proxy(settings.instagram_proxy)
    clean_url = url.replace("/reels/", "/reel/").rstrip("/")

    if "/reel/" in clean_url:
        likes, comments, views, shares, saves = _fetch_reel_via_playwright(clean_url, proxy_url)
        return Metrics(likes=likes or 0, comments=comments or 0, views=views or 0,
                       reposts=shares or 0, saves=saves or 0)

    embed_url = clean_url + "/embed/"
    headers = {"User-Agent": "Mozilla/5.0"}
    likes = 0
    comments = 0
    views = 0

    # Step 1: Try embed page (returns exact numbers for posts/carousels)
    for _ in range(2):
        try:
            with httpx.Client(proxy=proxy_url, timeout=15, follow_redirects=True) as client:
                response = client.get(embed_url, headers=headers)
            if response.status_code == 200:
                html = response.text
                likes_match = re.search(r'"likes_count":\s*(\d+)', html)
                if likes_match:
                    likes = int(likes_match.group(1))
                if not likes:
                    edge_match = re.search(r'"edge_media_preview_like":\s*\{[^}]*"count":\s*(\d+)', html)
                    if edge_match:
                        likes = int(edge_match.group(1))
                comments_match = re.search(r'"comments_count":\s*(\d+)', html)
                if comments_match:
                    comments = int(comments_match.group(1))
                views_match = re.search(r'"video_view_count":\s*(\d+)', html)
                if views_match:
                    views = int(views_match.group(1))
                if likes or comments or views:
                    break
        except httpx.HTTPError:
            pass

    # Step 2: Fall back to og:description (posts/carousels with "X likes, Y comments")
    if not likes and not comments:
        for _ in range(2):
            try:
                with httpx.Client(proxy=proxy_url, timeout=15, follow_redirects=True) as client:
                    response = client.get(clean_url, headers=headers)
                if response.status_code == 200:
                    desc = BeautifulSoup(response.text, "html.parser").find(
                        "meta", attrs={"property": "og:description"}
                    )
                    content = desc.get("content", "") if desc else ""
                    match = re.search(
                        r"([\d.,]+\s*[km]?)\s+likes?,\s*([\d.,]+\s*[km]?)\s+comments?",
                        content, re.IGNORECASE,
                    )
                    if match:
                        likes = _parse_public_count(match.group(1))
                        comments = _parse_public_count(match.group(2))
                        break
            except httpx.HTTPError:
                pass

    # Step 3: For Reels — use Playwright to intercept network JSON + embedded JSON
    if not likes and not comments and not views:
        raise ParserUnavailableError("Instagram did not expose engagement metrics")

    return Metrics(
        likes=likes,
        reposts=0,
        comments=comments,
        saves=0,
        views=views,
    )


def _fetch_reel_via_playwright(url: str, proxy_url: str | None) -> tuple[int | None, ...]:
    """Fetch Reel metrics via headless browser.

    Strategy (from instagram_browser_parser):
    1. Intercept GraphQL/API JSON responses for full media data.
    2. Parse embedded JSON from <script> tags.
    Only accept counters attached to the requested media identity.

    Returns: (likes, comments, views, shares, saves)
    """
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        raise ParserUnavailableError("Playwright is not installed")

    shortcode = instagram_shortcode(url)
    metrics = {}
    captured: list = []

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        context_kwargs: dict = {
            "user_agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36",
            "locale": "en-US",
        }
        session_path = _instagram_storage_state_path()
        if session_path.exists():
            context_kwargs["storage_state"] = str(session_path)
        proxy = _playwright_proxy(proxy_url)
        if proxy:
            context_kwargs["proxy"] = proxy
        context = browser.new_context(**context_kwargs)
        page = context.new_page()

        def _on_response(response):
            resp_url = response.url.lower()
            if not any(x in resp_url for x in ("/api/graphql", "/graphql/query", "/api/v1/")):
                return
            ct = ""
            try:
                ct = response.headers.get("content-type", "")
            except Exception:
                pass
            if "json" not in ct and "graphql" not in resp_url:
                return
            try:
                captured.append(response.json())
            except Exception:
                pass

        page.on("response", _on_response)

        try:
            page.goto(url, wait_until="domcontentloaded", timeout=25_000)
            page.wait_for_timeout(4500)
            page.mouse.wheel(0, 500)
            page.wait_for_timeout(1500)
            # Responses may contain recommended Reels and comment likes too.
            for payload in captured:
                for key, value in extract_target_metrics(payload, shortcode).items():
                    metrics.setdefault(key, value)

            for raw in page.locator("script").all_text_contents():
                try:
                    data = json.loads(raw)
                except (ValueError, TypeError):
                    continue
                for key, value in extract_target_metrics(data, shortcode).items():
                    metrics.setdefault(key, value)

            if session_path.exists() and len(metrics) < 5:
                try:
                    response = context.request.get(
                        f"https://www.instagram.com/api/v1/media/{media_id_from_shortcode(shortcode)}/info/",
                        headers={"X-IG-App-ID": "936619743392459"}, timeout=8000,
                    )
                    if response.ok:
                        for key, value in extract_target_metrics(response.json(), shortcode).items():
                            metrics.setdefault(key, value)
                except Exception:
                    pass

        except Exception:
            pass
        finally:
            browser.close()

    if not metrics:
        raise ParserUnavailableError("Instagram did not expose metrics for the requested Reel (login or access may be required)")
    return tuple(metrics.get(key) for key in ("likes", "comments", "views", "shares", "saves"))


_INSTAGRAM_TIMEOUT = 45  # seconds — hard cap for any Instagram fetch


async def _fetch_via_calcxi(url: str) -> Metrics:
    """Fetch Instagram Reel metrics via Calcxi (buffer site). Returns shares."""
    import sys
    sys.path.insert(0, "/app")
    from instagram_calcxi_parser import scrape_calcxi

    result = await scrape_calcxi(url, timeout_ms=20_000)
    caption = result.caption or ""

    return Metrics(
        likes=result.likes or 0,
        reposts=result.shares or result.reposts or 0,
        comments=result.comments or 0,
        saves=result.saves or 0,
        views=result.views or 0,
        hashtags=extract_hashtags(caption),
    )


def _fetch_via_direct_graphql(url: str) -> Metrics:
    """Fetch Instagram post metrics via logged-out GraphQL API (no login needed)."""
    import json as _json
    import html as _html_lib
    from curl_cffi import requests as http

    IG_ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
    GRAPHQL_DOC_ID = "27130156389949648"
    GRAPHQL_FRIENDLY_NAME = "PolarisLoggedOutDesktopWWWPostRootContentQuery"
    BASE = "https://www.instagram.com"

    clean_url = url.replace("/reels/", "/reel/").rstrip("/")
    # Extract shortcode
    parts = [p for p in clean_url.split("/") if p]
    shortcode = None
    for i, p in enumerate(parts):
        if p in ("p", "reel", "reels", "tv") and i + 1 < len(parts):
            shortcode = parts[i + 1]
            break
    if not shortcode:
        raise ParserNotFoundError(f"Cannot extract shortcode from {url}")

    # Shortcode to media ID
    sc = shortcode
    if len(sc) > 28:
        sc = sc[:-28]
    media_id = 0
    for ch in sc:
        media_id = media_id * 64 + IG_ALPHABET.index(ch)
    media_id = str(media_id)

    proxy_url = get_proxy_for_platform("instagram") or normalize_proxy(settings.instagram_proxy)
    session = http.Session(impersonate="chrome", proxy=proxy_url)

    # 1. Get LSD token from homepage
    home = session.get(BASE + "/", timeout=15)
    home.raise_for_status()

    lsd = None
    for pat in [r'\["LSD",\[\],\{"token":"([^"]+)"', r'"LSD",\[\],\{"token":"([^"]+)"']:
        m = re.search(pat, home.text)
        if m:
            lsd = _html_lib.unescape(m.group(1))
            break
    if not lsd:
        raise ParserUnavailableError("Instagram did not return LSD token")

    # 2. GraphQL request
    canonical = f"{BASE}/p/{shortcode}/"
    headers = {
        "Accept": "*/*",
        "Origin": BASE,
        "X-IG-App-ID": "936619743392459",
        "X-ASBD-ID": "359341",
        "X-IG-WWW-Claim": "0",
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36",
        "Content-Type": "application/x-www-form-urlencoded",
        "X-FB-Friendly-Name": GRAPHQL_FRIENDLY_NAME,
        "X-FB-LSD": lsd,
        "X-Requested-With": "XMLHttpRequest",
        "Referer": canonical,
    }

    csrf = session.cookies.get("csrftoken")
    if csrf:
        headers["X-CSRFToken"] = csrf

    payload = {
        "lsd": lsd,
        "fb_api_caller_class": "RelayModern",
        "fb_api_req_friendly_name": GRAPHQL_FRIENDLY_NAME,
        "server_timestamps": "true",
        "variables": _json.dumps({"media_id": media_id}, separators=(",", ":")),
        "doc_id": GRAPHQL_DOC_ID,
    }

    response = session.post(f"{BASE}/api/graphql", headers=headers, data=payload, timeout=15)

    if response.status_code == 429:
        raise ParserUnavailableError("Instagram rate limit (429)")
    if response.status_code != 200:
        raise ParserUnavailableError(f"Instagram GraphQL returned {response.status_code}")

    data = response.json()
    d = data.get("data", {})
    polaris = d.get("xig_polaris_media", {})
    media = (polaris.get("if_not_gated_logged_out") or polaris) if isinstance(polaris, dict) else None

    if not media:
        raise ParserUnavailableError(f"Instagram did not expose the requested post: {url}")
    if not is_target_media(media, shortcode):
        raise ParserUnavailableError("Instagram GraphQL response did not match the requested post")
    counters = extract_target_metrics(media, shortcode)
    if not counters:
        raise ParserUnavailableError("Instagram GraphQL response contained no post counters")

    likes = counters.get("likes", 0)
    comments = counters.get("comments", 0)
    caption = ""
    cap = media.get("caption")
    if isinstance(cap, dict):
        caption = cap.get("text") or ""
    elif isinstance(cap, str):
        caption = cap

    return Metrics(
        likes=likes,
        reposts=counters.get("shares", 0),
        comments=comments,
        saves=counters.get("saves", 0),
        views=counters.get("views", 0),
        hashtags=extract_hashtags(caption),
    )


async def fetch(url: str) -> Metrics:
    shortcode = instagram_shortcode(url)
    kind = "reel" if "/reel" in urlparse(url).path else "p"
    clean_url = f"https://www.instagram.com/{kind}/{shortcode}/"
    is_reel = "/reel/" in clean_url
    calcxi_result: Metrics | None = None
    browser_result: Metrics | None = None
    browser_fields = {}

    def _with_browser(result: Metrics) -> Metrics:
        for field, value in browser_fields.items():
            setattr(result, field, value)
        return result

    def _merge_metrics(primary: Metrics, fallback: Metrics | None) -> Metrics:
        if fallback is None:
            return primary
        return Metrics(
            likes=primary.likes or fallback.likes,
            reposts=primary.reposts or fallback.reposts,
            comments=primary.comments or fallback.comments,
            saves=primary.saves or fallback.saves,
            views=primary.views or fallback.views,
            hashtags=primary.hashtags or fallback.hashtags,
        )

    def _complete_enough(metrics: Metrics) -> bool:
        return bool(metrics.likes and metrics.comments and metrics.views)

    # Authenticated, identity-checked media takes priority over public fallbacks.
    if is_reel and _instagram_storage_state_path().exists():
        proxy_url = get_proxy_for_platform("instagram") or normalize_proxy(settings.instagram_proxy)
        try:
            pw_likes, pw_comments, pw_views, pw_shares, pw_saves = await asyncio.wait_for(
                asyncio.to_thread(_fetch_reel_via_playwright, clean_url, proxy_url),
                timeout=_INSTAGRAM_TIMEOUT,
            )
            browser_fields = {field: value for field, value in zip(
                ("likes", "comments", "views", "reposts", "saves"),
                (pw_likes, pw_comments, pw_views, pw_shares, pw_saves),
            ) if value is not None}
            if browser_fields:
                browser_result = Metrics(**browser_fields)
                if {"likes", "comments", "views", "reposts"} <= browser_fields.keys():
                    try:
                        caption_metrics = await asyncio.wait_for(
                            asyncio.to_thread(_fetch_via_direct_graphql, clean_url), timeout=15,
                        )
                        browser_result.hashtags = caption_metrics.hashtags
                    except Exception:
                        pass
                    return browser_result
        except Exception:
            pass

    if is_reel:
        try:
            calcxi = await asyncio.wait_for(_fetch_via_calcxi(clean_url), timeout=25)
            calcxi_result = calcxi
        except asyncio.TimeoutError:
            pass
        except Exception:
            pass

    # Strategy 2: Direct GraphQL (free, best with proxy, but often works
    # without one and can fill exact likes/comments/caption for Reels).
    try:
        result = await asyncio.wait_for(
            asyncio.to_thread(_fetch_via_direct_graphql, clean_url),
            timeout=20,
        )
        merged = _merge_metrics(result, calcxi_result)
        return _with_browser(merged)
    except asyncio.TimeoutError:
        pass
    except Exception:
        pass

    if browser_result is not None:
        return _with_browser(_merge_metrics(browser_result, calcxi_result))
    if calcxi_result is not None and _complete_enough(calcxi_result):
        return calcxi_result

    # Do not launch the same browser twice inside Celery's 100-second limit.
    if is_reel and _instagram_storage_state_path().exists():
        if calcxi_result is not None:
            return calcxi_result
        raise ParserUnavailableError("Instagram did not expose metrics for the requested Reel")

    # Strategy 3: Public page scraping (fallback)
    try:
        public_result = await asyncio.wait_for(
            asyncio.to_thread(_fetch_public_sync, clean_url),
            timeout=_INSTAGRAM_TIMEOUT,
        )
        return _with_browser(_merge_metrics(public_result, calcxi_result))
    except asyncio.TimeoutError:
        raise ParserUnavailableError(f"Instagram public fetch timed out ({_INSTAGRAM_TIMEOUT}s): {url}")
    except ParserNotFoundError:
        raise
    except ParserUnavailableError:
        pass

    if calcxi_result:
        return calcxi_result

    raise ParserUnavailableError(
        "Instagram did not expose metrics through direct access or public fallbacks. "
        "If the host network cannot reach Instagram reliably, configure NON_RU_PROXY or connect an external VPN/proxy client."
    )
