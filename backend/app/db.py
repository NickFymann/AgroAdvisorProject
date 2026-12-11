"""PostgreSQL connection and ordered, repeatable schema migrations."""

import asyncio
import os
import sys
from pathlib import Path
from urllib.parse import quote

import asyncpg


def database_url_from_env() -> str:
    """Build a safe DSN from individual credentials, unless one is supplied."""
    if value := os.getenv("DATABASE_URL"):
        return value
    host = os.getenv("DB_HOST", "db")
    port = os.getenv("DB_PORT", "5432")
    user = quote(os.getenv("DB_USER", "agronom"), safe="")
    password = quote(os.getenv("DB_PASSWORD", "local-dev-only"), safe="")
    name = quote(os.getenv("DB_NAME", "agronom"), safe="")
    return f"postgresql://{user}:{password}@{host}:{port}/{name}"


class Database:
    def __init__(self, database_url: str, connection_timeout: float = 2.0):
        self.database_url = database_url
        self.connection_timeout = connection_timeout
        self._pool: asyncpg.Pool | None = None
        self._pool_lock = asyncio.Lock()

    async def pool(self) -> asyncpg.Pool:
        if self._pool is None:
            async with self._pool_lock:
                if self._pool is None:
                    self._pool = await asyncpg.create_pool(
                        dsn=self.database_url,
                        min_size=1,
                        max_size=5,
                        timeout=self.connection_timeout,
                        command_timeout=self.connection_timeout,
                    )
        return self._pool

    async def vector_is_ready(self) -> bool:
        pool = await self.pool()
        async with pool.acquire(timeout=self.connection_timeout) as connection:
            return bool(
                await connection.fetchval(
                    "SELECT EXISTS (SELECT 1 FROM pg_extension WHERE extname = 'vector')"
                )
            )

    async def migrate(self) -> None:
        migrations_dir = Path(__file__).resolve().parents[1] / "migrations"
        pool = await self.pool()
        async with pool.acquire(timeout=self.connection_timeout) as connection:
            async with connection.transaction():
                for migration in sorted(migrations_dir.glob("*.sql")):
                    await connection.execute(migration.read_text(encoding="utf-8"))
                # The checked snapshot only fills missing rows. Existing database
                # values, including deliberate local edits, remain authoritative.
                from app.economics_seed import import_snapshot

                await import_snapshot(connection)

    async def close(self) -> None:
        if self._pool is not None:
            await self._pool.close()
            self._pool = None


async def _run_migration() -> None:
    database = Database(database_url_from_env(), connection_timeout=10)
    try:
        await database.migrate()
    finally:
        await database.close()


if __name__ == "__main__":
    if sys.argv[1:] != ["migrate"]:
        raise SystemExit("Usage: python -m app.db migrate")
    asyncio.run(_run_migration())
