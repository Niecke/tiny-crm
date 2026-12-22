"""The child process that turns letter data into a PDF (app/letter_pdf.py).

Runs as `python -I app/letter_render_child.py` with an empty environment: the
JSON data comes in on stdin, the PDF goes out on stdout. Only the standard
library and `typst` are imported, never anything of the app, so the process
holds no database URL, no key and no session.

The limits are set before `typst` is imported. A letter that makes the
compiler run away is killed by the CPU limit here or by the wall-clock limit
of the parent.
"""

import resource
import sys
from pathlib import Path

CPU_SECONDS = 10
# Address space, not used memory: a normal letter reserves up to about 0.5 GiB.
ADDRESS_SPACE_BYTES = 1024**3

TEMPLATE_DIR = Path(__file__).resolve().parent / "templates" / "letter"


def main() -> int:
    resource.setrlimit(resource.RLIMIT_CPU, (CPU_SECONDS, CPU_SECONDS))
    resource.setrlimit(resource.RLIMIT_AS, (ADDRESS_SPACE_BYTES, ADDRESS_SPACE_BYTES))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))

    import typst

    data = sys.stdin.buffer.read()
    # A package path that does not exist: `@preview/...` imports cannot be
    # resolved, so nothing is read from disk or downloaded.
    nowhere = "/nonexistent/typst-packages"
    pdf = typst.compile(
        TEMPLATE_DIR / "letter.typ",
        root=TEMPLATE_DIR,
        font_paths=[TEMPLATE_DIR / "fonts"],
        ignore_system_fonts=True,
        sys_inputs={"data": data.decode("utf-8")},
        package_path=nowhere,
        package_cache_path=nowhere,
    )
    sys.stdout.buffer.write(pdf)
    sys.stdout.buffer.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
