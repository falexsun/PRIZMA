import io
from datetime import datetime, timedelta, timezone

import openpyxl
from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile
from fastapi.responses import StreamingResponse
from sqlalchemy import case, distinct, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import get_current_user, require_admin
from app.db.session import get_db
from app.models import LinkMetrics, MonitoringGroup, Subscription, SubscriptionPost, User, monitoring_group_sources
from app.services.municipality_import import import_municipalities

router = APIRouter(prefix="/municipalities", tags=["municipalities"], dependencies=[Depends(get_current_user)])
PERIODS = {"7": 7, "30": 30, "90": 90, "all": None}
METRIC_FIELDS = ("likes", "reposts", "comments", "saves", "views", "si")


def _latest_metrics(posts):
    return (select(LinkMetrics.link_id, *(getattr(LinkMetrics, field) for field in METRIC_FIELDS),
                   func.row_number().over(partition_by=LinkMetrics.link_id,
                       order_by=(LinkMetrics.fetched_at.desc(), LinkMetrics.id.desc())).label("rn"))
            .where(LinkMetrics.link_id.in_(select(posts.c.link_id))).subquery())


def _rank_by_si(rows: list[dict]) -> list[dict]:
    rows.sort(key=lambda r: (not bool(r["posts_with_metrics"]), -r["si"], -r["views"], r["name"], r["id"]))
    rank = 0
    for row in rows:
        if row["posts_with_metrics"]:
            rank += 1
            row["rank"] = rank
        else:
            row["rank"] = None
    return rows


async def group_statistics(db: AsyncSession, user: User, period: str = "30", scope: str = "municipalities") -> list[dict]:
    query = select(MonitoringGroup)
    if user.role.value != "admin":
        query = query.where(MonitoringGroup.user_id == user.id)
    if scope != "all":
        query = query.where(MonitoringGroup.is_municipality == (scope == "municipalities"))
    groups = (await db.scalars(query.order_by(MonitoringGroup.name))).all()
    if not groups:
        return []
    ids = [g.id for g in groups]
    membership = monitoring_group_sources
    counts = (await db.execute(
        select(membership.c.group_id, func.count().label("sources"),
               func.sum(case((Subscription.last_checked_at.is_not(None), 1), else_=0)).label("checked"),
               func.sum(case((Subscription.last_error.is_not(None), 1), else_=0)).label("errors"))
        .join(Subscription, Subscription.id == membership.c.subscription_id)
        .where(membership.c.group_id.in_(ids)).group_by(membership.c.group_id)
    )).all()
    source_counts = {r.group_id: r for r in counts}
    posts_query = (select(membership.c.group_id, SubscriptionPost.link_id)
                   .join(SubscriptionPost, SubscriptionPost.subscription_id == membership.c.subscription_id)
                   .where(membership.c.group_id.in_(ids), SubscriptionPost.link_id.is_not(None)))
    days = PERIODS[period]
    if days:
        posts_query = posts_query.where(SubscriptionPost.post_created_at >= datetime.now(timezone.utc) - timedelta(days=days))
    posts = posts_query.distinct().subquery()
    latest = _latest_metrics(posts)
    metric_fields = METRIC_FIELDS
    stats = (await db.execute(
        select(posts.c.group_id, func.count().label("posts_count"),
               func.count(latest.c.link_id).label("posts_with_metrics"),
               *(func.coalesce(func.sum(latest.c[field]), 0).label(field) for field in metric_fields))
        .outerjoin(latest, (latest.c.link_id == posts.c.link_id) & (latest.c.rn == 1))
        .group_by(posts.c.group_id)
    )).mappings().all()
    totals = {r["group_id"]: r for r in stats}
    results = []
    for group in groups:
        count = source_counts.get(group.id)
        total = totals.get(group.id, {})
        measured = total.get("posts_with_metrics", 0)
        results.append({"id": group.id, "name": group.name, "is_municipality": group.is_municipality,
                        "sources_count": count.sources if count else 0,
                        "checked_sources": count.checked if count else 0,
                        "error_sources": count.errors if count else 0,
                        "posts_count": total.get("posts_count", 0), "posts_with_metrics": measured,
                        **{field: total.get(field, 0) for field in metric_fields},
                        "average_si": round(total.get("si", 0) / measured, 2) if measured else 0})
    return _rank_by_si(results)


