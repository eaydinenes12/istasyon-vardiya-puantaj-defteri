"""Bounded handling of bodies on requests rejected before dispatch."""
import sys
import time


def discard_rejected_body(handler):
    lengths = handler.headers.get_all("Content-Length", [])
    if not lengths:
        return
    raw = lengths[0]
    if (len(lengths) != 1 or not raw.isascii() or not raw.isdecimal()
            or len(raw) > 7 or int(raw) > 1_000_000
            or handler.headers.get("Transfer-Encoding")
            or handler.headers.get("Expect", "").lower() == "100-continue"):
        print("[VardiyaPuantaj] Reddedilen isteğin gövdesi güvenli sınır dışında.", file=sys.stderr)
        return
    remaining = int(raw)
    if not remaining:
        return
    original_timeout = handler.connection.gettimeout()
    deadline = time.monotonic() + 1
    try:
        while remaining:
            timeout = deadline - time.monotonic()
            if timeout <= 0:
                raise TimeoutError("body deadline")
            handler.connection.settimeout(timeout)
            chunk = handler.rfile.read1(min(remaining, 65536))
            if not chunk:
                raise EOFError("incomplete body")
            remaining -= len(chunk)
    except (TimeoutError, EOFError, OSError) as exc:
        print(f"[VardiyaPuantaj] Reddedilen istek gövdesi tamamlanamadı: {type(exc).__name__}", file=sys.stderr)
    finally:
        handler.connection.settimeout(original_timeout)
