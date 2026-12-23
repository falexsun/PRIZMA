from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app.db.base import Base
from app.models import FetchJob, Link, Message, Subscription, SubscriptionPost, User
from app.models.enums import Platform, Tone, UserRole
from app.parsers.base import Metrics
from app.parsers.source_discovery import DiscoveredPost
from app.workers import tasks


@pytest.fixture
def monitoring_db(monkeypatch):
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    factory = sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(tasks, "SyncSessionLocal", factory)
    monkeypatch.setattr(tasks.config_service, "refresh_settings_sync", lambda session: None)
    with factory() as db:
        user = User(login="admin", password_hash="unused", org_name="Test", department="Test", role=UserRole.admin)
        db.add(user)
        db.commit()
    yield factory
    engine.dispose()


def seed_source(db, number=1, **kwargs):
    message = Message(user_id=1, department="Test", title="Test", tone=Tone.neutral, content_format="social_post")
    db.add(message)
    db.flush()
    sub = Subscription(user_id=1, message_id=message.id, platform=Platform.vk,
                       source_id=str(number), source_url=f"https://vk.com/club{number}",
                       name="Test", screen_name="Test", **kwargs)
    db.add(sub)
    db.flush()
    return sub


def test_scheduler_limits_batches_and_does_not_enqueue_twice(monitoring_db, monkeypatch):
    with monitoring_db() as db:
        for n in range(105):
            seed_source(db, n + 1)
        db.commit()
    enqueue = Mock()
    monkeypatch.setattr(tasks.check_subscription_posts, "apply_async", enqueue)
    assert tasks.check_all_subscriptions.run() == 100
    assert tasks.check_all_subscriptions.run() == 5
    assert tasks.check_all_subscriptions.run() == 0
    ids = [call.kwargs["args"][0] for call in enqueue.call_args_list]
    assert len(set(ids)) == 105


def test_initial_scan_tracks_recent_posts_and_records_next_check(monitoring_db, monkeypatch):
    with monitoring_db() as db:
        sub = seed_source(db)
        sub_id = sub.id
        db.commit()
    monkeypatch.setattr(tasks, "discover_posts", lambda *a, **k: [DiscoveredPost("-1_1", "https://vk.com/wall-1_1", (datetime.now(timezone.utc) - timedelta(hours=2)).timestamp())])
    result = tasks._check_subscription_posts(SimpleNamespace(), sub_id)
    assert result["new_posts"] == 1
    with monitoring_db() as db:
        sub = db.get(Subscription, sub_id)
        assert sub.last_checked_at is not None and sub.next_check_at > sub.last_checked_at
        assert db.scalar(select(SubscriptionPost)).link_id is not None


def test_failed_scan_preserves_post_cursor(monitoring_db, monkeypatch):
    old = datetime.now(timezone.utc) - timedelta(hours=2)
    with monitoring_db() as db:
        sub = seed_source(db, last_checked_at=old)
        sub_id = sub.id
        db.commit()
    def fail(*args, **kwargs):
        raise RuntimeError("VK access denied")
    def retry(**kwargs):
        raise RuntimeError("retry scheduled")
    monkeypatch.setattr(tasks, "discover_posts", fail)
    with pytest.raises(RuntimeError, match="retry scheduled"):
        tasks._check_subscription_posts(SimpleNamespace(retry=retry), sub_id)
    with monitoring_db() as db:
        sub = db.get(Subscription, sub_id)
        assert sub.last_checked_at.replace(tzinfo=timezone.utc) == old
        assert sub.last_error == "VK access denied"


def test_subscription_metrics_continue_updating(monitoring_db, monkeypatch):
    with monitoring_db() as db:
        sub = seed_source(db)
        link = Link(message_id=sub.message_id, platform=Platform.vk, url_raw="https://vk.com/wall-1_1", url_normalized="https://vk.com/wall-1_1")
        db.add(link)
        db.flush()
        db.add(SubscriptionPost(subscription_id=sub.id, link_id=link.id, post_external_id="-1_1", post_created_at=datetime.now(timezone.utc) - timedelta(hours=1)))
        job = FetchJob(link_id=link.id)
        db.add(job)
        db.commit()
        job_id = job.id
    async def metrics(url):
        return Metrics(likes=5, views=100)
    monkeypatch.setattr(tasks, "get_parser", lambda platform: metrics)
    monkeypatch.setattr(tasks, "publish_message_update", lambda *args: None)
    tasks.fetch_link_metrics.run(job_id)
    with monitoring_db() as db:
        job = db.get(FetchJob, job_id)
        assert job.status.value == "pending"
        assert job.next_run_at > datetime.now(timezone.utc).replace(tzinfo=None)
