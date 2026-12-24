"""Password hashing off the event loop (#245).

Argon2 is deliberately slow. Run on the loop, a burst of sign-ins holds up every
other request, long enough for pending Redis reads to time out. The pool has one
thread because each hash also takes 64 MiB of memory, and staging has no room
for two at once: the rest wait their turn.
"""

import asyncio
from concurrent.futures import ThreadPoolExecutor

from fastapi_users.password import PasswordHelperProtocol

_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="password-hash")


async def hash_password(helper: PasswordHelperProtocol, password: str) -> str:
    return await asyncio.get_running_loop().run_in_executor(_pool, helper.hash, password)


async def verify_password(
    helper: PasswordHelperProtocol, password: str, hashed: str
) -> tuple[bool, str | None]:
    """Whether it matches, and a new hash if the stored one is outdated."""
    return await asyncio.get_running_loop().run_in_executor(
        _pool, helper.verify_and_update, password, hashed
    )
