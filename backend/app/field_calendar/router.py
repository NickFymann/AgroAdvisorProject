"""Authenticated field and planting calendar endpoints."""

from typing import Annotated
from uuid import UUID

import asyncpg
from fastapi import APIRouter, Depends, Request

from app.auth import AuthUser, current_user, require_csrf
from app.field_calendar import store


router = APIRouter(prefix="/api", tags=["field calendar"])


async def _pool(request: Request) -> asyncpg.Pool:
    return await request.app.state.database.pool()


ReadUser = Annotated[AuthUser, Depends(current_user)]
WriteUser = Annotated[AuthUser, Depends(require_csrf)]
Pool = Annotated[asyncpg.Pool, Depends(_pool)]


@router.get("/fields")
async def list_fields(user: ReadUser, pool: Pool) -> list[store.Field]:
    return await store.list_fields(pool, user.id)


@router.post("/fields", status_code=201)
async def create_field(payload: store.FieldCreate, user: WriteUser, pool: Pool) -> store.Field:
    return await store.create_field(pool, user.id, payload)


@router.patch("/fields/{field_id}")
async def rename_field(
    field_id: UUID, payload: store.FieldRename, user: WriteUser, pool: Pool,
) -> store.Field:
    return await store.rename_field(pool, user.id, field_id, payload)


@router.post("/fields/{field_id}/plantings", status_code=201)
async def create_planting(
    field_id: UUID, payload: store.PlantingCreate, user: WriteUser, pool: Pool,
) -> store.Planting:
    return await store.create_planting(pool, user.id, field_id, payload)


@router.get("/plantings/{planting_id}")
async def get_planting(planting_id: UUID, user: ReadUser, pool: Pool) -> store.PlantingDetail:
    return await store.get_planting(pool, user.id, planting_id)


@router.patch("/plantings/{planting_id}")
async def update_planting(
    planting_id: UUID, payload: store.PlantingUpdate, user: WriteUser, pool: Pool,
) -> store.Planting:
    return await store.update_planting(pool, user.id, planting_id, payload)


@router.post("/plantings/{planting_id}/tasks", status_code=201)
async def create_task(
    planting_id: UUID, payload: store.TaskCreate, user: WriteUser, pool: Pool,
) -> store.Task:
    return await store.create_task(pool, user.id, planting_id, payload)


@router.patch("/plantings/{planting_id}/tasks/{task_id}")
async def update_task(
    planting_id: UUID, task_id: UUID, payload: store.TaskUpdate, user: WriteUser, pool: Pool,
) -> store.Task:
    return await store.update_task(pool, user.id, planting_id, task_id, payload)


@router.post("/plantings/{planting_id}/notes", status_code=201)
async def create_note(
    planting_id: UUID, payload: store.NoteCreate, user: WriteUser, pool: Pool,
) -> store.Note:
    return await store.create_note(pool, user.id, planting_id, payload)