@router.post("/import")
async def import_workbook(file: UploadFile = File(...), dry_run: bool = True,
                          interval: int = Query(120, ge=30, le=1440),
                          user: User = Depends(require_admin), db: AsyncSession = Depends(get_db)):
    content = await file.read(20 * 1024 * 1024 + 1)
    if len(content) > 20 * 1024 * 1024:
        raise HTTPException(400, "Максимальный размер файла: 20 МБ")
    try:
        result = await import_municipalities(db, user, content, interval, dry_run)
        if not dry_run and not result["errors"]:
            await db.commit()
        return result
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.get("")
async def list_groups(period: str = Query("30", pattern="^(7|30|90|all)$"),
                      scope: str = Query("municipalities", pattern="^(municipalities|departments|all)$"),
                      user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    return await group_statistics(db, user, period, scope)


@router.get("/export")
async def export_groups(period: str = Query("30", pattern="^(7|30|90|all)$"),
                        scope: str = Query("municipalities", pattern="^(municipalities|departments|all)$"),
                        user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    rows = await group_statistics(db, user, period, scope)
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.title = "Рейтинг МО"
    sheet.append(["Место", "МО / ведомство", "Сообществ", "Проверено", "С ошибками", "Публикаций", "С метриками",
                  "Лайки", "Репосты", "Комментарии", "Сохранения", "Просмотры", "Si", "Средний Si"])
    keys = ("rank", "name", "sources_count", "checked_sources", "error_sources", "posts_count", "posts_with_metrics",
            "likes", "reposts", "comments", "saves", "views", "si", "average_si")
    for row in rows:
        sheet.append([row[key] for key in keys])
        sheet.cell(sheet.max_row, 2).data_type = "s"
    sheet.freeze_panes = "C2"
    sheet.auto_filter.ref = sheet.dimensions
    sheet.column_dimensions["B"].width = 55
    stream = io.BytesIO()
    workbook.save(stream)
    stream.seek(0)
    return StreamingResponse(stream, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                             headers={"Content-Disposition": f"attachment; filename=municipalities_{period}.xlsx"})


async def _owned_group(db: AsyncSession, user: User, group_id: int):
    group = await db.get(MonitoringGroup, group_id)
    if group is None or (user.role.value != "admin" and group.user_id != user.id):
        raise HTTPException(404, "Группа не найдена")
    return group


async def source_statistics(db: AsyncSession, user: User, group_id: int, period: str = "30") -> list[dict]:
    await _owned_group(db, user, group_id)
    sources = (await db.scalars(
        select(Subscription).join(monitoring_group_sources,
            monitoring_group_sources.c.subscription_id == Subscription.id)
        .where(monitoring_group_sources.c.group_id == group_id)
    )).all()
    if not sources:
        return []
    posts_query = (select(SubscriptionPost.subscription_id, SubscriptionPost.link_id)
                   .where(SubscriptionPost.subscription_id.in_([s.id for s in sources]),
                          SubscriptionPost.link_id.is_not(None)))
    days = PERIODS[period]
    if days:
        posts_query = posts_query.where(SubscriptionPost.post_created_at >= datetime.now(timezone.utc) - timedelta(days=days))
    posts = posts_query.distinct().subquery()
    latest = _latest_metrics(posts)
    stats = (await db.execute(
        select(posts.c.subscription_id, func.count().label("posts_count"),
               func.count(latest.c.link_id).label("posts_with_metrics"),
               *(func.coalesce(func.sum(latest.c[field]), 0).label(field) for field in METRIC_FIELDS))
        .outerjoin(latest, (latest.c.link_id == posts.c.link_id) & (latest.c.rn == 1))
        .group_by(posts.c.subscription_id)
    )).mappings().all()
    totals = {r["subscription_id"]: r for r in stats}
    rows = []
    for source in sources:
        total = totals.get(source.id, {})
        measured = total.get("posts_with_metrics", 0)
        rows.append({"id": source.id, "name": source.name, "source_url": source.source_url,
                     "is_active": source.is_active, "message_id": source.message_id,
                     "last_checked_at": source.last_checked_at, "next_check_at": source.next_check_at,
                     "last_error": source.last_error, "posts_count": total.get("posts_count", 0),
                     "posts_with_metrics": measured,
                     **{field: total.get(field, 0) for field in METRIC_FIELDS},
                     "average_si": round(total.get("si", 0) / measured, 2) if measured else 0})
    return _rank_by_si(rows)


@router.get("/{group_id}/sources")
async def group_sources(group_id: int, page: int = Query(1, ge=1),
                        search: str = "", period: str = Query("30", pattern="^(7|30|90|all)$"),
                        order: str = Query("name", pattern="^(name|rating)$"),
                        user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    rows = await source_statistics(db, user, group_id, period)
    if order == "name":
        rows.sort(key=lambda r: (r["name"], r["id"]))
    if search:
        rows = [r for r in rows if search.casefold() in r["name"].casefold()]
    return {"total": len(rows), "page": page, "items": rows[(page - 1) * 50:page * 50]}


@router.get("/{group_id}/sources/export")
async def export_sources(group_id: int, period: str = Query("30", pattern="^(7|30|90|all)$"),
                         search: str = "", user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    rows = await source_statistics(db, user, group_id, period)
    if search:
        rows = [r for r in rows if search.casefold() in r["name"].casefold()]
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.title = "Рейтинг сообществ"
    sheet.append(["Место", "Сообщество", "URL", "Публикаций", "С метриками", "Лайки", "Репосты",
                  "Комментарии", "Сохранения", "Просмотры", "Si", "Средний Si"])
    keys = ("rank", "name", "source_url", "posts_count", "posts_with_metrics", *METRIC_FIELDS, "average_si")
    for row in rows:
        sheet.append([row[key] for key in keys])
        sheet.cell(sheet.max_row, 2).data_type = "s"
        sheet.cell(sheet.max_row, 3).data_type = "s"
    sheet.freeze_panes = "C2"
    sheet.auto_filter.ref = sheet.dimensions
    sheet.column_dimensions["B"].width = 65
    sheet.column_dimensions["C"].width = 40
    stream = io.BytesIO()
    workbook.save(stream)
    stream.seek(0)
    return StreamingResponse(stream, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                             headers={"Content-Disposition": f"attachment; filename=group_{group_id}_rating_{period}.xlsx"})


@router.post("/{group_id}/check")
async def check_group(group_id: int, user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    await _owned_group(db, user, group_id)
    from sqlalchemy import update
    ids = select(monitoring_group_sources.c.subscription_id).where(monitoring_group_sources.c.group_id == group_id)
    await db.execute(update(Subscription).where(Subscription.id.in_(ids), Subscription.is_active.is_(True))
                     .values(next_check_at=datetime.now(timezone.utc)))
    await db.commit()
    return {"status": "scheduled"}
