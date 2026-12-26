"""The child process that renders the first page of a PDF (app/pdf_preview.py).

Runs as `python -I app/pdf_preview_child.py` with an empty environment: the PDF
comes in on stdin, the JPEG goes out on stdout. Only the standard library and
`pymupdf` are imported, never anything of the app, so the process holds no
database URL, no key and no session.

The limits are set before `pymupdf` is imported. A PDF that makes MuPDF run
away is killed by the CPU limit here or by the wall-clock limit of the parent,
and one that needs too much memory fails to get it.
"""

import resource
import sys

CPU_SECONDS = 5
# Address space, not used memory: about 195 MiB of it can become resident. The
# API and this process share the pod's memory limit (charts/tinycrm/values.yaml).
ADDRESS_SPACE_BYTES = 256 * 1024**2

# 1.5× for pages up to 1000 pt (A4 is 842); a longer side is scaled to the cap.
ZOOM = 1.5
MAX_SIDE_PX = 1500

# What MuPDF warns when it skips an image instead of failing: libjpeg's words for
# running out of memory, and its own for a JPEG 2000 image it could not decode.
SKIPPED_IMAGE_WARNINGS = ("Insufficient memory", "Failed to decode JPX image")


def main() -> int:
    resource.setrlimit(resource.RLIMIT_CPU, (CPU_SECONDS, CPU_SECONDS))
    resource.setrlimit(resource.RLIMIT_AS, (ADDRESS_SPACE_BYTES, ADDRESS_SPACE_BYTES))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))

    try:
        import pymupdf

        # MuPDF prints its errors to stdout, where they would corrupt the JPEG.
        pymupdf.TOOLS.mupdf_display_errors(False)

        doc = pymupdf.open(stream=sys.stdin.buffer.read(), filetype="pdf")
        if not doc.page_count:
            sys.stderr.write("no pages\n")
            return 1
        page = doc[0]
        zoom = min(ZOOM, MAX_SIDE_PX / max(page.rect.width, page.rect.height))
        jpeg = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom)).tobytes("jpeg")
        # An image MuPDF has no memory for is skipped with only a warning, which
        # leaves a blank page. Other warnings are fine: a slightly damaged PDF
        # keeps its preview.
        warnings = pymupdf.TOOLS.mupdf_warnings()
        if any(warning in warnings for warning in SKIPPED_IMAGE_WARNINGS):
            sys.stderr.write("image not decoded\n")
            return 1
    except Exception as error:
        # The type only: the parent logs this, and MuPDF's messages can quote
        # the document.
        sys.stderr.write(f"{type(error).__name__}\n")
        return 1
    sys.stdout.buffer.write(jpeg)
    sys.stdout.buffer.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
