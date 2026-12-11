"""Owner-scoped field calendar records in PostgreSQL."""

from __future__ import annotations

import re
from collections import defaultdict
from datetime import date, datetime
from typing import Annotated, Literal
from uuid import UUID

import asyncpg
from fastapi import HTTPException
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field as ModelField, StrictBool
from pydantic import StringConstraints, field_validator
from pydantic_core import PydanticCustomError

from app.geo import Point, is_in_region


Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, pattern=r"^[^\x00]+$")]
Name = Annotated[Text, StringConstraints(max_length=100)]
CropId = Annotated[Text, StringConstraints(max_length=128)]
Stage = Annotated[Text, StringConstraints(max_length=120)]
TaskTitle = Annotated[Text, StringConstraints(max_length=200)]
NoteText = Annotated[Text, StringConstraints(max_length=10000)]
_PLANTING_NOT_FOUND = "Посев не найден."
_FIELD_NOT_FOUND = "Поле не найдено."


def _iso_date(value: object) -> date:
    if type(value) is date:
        return value
    if isinstance(value, str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        try:
            return date.fromisoformat(value)
        except ValueError:
            pass
    raise PydanticCustomError("calendar_date", "Укажите существующую дату в формате ГГГГ-ММ-ДД.")


IsoDate = Annotated[date, BeforeValidator(_iso_date)]


class CalendarInput(BaseModel):
    model_config = ConfigDict(extra="forbid")


class FieldCreate(CalendarInput):
    point: Point
    name: Name | None = None

    @field_validator("point")
    @classmethod
    def in_region(cls, point: Point) -> Point:
        if not is_in_region(point):
            raise PydanticCustomError(
                "outside_region", "Точка вне Ростовской области. Выберите участок внутри контура.",
            )
        return point


class FieldRename(CalendarInput):
    name: Name


class PlantingCreate(CalendarInput):
    crop_id: CropId
    harvest_year: int = ModelField(strict=True, ge=1, le=9999)


class PlantingUpdate(CalendarInput):
    planned_sowing_date: IsoDate | None = None
    sown_date: IsoDate | None = None
    stage: Stage | None = None
    finished: StrictBool = False


class TaskCreate(CalendarInput):
    title: TaskTitle
    due_date: IsoDate


class TaskUpdate(CalendarInput):
    completed: StrictBool


class NoteCreate(CalendarInput):
    text: NoteText


class Planting(BaseModel):
    id: UUID
    field_id: UUID
    crop_id: str
    crop_name: str
    crop_form: str | None
    harvest_year: int
    planned_sowing_date: date | None
    sown_date: date | None
    stage: str | None
    finished: bool


class Field(BaseModel):
    id: UUID
    name: str
    point: Point
    plantings: list[Planting]


class Task(BaseModel):
    id: UUID
    title: str
    due_date: date
    completed: bool


class Note(BaseModel):
    id: UUID
    text: str
    created_at: datetime


class Message(BaseModel):
    id: UUID
    role: Literal["user", "assistant"]
    text: str
    created_at: datetime


class PlantingDetail(BaseModel):
    field: Field
    planting: Planting
    tasks: list[Task]
    notes: list[Note]
    messages: list[Message]
    planned_weeks: list[date]


def _field(row: asyncpg.Record, plantings: list[Planting]) -> Field:
    return Field(
        id=row["id"], name=row["name"], point=Point(lat=row["lat"], lon=row["lon"]), plantings=plantings,
    )


def _required(row: asyncpg.Record | None, message: str) -> asyncpg.Record:
    if row is None:
        raise HTTPException(status_code=404, detail=message)
    return row


async def _field_plantings(connection: asyncpg.Connection, field_id: UUID) -> list[Planting]:
    rows = await connection.fetch(
        "SELECT * FROM calendar_plantings WHERE field_id = $1 ORDER BY created_at, id", field_id,
    )
    return [Planting.model_validate(dict(row)) for row in rows]


async def list_fields(pool: asyncpg.Pool, owner_id: UUID) -> list[Field]:
    async with pool.acquire() as connection:
        async with connection.transaction(isolation="repeatable_read", readonly=True):
            fields = await connection.fetch(
                "SELECT id, name, lat, lon FROM calendar_fields WHERE owner_id = $1 ORDER BY ordinal", owner_id,
            )
            rows = await connection.fetch(
                """
                SELECT p.* FROM calendar_plantings p JOIN calendar_fields f ON f.id = p.field_id
                WHERE f.owner_id = $1 ORDER BY p.created_at, p.id
                """, owner_id,
            )
    plantings: dict[UUID, list[Planting]] = defaultdict(list)
    for row in rows:
        plantings[row["field_id"]].append(Planting.model_validate(dict(row)))
    return [_field(row, plantings[row["id"]]) for row in fields]


async def create_field(pool: asyncpg.Pool, owner_id: UUID, payload: FieldCreate) -> Field:
    async with pool.acquire() as connection:
        async with connection.transaction():
            # Serialize number assignment for this account, including custom names.
            user = await connection.fetchrow("SELECT id FROM users WHERE id = $1 FOR NO KEY UPDATE", owner_id)
            _required(user, "Аккаунт не найден.")
            ordinal = await connection.fetchval(
                "SELECT coalesce(max(ordinal), 0) + 1 FROM calendar_fields WHERE owner_id = $1", owner_id,
            )
            row = await connection.fetchrow(
                """
                INSERT INTO calendar_fields (owner_id, ordinal, name, lat, lon)
                VALUES ($1, $2, $3, $4, $5) RETURNING id, name, lat, lon
                """, owner_id, ordinal, payload.name or f"Поле {ordinal}", payload.point.lat, payload.point.lon,
            )
    return _field(row, [])


async def rename_field(pool: asyncpg.Pool, owner_id: UUID, field_id: UUID, payload: FieldRename) -> Field:
    async with pool.acquire() as connection:
        async with connection.transaction():
            row = await connection.fetchrow(
                "UPDATE calendar_fields SET name = $3 WHERE owner_id = $1 AND id = $2 RETURNING id, name, lat, lon",
                owner_id, field_id, payload.name,
            )
            return _field(_required(row, _FIELD_NOT_FOUND), await _field_plantings(connection, field_id))


async def create_planting(
    pool: asyncpg.Pool, owner_id: UUID, field_id: UUID, payload: PlantingCreate,
) -> Planting:
    async with pool.acquire() as connection:
        async with connection.transaction():
            field = await connection.fetchrow(
                "SELECT id FROM calendar_fields WHERE owner_id = $1 AND id = $2 FOR KEY SHARE", owner_id, field_id,
            )
            _required(field, _FIELD_NOT_FOUND)
            row = await connection.fetchrow(
                """
                INSERT INTO calendar_plantings (field_id, crop_id, crop_name, crop_form, harvest_year)
                SELECT $1, id, name_ru, form, $3 FROM crop_profiles WHERE id = $2 AND active
                RETURNING *
                """, field_id, payload.crop_id, payload.harvest_year,
            )
    return Planting.model_validate(dict(_required(row, "Культура не найдена в каталоге.")))


async def get_planting(pool: asyncpg.Pool, owner_id: UUID, planting_id: UUID) -> PlantingDetail:
    async with pool.acquire() as connection:
        async with connection.transaction(isolation="repeatable_read", readonly=True):
            row = await connection.fetchrow(
                """
                SELECT f.id, f.name, f.lat, f.lon
                FROM calendar_fields f JOIN calendar_plantings p ON p.field_id = f.id
                WHERE f.owner_id = $1 AND p.id = $2
                """, owner_id, planting_id,
            )
            field_row = _required(row, _PLANTING_NOT_FOUND)
            field = _field(field_row, await _field_plantings(connection, field_row["id"]))
            tasks = await connection.fetch(
                "SELECT id, title, due_date, completed FROM calendar_tasks "
                "WHERE planting_id = $1 ORDER BY due_date, id", planting_id,
            )
            notes = await connection.fetch(
                "SELECT id, text, created_at FROM calendar_notes WHERE planting_id = $1 ORDER BY created_at, id",
                planting_id,
            )
            messages = await connection.fetch(
                "SELECT id, role, text, created_at FROM calendar_messages WHERE planting_id = $1 ORDER BY sequence",
                planting_id,
            )
            weeks = await connection.fetch(
                "SELECT week_start FROM calendar_week_plans WHERE planting_id = $1 ORDER BY week_start", planting_id,
            )
    return PlantingDetail(
        field=field,
        planting=next(planting for planting in field.plantings if planting.id == planting_id),
        tasks=[Task.model_validate(dict(row)) for row in tasks],
        notes=[Note.model_validate(dict(row)) for row in notes],
        messages=[Message.model_validate(dict(row)) for row in messages],
        planned_weeks=[row["week_start"] for row in weeks],
    )


async def update_planting(
    pool: asyncpg.Pool, owner_id: UUID, planting_id: UUID, payload: PlantingUpdate,
) -> Planting:
    provided = payload.model_fields_set
    row = await pool.fetchrow(
        """
        UPDATE calendar_plantings p SET
            planned_sowing_date = CASE WHEN $3::boolean THEN $4::date ELSE p.planned_sowing_date END,
            sown_date = CASE WHEN $5::boolean THEN $6::date ELSE p.sown_date END,
            stage = CASE WHEN $7::boolean THEN $8::text ELSE p.stage END,
            finished = CASE WHEN $9::boolean THEN $10::boolean ELSE p.finished END
        FROM calendar_fields f WHERE p.field_id = f.id AND f.owner_id = $1 AND p.id = $2
        RETURNING p.*
        """,
        owner_id, planting_id,
        "planned_sowing_date" in provided, payload.planned_sowing_date,
        "sown_date" in provided, payload.sown_date,
        "stage" in provided, payload.stage,
        "finished" in provided, payload.finished,
    )
    return Planting.model_validate(dict(_required(row, _PLANTING_NOT_FOUND)))


async def create_task(pool: asyncpg.Pool, owner_id: UUID, planting_id: UUID, payload: TaskCreate) -> Task:
    async with pool.acquire() as connection:
        async with connection.transaction():
            await _require_planting(connection, owner_id, planting_id, lock=True)
            generated_tasks = await connection.fetch(
                """
                SELECT id, title, due_date, completed FROM calendar_tasks
                WHERE planting_id = $1 AND due_date = $2 AND generated_for_week IS NOT NULL
                ORDER BY id
                """, planting_id, payload.due_date,
            )
            title = payload.title.casefold()
            for task in generated_tasks:
                if task["title"].casefold() == title:
                    return Task.model_validate(dict(task))
            row = await connection.fetchrow(
                """
                INSERT INTO calendar_tasks (planting_id, title, due_date) VALUES ($1, $2, $3)
                RETURNING id, title, due_date, completed
                """, planting_id, payload.title, payload.due_date,
            )
    return Task.model_validate(dict(row))


async def update_task(
    pool: asyncpg.Pool, owner_id: UUID, planting_id: UUID, task_id: UUID, payload: TaskUpdate,
) -> Task:
    row = await pool.fetchrow(
        """
        UPDATE calendar_tasks t SET completed = $4
        FROM calendar_plantings p JOIN calendar_fields f ON f.id = p.field_id
        WHERE f.owner_id = $1 AND p.id = $2 AND t.id = $3 AND t.planting_id = p.id
        RETURNING t.id, t.title, t.due_date, t.completed
        """, owner_id, planting_id, task_id, payload.completed,
    )
    return Task.model_validate(dict(_required(row, "Задача не найдена.")))


async def create_note(pool: asyncpg.Pool, owner_id: UUID, planting_id: UUID, payload: NoteCreate) -> Note:
    row = await pool.fetchrow(
        """
        INSERT INTO calendar_notes (planting_id, text)
        SELECT p.id, $3 FROM calendar_plantings p JOIN calendar_fields f ON f.id = p.field_id
        WHERE f.owner_id = $1 AND p.id = $2 RETURNING id, text, created_at
        """, owner_id, planting_id, payload.text,
    )
    return Note.model_validate(dict(_required(row, _PLANTING_NOT_FOUND)))


async def _require_planting(
    connection: asyncpg.Connection, owner_id: UUID, planting_id: UUID, *, lock: bool = False,
) -> None:
    query = """
        SELECT p.id FROM calendar_plantings p JOIN calendar_fields f ON f.id = p.field_id
        WHERE f.owner_id = $1 AND p.id = $2
    """
    if lock:
        query += " FOR NO KEY UPDATE OF p"
    _required(await connection.fetchrow(query, owner_id, planting_id), _PLANTING_NOT_FOUND)


async def save_exchange(
    pool: asyncpg.Pool, owner_id: UUID, planting_id: UUID, question: str, answer: str,
) -> list[Message]:
    async with pool.acquire() as connection:
        async with connection.transaction():
            await _require_planting(connection, owner_id, planting_id, lock=True)
            rows = await connection.fetch(
                """
                WITH exchange AS (
                    INSERT INTO calendar_messages (planting_id, role, text)
                    VALUES ($1, 'user', $2), ($1, 'assistant', $3)
                    RETURNING id, role, text, created_at, sequence
                )
                SELECT id, role, text, created_at FROM exchange ORDER BY sequence
                """, planting_id, question, answer,
            )
    return [Message.model_validate(dict(row)) for row in rows]


async def _week_plan(
    connection: asyncpg.Connection, planting_id: UUID, week_start: date,
) -> list[Task] | None:
    rows = await connection.fetch(
        """
        SELECT t.id, t.title, t.due_date, t.completed FROM calendar_week_plans w
        LEFT JOIN calendar_tasks t ON t.planting_id = w.planting_id AND t.generated_for_week = w.week_start
        WHERE w.planting_id = $1 AND w.week_start = $2 ORDER BY t.due_date, t.id
        """, planting_id, week_start,
    )
    if not rows:
        return None
    return [Task.model_validate(dict(row)) for row in rows if row["id"] is not None]


async def get_week_plan(
    pool: asyncpg.Pool, owner_id: UUID, planting_id: UUID, week_start: date,
) -> list[Task] | None:
    async with pool.acquire() as connection:
        async with connection.transaction(isolation="repeatable_read", readonly=True):
            await _require_planting(connection, owner_id, planting_id)
            return await _week_plan(connection, planting_id, week_start)


async def save_week_plan(
    pool: asyncpg.Pool, owner_id: UUID, planting_id: UUID, week_start: date, tasks: list[TaskCreate],
) -> list[Task]:
    async with pool.acquire() as connection:
        async with connection.transaction():
            await _require_planting(connection, owner_id, planting_id, lock=True)
            created = await connection.fetchval(
                """
                INSERT INTO calendar_week_plans (planting_id, week_start) VALUES ($1, $2)
                ON CONFLICT DO NOTHING RETURNING week_start
                """, planting_id, week_start,
            )
            if created is not None and tasks:
                # A manual task may have arrived after the planner read the calendar.
                manual_tasks = await connection.fetch(
                    """
                    SELECT title, due_date FROM calendar_tasks
                    WHERE planting_id = $1 AND due_date = ANY($2::date[]) AND generated_for_week IS NULL
                    """, planting_id, [task.due_date for task in tasks],
                )
                scheduled = {(task["title"].casefold(), task["due_date"]) for task in manual_tasks}
                await connection.executemany(
                    """
                    INSERT INTO calendar_tasks (planting_id, title, due_date, generated_for_week)
                    VALUES ($1, $2, $3, $4)
                    """,
                    [
                        (planting_id, task.title, task.due_date, week_start)
                        for task in tasks if (task.title.casefold(), task.due_date) not in scheduled
                    ],
                )
            return await _week_plan(connection, planting_id, week_start) or []
