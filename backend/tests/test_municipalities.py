import io
from datetime import datetime, timedelta, timezone

import openpyxl
import pytest
from sqlalchemy import func, select

from app.api.municipalities import group_sources, group_statistics
from app.models import Link, LinkMetrics, MonitoringGroup, Subscription, SubscriptionPost, User, monitoring_group_sources
from app.models.enums import Platform, UserRole
from app.services.municipality_import import import_municipalities, parse_municipal_workbook


def workbook(rows):
    w = openpyxl.Workbook()
    s = w.active
    s.append(["Муниципальное образование", "Учреждение", "Ссылка", "Просмотры"])
    for row in rows:
        s.append(row)
    out = io.BytesIO()
    w.save(out)
    return out.getvalue()


async def admin(db):
    user = User(login="admin-test", password_hash="unused", org_name="Test", department="Test", role=UserRole.admin)
    db.add(user)
    await db.flush()
    return user


@pytest.mark.asyncio
async def test_import_deduplicates_monitors_but_preserves_all_memberships(db_session):
    user = await admin(db_session)
    content = workbook([
        ["Первый МО", "Школа", "https://vk.com/club123", "#REF!"],
        ["Первый МО", "Школа", "https://vk.com/public123?from=x"],
        ["Министерство образования", "Школа", "https://vk.com/club123"],
        ["Второй ГО", "Библиотека", "https://vk.com/club456"],
    ])
    preview = await import_municipalities(db_session, user, content, 120, True)
    assert preview["unique_sources"] == 2
    assert preview["municipalities"] == 2
    assert preview["duplicates"] == 1
    assert await db_session.scalar(select(func.count()).select_from(Subscription)) == 0
    result = await import_municipalities(db_session, user, content, 120, False)
    await db_session.commit()
    assert result["created_sources"] == 2
    assert result["added_memberships"] == 3
    again = await import_municipalities(db_session, user, content, 120, False)
    assert (again["created_sources"], again["created_groups"], again["added_memberships"]) == (0, 0, 0)
    assert await db_session.scalar(select(func.count()).select_from(monitoring_group_sources)) == 3


@pytest.mark.asyncio
async def test_invalid_workbook_rows_do_not_partially_import(db_session):
    user = await admin(db_session)
    content = workbook([["Первый МО", "Школа", "https://vk.com/club123"], ["Второй МО", "Ошибка", "https://example.com/"]])
    result = await import_municipalities(db_session, user, content, 120, False)
    assert result["errors"][0]["row"] == 3
    assert await db_session.scalar(select(func.count()).select_from(MonitoringGroup)) == 0


@pytest.mark.asyncio
async def test_ranking_uses_latest_metrics_post_period_and_shared_memberships(db_session):
    user = await admin(db_session)
    content = workbook([["Первый МО", "Школа", "https://vk.com/club123"],
                        ["Министерство образования", "Школа", "https://vk.com/club123"],
                        ["Второй ГО", "Библиотека", "https://vk.com/club456"]])
    await import_municipalities(db_session, user, content, 120, False)
    sub = await db_session.scalar(select(Subscription).where(Subscription.source_id == "123"))
    link = Link(message_id=sub.message_id, platform=Platform.vk, url_raw="https://vk.com/wall-123_1", url_normalized="https://vk.com/wall-123_1")
    db_session.add(link)
    await db_session.flush()
    now = datetime.now(timezone.utc)
    db_session.add(SubscriptionPost(subscription_id=sub.id, link_id=link.id, post_external_id="-123_1", post_created_at=now - timedelta(days=10)))
    db_session.add_all([LinkMetrics(link_id=link.id, si=100, views=1000, fetched_at=now - timedelta(hours=1)),
                        LinkMetrics(link_id=link.id, si=7, likes=5, comments=2, views=80, fetched_at=now)])
    await db_session.flush()
    rows = await group_statistics(db_session, user, "30", "municipalities")
    assert len(rows) == 2
    assert (rows[0]["name"], rows[0]["si"], rows[0]["views"], rows[0]["rank"]) == ("Первый МО", 7, 80, 1)
    assert rows[1]["rank"] is None
    assert all(r["posts_count"] == 0 for r in await group_statistics(db_session, user, "7", "municipalities"))
    departments = await group_statistics(db_session, user, "30", "departments")
    assert departments[0]["si"] == 7
    assert departments[0]["sources_count"] == 1
    other = User(login="other", password_hash="unused", org_name="Other", department="Other", role=UserRole.org_user)
    db_session.add(other)
    await db_session.flush()
    assert await group_statistics(db_session, other, "30", "all") == []


def test_hyperlinks_are_read_without_importing_broken_metrics():
    w = openpyxl.Workbook()
    s = w.active
    s.append(["Муниципальное образование", "Учреждение", "Ссылка", "Просмотры"])
    s.append(["Первый МО", "Школа", "Открыть", "#REF!"])
    s["C2"].hyperlink = "https://vk.com/club123,"
    out = io.BytesIO()
    w.save(out)
    rows, errors = parse_municipal_workbook(out.getvalue())
    assert not errors and rows[0].source_id == "123"
