import json
from uuid import uuid4

import pytest
from sqlalchemy import delete

from app.db import SessionLocal, init_db
from app.models import ManagedRole, XAccount
from app.services.role_region import backfill_managed_role_regions, normalize_role_region
from app.worker.tasks import _enrich_post_role_params


def test_role_region_aliases_are_normalized() -> None:
    assert normalize_role_region("", "us") == "US"
    assert normalize_role_region("Japan") == "JP"
    assert normalize_role_region("unknown") == ""


@pytest.mark.asyncio
async def test_post_role_snapshot_uses_account_metadata_region(tmp_path, monkeypatch) -> None:
    await init_db()
    async with SessionLocal() as session:
        account = XAccount(
            username=f"region_{uuid4().hex[:8]}",
            metadata_json={"region": "us"},
        )
        session.add(account)
        await session.flush()
        role = ManagedRole(
            role_id=f"region-role-{uuid4()}",
            name="Region role",
            profile_id=f"region-profile-{uuid4()}",
            account_id=account.id,
            region="",
        )
        session.add(role)
        await session.commit()
        monkeypatch.setattr("app.worker.tasks.settings.web_runtime_root", str(tmp_path))

        params = await _enrich_post_role_params(
            "x.post.publish",
            {"role_id": role.id, "request_id": "region-task"},
        )

        payload = json.loads(
            (tmp_path / "tasks" / "region-task" / "roles.json").read_text(encoding="utf-8")
        )
        assert params["role_id"] == role.role_id
        assert payload["roles"][0]["region"] == "US"
        await session.refresh(role)
        assert role.region == "US"

        await session.execute(delete(ManagedRole).where(ManagedRole.id == role.id))
        await session.execute(delete(XAccount).where(XAccount.id == account.id))
        await session.commit()


@pytest.mark.asyncio
async def test_region_backfill_updates_existing_roles() -> None:
    await init_db()
    async with SessionLocal() as session:
        account = XAccount(
            username=f"region_backfill_{uuid4().hex[:8]}",
            metadata_json={"region": "日本"},
        )
        session.add(account)
        await session.flush()
        role = ManagedRole(
            role_id=f"region-backfill-role-{uuid4()}",
            name="Region backfill role",
            profile_id=f"region-backfill-profile-{uuid4()}",
            account_id=account.id,
            region="",
        )
        session.add(role)
        await session.commit()

        updated = await backfill_managed_role_regions(session)
        await session.commit()

        assert updated == 1
        assert role.region == "JP"

        await session.execute(delete(ManagedRole).where(ManagedRole.id == role.id))
        await session.execute(delete(XAccount).where(XAccount.id == account.id))
        await session.commit()
