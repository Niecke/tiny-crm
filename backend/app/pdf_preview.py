"""The preview of a PDF: its first page as JPEG, rendered in a child process.

An uploaded PDF may hold a huge page, a huge image or a decompression bomb, so
pymupdf reads it in `pdf_preview_child.py`, with an empty environment, a CPU and
memory limit and a wall-clock limit, one at a time per API process. A PDF that
cannot be rendered within these limits has no preview.
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path

from fastapi import UploadFile

from app.child_process import run_child

logger = logging.getLogger(__name__)

CHILD_SCRIPT = Path(__file__).resolve().parent / "pdf_preview_child.py"
RENDER_TIMEOUT_SECONDS = 10.0
# How long an upload waits for its turn before it is stored without a preview.
QUEUE_TIMEOUT_SECONDS = 15.0

# Its own slot, apart from the letters'. Created on first use, inside the loop.
_render_slot: asyncio.Semaphore | None = None


def _slot() -> asyncio.Semaphore:
    global _render_slot
    if _render_slot is None:
        _render_slot = asyncio.Semaphore(1)
    return _render_slot


async def render_preview(source: bytes | UploadFile) -> bytes | None:
    """First page of the PDF as JPEG, or None if it could not be rendered.

    The reason is logged, never the title or the content of the document.
    """
    slot = _slot()
    try:
        async with asyncio.timeout(QUEUE_TIMEOUT_SECONDS):
            await slot.acquire()
    except TimeoutError:
        logger.error("PDF preview skipped: no turn within %ss", QUEUE_TIMEOUT_SECONDS)
        return None
    try:
        # Read only now: waiting uploads must not each hold their file in memory.
        if isinstance(source, bytes):
            data = source
        else:
            await source.seek(0)
            data = await source.read()
        try:
            returncode, stdout, stderr = await run_child(
                CHILD_SCRIPT, data, timeout=RENDER_TIMEOUT_SECONDS
            )
        except TimeoutError:
            logger.error("PDF preview timed out after %ss", RENDER_TIMEOUT_SECONDS)
            return None
        except OSError as error:
            logger.error("PDF preview child did not run: %s", error)
            return None
    finally:
        slot.release()
    if returncode != 0 or not stdout.startswith(b"\xff\xd8"):
        lines = stderr.decode("utf-8", "replace").strip().splitlines()
        logger.error(
            "PDF preview failed: exit code %s, stderr %r",
            returncode,
            lines[-1][:300] if lines else "",
        )
        return None
    return stdout
