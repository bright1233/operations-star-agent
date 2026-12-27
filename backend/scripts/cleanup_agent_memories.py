"""Mark expired Agent memories inactive.

Run this script from the backend directory with the project Conda
environment. Production deployments can invoke it from an hourly scheduler.
"""

import asyncio

from app.db import SessionLocal
from app.services.agent_memory import cleanup_expired_memories


async def main() -> None:
    async with SessionLocal() as session:
        count = await cleanup_expired_memories(session)
        await session.commit()
    print(f"expired_memories={count}")


if __name__ == "__main__":
    asyncio.run(main())
