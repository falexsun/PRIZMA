import time

import redis

from app.core.config import settings


def wait_for_vk_slot() -> None:
    """One atomic rate limit for discovery and metric workers sharing a VK token."""
    deadline = time.monotonic() + 15
    with redis.from_url(settings.redis_url) as client:
        while time.monotonic() < deadline:
            if client.set("vk:request:slot", "1", nx=True, px=400):
                return
            time.sleep(0.05)
    raise TimeoutError("VK request queue is busy; retry later")
