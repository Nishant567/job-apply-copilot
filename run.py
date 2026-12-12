"""Entrypoint to launch Job Apply Copilot dashboard."""

from __future__ import annotations

import argparse
import threading
import webbrowser

from app.config import DEFAULT_HOST, DEFAULT_PORT
from app.server import run_server


def main() -> None:
    parser = argparse.ArgumentParser(description="Run Job Apply Copilot dashboard")
    parser.add_argument("--host", default=DEFAULT_HOST)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--pin", default="", help="Optional PIN lock for online/mobile access")
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()

    from app.server import AppState

    state = AppState(access_pin=args.pin or None)
    server = run_server(host=args.host, port=args.port, state=state)
    url = f"http://{args.host}:{args.port}"
    print(f"Job Apply Copilot running at {url}")

    if not args.no_browser:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down gracefully...")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
