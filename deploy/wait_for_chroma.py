"""Block until the Chroma server answers its heartbeat, then exit.

Compose can only gate on `service_healthy` if the Chroma image ships a shell and
a HTTP client to run a healthcheck with, which is not guaranteed across releases.
Polling from this image instead keeps startup ordering under our control.
"""

from __future__ import annotations

import os
import sys
import time
import urllib.error
import urllib.request

HOST = os.getenv("CHROMA_HOST", "127.0.0.1")
PORT = os.getenv("CHROMA_PORT", "8000")
URL = f"http://{HOST}:{PORT}/api/v2/heartbeat"
TIMEOUT_SECONDS = float(os.getenv("CHROMA_WAIT_TIMEOUT", "180"))
INTERVAL_SECONDS = 2.0


def main() -> int:
    deadline = time.monotonic() + TIMEOUT_SECONDS
    last_error: str = "no attempt made"

    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(URL, timeout=5) as response:
                if response.status == 200:
                    print(f"Chroma is ready at {URL}")
                    return 0
                last_error = f"HTTP {response.status}"
        except (urllib.error.URLError, OSError) as exc:
            last_error = str(exc)
        time.sleep(INTERVAL_SECONDS)

    print(
        f"Chroma did not become ready at {URL} within {TIMEOUT_SECONDS:.0f}s "
        f"(last error: {last_error})",
        file=sys.stderr,
    )
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
