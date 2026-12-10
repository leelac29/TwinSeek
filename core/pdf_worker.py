"""Parse one PDF in a separate process with CPU, memory and output limits.

Run by core.document_processor, never imported by the app:
    python -I pdf_worker.py check|pages <path>

A crafted PDF (compression bomb, parser loop) can only exhaust this child
process, which the parent also kills after a timeout.
"""
import json
import sys

CPU_SECONDS = 120
MEMORY_BYTES = 1536 * 1024 * 1024
MAX_PAGES = 1000
EXIT_TOO_MANY_PAGES = 3


def _limit() -> None:
    try:
        import resource
    except ImportError:  # Windows: rely on the parent's timeout
        return
    for res, value in ((resource.RLIMIT_CPU, CPU_SECONDS), (getattr(resource, "RLIMIT_AS", None), MEMORY_BYTES)):
        if res is None:
            continue
        try:
            resource.setrlimit(res, (value, value))
        except (ValueError, OSError):  # macOS does not enforce RLIMIT_AS
            pass


def main() -> int:
    if len(sys.argv) != 3 or sys.argv[1] not in ("check", "pages"):
        print("usage: pdf_worker.py check|pages <path>", file=sys.stderr)  # noqa: T201 - CLI usage
        return 2
    mode, path = sys.argv[1], sys.argv[2]
    _limit()
    from pypdf import PdfReader

    reader = PdfReader(path)
    if len(reader.pages) > MAX_PAGES:
        return EXIT_TOO_MANY_PAGES
    if mode == "check":
        out = {"pages": len(reader.pages)}
    else:
        out = {"pages": [page.extract_text() or "" for page in reader.pages]}
    json.dump(out, sys.stdout)
    return 0


if __name__ == "__main__":
    sys.exit(main())
