"""Run one of the render scripts in a child process.

For work that may run away on a user's data (letter_pdf.py, pdf_preview.py).
The script sets its own CPU and memory limits; the wall-clock limit is here.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path


async def _stop(proc: asyncio.subprocess.Process) -> None:
    if proc.returncode is None:
        try:
            proc.kill()
        except ProcessLookupError:
            pass
    await proc.wait()


async def run_child(script: Path, payload: bytes, *, timeout: float) -> tuple[int, bytes, bytes]:
    """Feed `payload` to `script` and return its exit code, stdout and stderr.

    Raises `TimeoutError` after `timeout` seconds. The child is gone when this
    returns or raises.
    """
    # env={}: the child has neither the database URL nor any key. -I: it
    # ignores the user site and the working directory too.
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-I",
        str(script),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env={},
    )
    try:
        stdout, stderr = await asyncio.wait_for(proc.communicate(payload), timeout=timeout)
    except BaseException:
        # A timeout, or a cancelled request: never leave the child running.
        await _stop(proc)
        raise
    return await proc.wait(), stdout, stderr
