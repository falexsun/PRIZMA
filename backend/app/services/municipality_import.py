import io
import re
import zipfile
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse

import openpyxl
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Message, MonitoringGroup, Subscription, User, monitoring_group_sources
from app.models.enums import Platform, Tone


@dataclass(frozen=True)
class SourceRow:
    row: int
    group: str
    name: str
    source_id: str


def parse_municipal_workbook(content: bytes) -> tuple[list[SourceRow], list[dict]]:
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            if sum(item.file_size for item in archive.infolist()) > 100 * 1024 * 1024:
                raise ValueError("Слишком большой распакованный Excel-файл")
        workbook = openpyxl.load_workbook(io.BytesIO(content), data_only=True)
    except Exception as exc:
        raise ValueError("Не удалось прочитать Excel-файл XLSX") from exc
    rows, errors = [], []
    try:
        sheet = workbook.active
        if sheet.max_row > 30000:
            raise ValueError("В файле слишком много строк (максимум 30000)")
        if "муниципал" not in str(sheet.cell(1, 1).value).lower() or "ссыл" not in str(sheet.cell(1, 3).value).lower():
            raise ValueError("Ожидаются столбцы A: муниципальное образование, B: учреждение, C: ссылка")
        for number, cells in enumerate(sheet.iter_rows(min_row=2, max_col=3), 2):
            group, name = (" ".join(str(c.value or "").split()) for c in cells[:2])
            raw_url = cells[2].hyperlink.target if cells[2].hyperlink else cells[2].value
            if not any((group, name, raw_url)):
                continue
            parsed = urlparse(str(raw_url or "").strip().rstrip(",;"))
            match = re.fullmatch(r"/(?:club|public)(\d+)/?", parsed.path, re.I)
            if not group or len(group) > 255 or parsed.hostname not in {"vk.com", "www.vk.com", "vk.ru", "www.vk.ru", "m.vk.com"} or not match:
                errors.append({"row": number, "error": "Нужны название МО и ссылка VK вида club/public + числовой ID"})
                continue
            rows.append(SourceRow(number, group, (name or group)[:255], str(int(match.group(1)))))
    finally:
        workbook.close()
    return rows, errors


def is_municipality(name: str) -> bool:
    return bool(re.search(r"\b(?:МО|ГО|МР)\s*$", name, re.I))


async def import_municipalities(db: AsyncSession, user: User, content: bytes, interval: int, dry_run: bool) -> dict:
    rows, errors = parse_municipal_workbook(content)
    names = sorted({row.group for row in rows})
    sources = {row.source_id for row in rows}
    pairs = {(row.group, row.source_id) for row in rows}
    report = {
        "rows": len(rows), "unique_sources": len(sources), "groups": len(names),
        "municipalities": sum(is_municipality(name) for name in names),
        "duplicates": len(rows) - len(pairs), "shared_sources": len(pairs) - len(sources),
        "errors": errors, "created_sources": 0, "created_groups": 0, "added_memberships": 0,
        "dry_run": dry_run,
    }
    if dry_run or errors:
        return report
    now = datetime.now(timezone.utc)
    groups = {g.name: g for g in (await db.scalars(select(MonitoringGroup).where(MonitoringGroup.user_id == user.id))).all()}
    subscriptions = {s.source_id: s for s in (await db.scalars(select(Subscription).where(Subscription.platform == Platform.vk))).all()}
    # Avoid numeric VK aliases creating a second physical monitor.
    for sub in list(subscriptions.values()):
        alias = re.fullmatch(r"(?:club|public)(\d+)", sub.source_id, re.I)
        if alias:
            subscriptions.setdefault(str(int(alias.group(1))), sub)
    for name in names:
        if name not in groups:
            group = MonitoringGroup(user_id=user.id, name=name, is_municipality=is_municipality(name))
            db.add(group)
            groups[name] = group
            report["created_groups"] += 1
    await db.flush()
    members = set((await db.execute(select(monitoring_group_sources.c.group_id, monitoring_group_sources.c.subscription_id))).all())
    for index, row in enumerate(rows):
        sub = subscriptions.get(row.source_id)
        if sub is None:
            message = Message(user_id=user.id, department=user.department, tone=Tone.neutral,
                              title=f"VK: {row.name}"[:255], content_format="social_post")
            db.add(message)
            await db.flush()
            sub = Subscription(user_id=user.id, message_id=message.id, platform=Platform.vk,
                               source_url=f"https://vk.com/club{row.source_id}", source_id=row.source_id,
                               name=row.name, screen_name=f"club{row.source_id}", photo_url="",
                               check_interval_minutes=interval, backfill=False,
                               last_checked_at=None,
                               next_check_at=now + timedelta(seconds=index * 2))
            db.add(sub)
            await db.flush()
            subscriptions[row.source_id] = sub
            report["created_sources"] += 1
        pair = (groups[row.group].id, sub.id)
        if pair not in members:
            await db.execute(monitoring_group_sources.insert().values(group_id=pair[0], subscription_id=pair[1]))
            members.add(pair)
            report["added_memberships"] += 1
    return report
