from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import ManagedRole, XAccount

REGION_ALIASES = {
    "US": "US",
    "USA": "US",
    "UNITED STATES": "US",
    "AMERICA": "US",
    "美国": "US",
    "JP": "JP",
    "JPN": "JP",
    "JAPAN": "JP",
    "日本": "JP",
}


def normalize_role_region(*values: Any) -> str:
    for value in values:
        normalized = str(value or "").strip().upper()
        if normalized in REGION_ALIASES:
            return REGION_ALIASES[normalized]
    return ""


async def backfill_managed_role_regions(session: AsyncSession) -> int:
    roles = list((await session.scalars(select(ManagedRole))).all())
    account_ids = [role.account_id for role in roles if role.account_id]
    accounts = list(
        (await session.scalars(select(XAccount).where(XAccount.id.in_(account_ids)))).all()
    ) if account_ids else []
    by_id = {account.id: account for account in accounts}
    updated = 0
    for role in roles:
        account = by_id.get(role.account_id or "")
        account_metadata = account.metadata_json if account and isinstance(account.metadata_json, dict) else {}
        region = normalize_role_region(role.region, account_metadata.get("region"))
        if region and role.region != region:
            role.region = region
            updated += 1
    return updated
