from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from dsystem.exceptions import NotFoundException


async def require_own_file(db: AsyncSession, model: Any, org_id: UUID, file_id: UUID | None) -> None:
    """``404 file.not_found`` unless the file was uploaded in this organization.

    A record's ``*_file_id`` comes back as a signed URL, so an id taken as sent would open another organization's file.
    """
    if file_id is None:
        return
    found = await db.scalar(select(model.id).where(model.id == file_id, model.organization_id == org_id))
    if found is None:
        raise NotFoundException(code="file.not_found", key="file.not_found", message="File not found")
