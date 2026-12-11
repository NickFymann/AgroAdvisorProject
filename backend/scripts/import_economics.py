"""Update database economics baselines from the checked snapshot."""

import asyncio
import argparse

from app.db import Database, database_url_from_env
from app.economics_seed import import_snapshot


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--replace", action="store_true", help="replace complete rows")
    mode.add_argument(
        "--fill-missing-yields", action="store_true",
        help="fill only empty yields and retain existing prices and costs",
    )
    parser.add_argument("--crop-id", action="append", dest="crop_ids")
    args = parser.parse_args()
    database = Database(database_url_from_env(), connection_timeout=10)
    try:
        await database.migrate()
        pool = await database.pool()
        async with pool.acquire() as connection:
            async with connection.transaction():
                changed = await import_snapshot(
                    connection, overwrite=args.replace,
                    fill_missing_yields=args.fill_missing_yields,
                    crop_ids=set(args.crop_ids) if args.crop_ids else None,
                )
        action = "Filled missing yields in" if args.fill_missing_yields else "Replaced"
        print(f"{action} {changed} economic baselines from the checked snapshot")
    finally:
        await database.close()


if __name__ == "__main__":
    asyncio.run(main())
