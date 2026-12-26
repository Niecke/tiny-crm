"""The preview of an uploaded PDF and the child process that renders it.

Every PDF here is made in the test. A hostile one is only ever given to the
real child, which holds it within its limits: rendered in this process, a
regression would take the test machine down.
"""

import asyncio
import base64
import io
import struct
import zlib
from pathlib import Path

import pymupdf
import pytest
from fastapi import UploadFile

from app import pdf_preview
from app.pdf_preview import render_preview


@pytest.fixture(autouse=True)
def _fresh_render_slot(monkeypatch: pytest.MonkeyPatch) -> None:
    # A contended semaphore stays bound to its event loop; each test has its own.
    monkeypatch.setattr(pdf_preview, "_render_slot", None)


def make_pdf(width: float = 595, height: float = 842, **save: object) -> bytes:
    with pymupdf.open() as doc:
        doc.new_page(width=width, height=height).insert_text((10, 8), "Beispiel")
        pdf: bytes = doc.tobytes(**save)
        return pdf


def oversized_image_pdf(side: int) -> bytes:
    """A page with a tiny JPEG whose header says it is `side` pixels square."""
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 16, 16))
    pix.clear_with(40)
    small: bytes = pix.tobytes("jpeg")
    jpeg = bytearray(small)
    frame = max(jpeg.find(marker) for marker in (b"\xff\xc0", b"\xff\xc1", b"\xff\xc2"))
    assert frame > 0
    jpeg[frame + 5 : frame + 9] = struct.pack(">HH", side, side)
    return image_pdf(bytes(jpeg), side, "/DCTDecode")


# A plain grey 7000×7000 JPEG 2000 codestream, zlib-compressed: Pillow, which
# can write one, is not a dependency.
HUGE_JPX = base64.b64decode(
    "eNr77/8/kEGfAQikIyAYBtD4zOyMjBD0P4iBByjAyMDKwsLA+D+GQdjBwcMjABn9T2FQZWB0LkpNLElN"
    "UUiqVPAvSM3zCnB1VyhLLSrOzM9TMNIz1TP5P4GBC2Q2yyOgOZM//3azzzgOIra/lfi7WH5L8rfueiDR"
    "AyK66y7m39L97bo/Y4ZgQMj6//Uvm/97b4K6jbGlZf//evLE/9c/KHeACBtMmE6uKYPI9Jqa841XoYoP"
    "OcWTIeqqcnFaA0iIR0X1f/1otIxGy2i0EBstDajg/00A79odUg=="
)


def image_pdf(stream: bytes, side: int, image_filter: str) -> bytes:
    """A page filled with one RGB image, `stream` taken as already encoded."""
    with pymupdf.open() as doc:
        page = doc.new_page(width=200, height=200)
        pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 16, 16))
        page.insert_image(page.rect, pixmap=pix)
        xref = page.get_images()[0][0]
        doc.update_stream(xref, stream, compress=False)
        doc.xref_set_key(xref, "Filter", image_filter)
        doc.xref_set_key(xref, "Width", str(side))
        doc.xref_set_key(xref, "Height", str(side))
        pdf: bytes = doc.tobytes()
        return pdf


def size_of(jpeg: bytes | None) -> tuple[int, int]:
    assert jpeg is not None and jpeg.startswith(b"\xff\xd8")
    pix = pymupdf.Pixmap(jpeg)
    return pix.width, pix.height


# --- The render ----------------------------------------------------------------------


async def test_an_a4_page_is_rendered_at_one_and_a_half_times_its_size() -> None:
    assert size_of(await render_preview(make_pdf())) == (893, 1263)


@pytest.mark.parametrize(("width", "height"), [(9000, 9000), (1_000_000, 10), (10, 1_000_000)])
async def test_the_longest_side_of_a_preview_is_capped(width: int, height: int) -> None:
    assert 1499 <= max(size_of(await render_preview(make_pdf(width, height)))) <= 1501


async def test_an_upload_is_rendered_from_its_start() -> None:
    file = UploadFile(io.BytesIO(make_pdf()))
    await file.read()
    assert size_of(await render_preview(file)) == (893, 1263)


async def test_an_image_too_large_for_the_memory_limit_gives_no_preview(
    caplog: pytest.LogCaptureFixture,
) -> None:
    assert await render_preview(oversized_image_pdf(8000)) is None
    assert "image not decoded" in caplog.text


async def test_a_jpeg_2000_image_too_large_for_the_memory_limit_gives_no_preview(
    caplog: pytest.LogCaptureFixture,
) -> None:
    pdf = image_pdf(zlib.decompress(HUGE_JPX), 7000, "/JPXDecode")
    assert await render_preview(pdf) is None
    assert "image not decoded" in caplog.text


async def test_a_damaged_pdf_keeps_its_preview_and_the_jpeg_stays_clean() -> None:
    damaged = (
        b"%PDF-1.4\nnot an object\n"
        b"1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n"
        b"2 0 obj<</Type/Pages/Kids[3 0 R]/Count 1>>endobj\n"
        b"3 0 obj<</Type/Page/Parent 2 0 R/MediaBox[0 0 200 200]>>endobj\n"
        b"trailer<</Root 1 0 R>>\n"
    )
    assert size_of(await render_preview(damaged)) == (300, 300)


