import re
from urllib.parse import urlparse


COUNT_ALIASES = {
    "likes": ("like_count", "likes_count"),
    "comments": ("comment_count", "comments_count"),
    "views": ("play_count", "ig_play_count", "video_play_count", "video_view_count", "view_count", "views_count"),
    "shares": ("reshare_count", "share_count", "shares_count"),
    "saves": ("save_count", "saved_count", "saves_count"),
}


def instagram_shortcode(url: str) -> str:
    match = re.search(r"/(?:reels?|p|tv)/([A-Za-z0-9_-]+)(?:/|$)", urlparse(url).path)
    if not match:
        raise ValueError("Instagram post shortcode is missing")
    return match.group(1)


def media_id_from_shortcode(shortcode: str) -> str:
    alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
    value = 0
    for char in shortcode:
        value = value * 64 + alphabet.index(char)
    return str(value)


def walk_json(obj):
    if isinstance(obj, dict):
        yield obj
        for value in obj.values():
            yield from walk_json(value)
    elif isinstance(obj, list):
        for value in obj:
            yield from walk_json(value)


def is_target_media(obj: dict, shortcode: str) -> bool:
    code = obj.get("code") or obj.get("shortcode")
    if code is not None:
        return code == shortcode
    media_id = media_id_from_shortcode(shortcode)
    return any(str(obj.get(key, "")).split("_")[0] == media_id for key in ("pk", "id", "media_id"))


def extract_target_metrics(payload, shortcode: str) -> dict[str, int]:
    candidates = []
    for obj in walk_json(payload):
        if not is_target_media(obj, shortcode):
            continue
        counters = {}
        for field, aliases in COUNT_ALIASES.items():
            for alias in aliases:
                value = obj.get(alias)
                if isinstance(value, bool):
                    continue
                if (isinstance(value, int) and value >= 0) or (isinstance(value, str) and value.isdigit()):
                    counters[field] = int(value)
                    break
        for field, edges in {
            "likes": ("edge_media_preview_like", "edge_liked_by"),
            "comments": ("edge_media_to_parent_comment", "edge_media_to_comment"),
        }.items():
            for key in edges:
                edge = obj.get(key)
                value = edge.get("count") if isinstance(edge, dict) else None
                if field not in counters and isinstance(value, int) and not isinstance(value, bool) and value >= 0:
                    counters[field] = value
        candidates.append(counters)
    result = {}
    for counters in sorted(candidates, key=len, reverse=True):
        for field, value in counters.items():
            result.setdefault(field, value)
    return result
