"""Index the active imported ECOCROP profiles with local CPU embeddings."""

import asyncio

from app.crops.repository import get_active_profiles
from app.crops.search import index_active_crop_profiles
from app.db import Database, database_url_from_env


async def main() -> None:
    database = Database(database_url_from_env(), connection_timeout=30)
    try:
        await database.migrate()
        pool = await database.pool()
        profiles = await get_active_profiles(pool)
        if not profiles:
            raise RuntimeError("No active crop profiles; run python -m scripts.import_crops first")
        changed = await index_active_crop_profiles(pool)
        async with pool.acquire() as connection:
            total = await connection.fetchval("SELECT count(*) FROM crop_search_chunks")
        print(f"Indexed {changed} changed fragments; {total} stored for {len(profiles)} active crops")
    finally:
        await database.close()


if __name__ == "__main__":
    asyncio.run(main())