@pytest.mark.parametrize(
    "source",
    [
        b"this is not a PDF",
        b"",
        make_pdf(encryption=pymupdf.mupdf.PDF_ENCRYPT_AES_256, user_pw="a", owner_pw="b"),
    ],
    ids=["garbage", "empty", "encrypted"],
)
async def test_a_file_that_cannot_be_opened_gives_no_preview(
    source: bytes, caplog: pytest.LogCaptureFixture
) -> None:
    assert await render_preview(source) is None
    assert len(caplog.records) == 1


# --- The child process ---------------------------------------------------------------


HANG = (
    "import os, time\nopen({pidfile!r}, 'w').write(str(os.getpid()))\nwhile True: time.sleep(1)\n"
)
JPEG = "import sys\nsys.stdout.buffer.write(b'\\xff\\xd8')\n"


def use_child(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, source: str) -> None:
    script = tmp_path / "child.py"
    script.write_text(source)
    monkeypatch.setattr(pdf_preview, "CHILD_SCRIPT", script)


def alive(pid: int) -> bool:
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
    except FileNotFoundError:
        return False
    return stat.split(")")[1].split()[0] != "Z"


async def test_a_child_that_never_ends_is_killed_after_the_timeout(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    pidfile = tmp_path / "pid"
    use_child(monkeypatch, tmp_path, HANG.format(pidfile=str(pidfile)))
    monkeypatch.setattr(pdf_preview, "RENDER_TIMEOUT_SECONDS", 0.5)
    assert await render_preview(b"") is None
    assert not alive(int(pidfile.read_text()))
    assert "timed out" in caplog.text


@pytest.mark.parametrize(
    "source",
    ["import sys\nsys.stderr.write('boom')\nsys.exit(3)\n", "print('<html>no jpeg</html>')\n"],
    ids=["crash", "not a jpeg"],
)
async def test_a_crash_and_output_that_is_no_jpeg_give_no_preview(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, source: str
) -> None:
    use_child(monkeypatch, tmp_path, source)
    assert await render_preview(b"") is None


async def test_the_log_of_a_failed_render_has_the_last_line_of_stderr(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    use_child(
        monkeypatch,
        tmp_path,
        "import sys\nsys.stderr.write('Traceback\\n' * 100 + 'MemoryError\\n')\nsys.exit(1)\n",
    )
    assert await render_preview(b"secret content") is None
    assert "MemoryError" in caplog.text
    assert "Traceback" not in caplog.text
    assert "secret" not in caplog.text


async def test_a_child_that_cannot_be_started_gives_no_preview(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    async def no_child(*args: object, **kwargs: object) -> None:
        raise OSError("Cannot allocate memory")

    monkeypatch.setattr(asyncio, "create_subprocess_exec", no_child)
    assert await render_preview(b"") is None
    assert "Cannot allocate memory" in caplog.text


async def test_the_child_has_no_environment(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql://secret")
    use_child(
        monkeypatch,
        tmp_path,
        "import os, sys\n"
        "sys.stdout.buffer.write(b'\\xff\\xd8' + repr(dict(os.environ)).encode())\n",
    )
    out = await render_preview(b"")
    assert out is not None
    assert b"secret" not in out
    assert b"DATABASE_URL" not in out


async def test_one_render_runs_at_a_time(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    log = tmp_path / "log"
    use_child(
        monkeypatch,
        tmp_path,
        "import time\n"
        f"f = open({str(log)!r}, 'a')\n"
        "f.write('start\\n'); f.flush()\n"
        "time.sleep(0.3)\n"
        "f.write('end\\n'); f.flush()\n",
    )
    await asyncio.gather(render_preview(b""), render_preview(b""))
    assert log.read_text().split() == ["start", "end", "start", "end"]


async def test_an_upload_waiting_too_long_is_skipped_without_being_read(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    reads: list[str] = []

    class Recording(io.BytesIO):
        def __init__(self, name: str) -> None:
            super().__init__(b"pdf")
            self.name = name

        def read(self, size: int | None = -1) -> bytes:
            reads.append(self.name)
            return super().read(size)

    monkeypatch.setattr(pdf_preview, "QUEUE_TIMEOUT_SECONDS", 0.1)
    use_child(monkeypatch, tmp_path, "import time\ntime.sleep(0.6)\n" + JPEG)
    first, second = await asyncio.gather(
        render_preview(UploadFile(Recording("first"))),
        render_preview(UploadFile(Recording("second"))),
    )
    assert first == b"\xff\xd8"
    assert second is None
    assert reads == ["first"]
    # The slot is free again.
    assert await render_preview(b"") == b"\xff\xd8"


async def test_the_event_loop_keeps_running_during_a_render(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    use_child(monkeypatch, tmp_path, "import time\ntime.sleep(0.6)\n" + JPEG)
    render = asyncio.create_task(render_preview(b""))
    await asyncio.sleep(0.1)
    assert not render.done()
    assert await render == b"\xff\xd8"


async def test_a_cancelled_request_kills_the_child_and_frees_the_slot(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    pidfile = tmp_path / "pid"
    use_child(monkeypatch, tmp_path, HANG.format(pidfile=str(pidfile)))
    task = asyncio.create_task(render_preview(b""))
    for _ in range(100):
        await asyncio.sleep(0.05)
        if pidfile.exists() and pidfile.read_text():
            break
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not alive(int(pidfile.read_text()))
    use_child(monkeypatch, tmp_path, JPEG)
    assert await render_preview(b"") == b"\xff\xd8"
