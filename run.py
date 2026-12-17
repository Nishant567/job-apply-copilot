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

    from app.db import Database
    from app.server import AppState
    import os
    import socket

    # Always keep daily 10:00 AM IST autopilot active unless caller explicitly disables it
    os.environ.setdefault("ENABLE_CLOUD_SCHEDULER", "true")
    url = f"http://{args.host}:{args.port}"

    # Exit cleanly if dashboard is already running (safe for Windows Task Scheduler / Startup)
    try:
        with socket.create_connection((args.host, args.port), timeout=1.5):
            print(f"Job Apply Copilot already running at {url}")
            if not args.no_browser:
                webbrowser.open(url)
            return
    except OSError:
        pass

    db = Database()
    env_updates = {}
    if os.environ.get("GMAIL_USER"):
        env_updates["email"] = os.environ["GMAIL_USER"].strip()
    if os.environ.get("GMAIL_APP_PASSWORD"):
        env_updates["gmail_app_password"] = os.environ["GMAIL_APP_PASSWORD"].strip()
        env_updates["gmail_mode"] = "smtp"
    if env_updates:
        db.update_profile(env_updates)

    state = AppState(db=db, access_pin=args.pin or None)
    server = run_server(host=args.host, port=args.port, state=state)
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
