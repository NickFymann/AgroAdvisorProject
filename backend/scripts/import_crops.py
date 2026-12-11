"""Import the checked ECOCROP and regional calendar snapshots into PostgreSQL."""

import asyncio

from app.crops.growth_windows import load_growth_windows
from app.crops.repository import (
    get_active_profiles,
    import_growth_windows,
    import_profiles,
    load_profiles,
)
from app.db import Database, database_url_from_env
from app.geo import PROJECT_ROOT


async def main() -> None:
    path = PROJECT_ROOT / "data" / "crops" / "ecocrop.yaml"
    profiles = load_profiles(path)
    windows = load_growth_windows()
    database = Database(database_url_from_env(), connection_timeout=10)
    try:
        await database.migrate()
        pool = await database.pool()
        async with pool.acquire() as connection:
            async with connection.transaction():
                await import_profiles(connection, profiles)
                await import_growth_windows(connection, windows)
        active_profiles = await get_active_profiles(pool)
        print(
            f"Imported {len(profiles)} crop profiles and {len(windows)} growth windows; "
            f"{len(active_profiles)} active profiles"
        )
    finally:
        await database.close()


if __name__ == "__main__":
    asyncio.run(main())
