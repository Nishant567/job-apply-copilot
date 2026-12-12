"""Human-like Playwright persistent browser manager with safe human-in-the-loop pauses."""

from __future__ import annotations

import base64
import json
import os
import queue
import random
import threading
import time
from pathlib import Path
from typing import Any, Callable

from playwright.sync_api import BrowserContext, Locator, Page, sync_playwright
from playwright_stealth import Stealth

from .config import BROWSER_PROFILE_DIR, DATA_DIR, ensure_directories

HUMAN_GATE_MARKERS = (
    "verify you are human",
    "i'm not a robot",
    "recaptcha",
    "hcaptcha",
    "cloudflare",
    "security verification",
    "enter otp",
    "one time password",
    "two-step verification",
    "checkpoint/challenge",
)


def human_delay(min_s: float = 1.2, max_s: float = 3.2) -> None:
    """Sleep for a natural randomized duration."""
    duration = random.uniform(min_s, max_s)
    time.sleep(duration)


def human_scroll(page: Page, steps: int = 3) -> None:
    """Scroll down in varied increments with reading pauses."""
    for _ in range(steps):
        delta = random.randint(260, 640)
        page.mouse.wheel(0, delta)
        human_delay(0.7, 1.8)


def human_type(locator: Locator, text: str, clear_first: bool = True) -> None:
    """Type text character-by-character with realistic keystroke cadence."""
    locator.scroll_into_view_if_needed()
    locator.click()
    human_delay(0.2, 0.5)
    if clear_first:
        locator.fill("")
        human_delay(0.15, 0.35)
    for ch in text:
        locator.type(ch, delay=random.randint(35, 115))
        if random.random() < 0.06:
            time.sleep(random.uniform(0.12, 0.35))


def human_click(page: Page, locator: Locator) -> None:
    """Move cursor toward element with slight offset before clicking."""
    locator.scroll_into_view_if_needed()
    human_delay(0.25, 0.7)
    box = locator.bounding_box()
    if box:
        x = box["x"] + box["width"] * random.uniform(0.3, 0.7)
        y = box["y"] + box["height"] * random.uniform(0.3, 0.7)
        page.mouse.move(x, y, steps=random.randint(6, 15))
        human_delay(0.12, 0.35)
        page.mouse.click(x, y)
    else:
        locator.click()


def detect_human_gate(page: Page) -> str | None:
    """Detect login walls, OTP prompts, or CAPTCHAs without ever bypassing them."""
    url = (page.url or "").lower()
    if any(k in url for k in ("checkpoint/challenge", "/uas/login", "authwall")):
        return "Login or security verification required in browser window."
    try:
        snippet = page.locator("body").inner_text(timeout=2000)[:3000].lower()
    except Exception:
        snippet = ""
    for marker in HUMAN_GATE_MARKERS:
        if marker in snippet:
            return f"Human verification needed ({marker}). Please complete it in the browser window."
    return None


class BrowserWorker:
    """Single-thread owner of Playwright persistent Chrome context and task execution."""

    def __init__(self) -> None:
        ensure_directories()
        self._task_queue: queue.Queue[tuple[str, Callable[[Page, "BrowserWorker"], Any]]] = queue.Queue()
        self._thread = threading.Thread(target=self._run_loop, name="BrowserWorker", daemon=True)
        self._lock = threading.Lock()
        self._resume_event = threading.Event()
        self._stop_requested = False

        self.status: dict[str, Any] = {
            "state": "idle",  # idle | running | waiting_human | error
            "current_task": "",
            "message": "Ready",
            "human_prompt": "",
            "progress": {"done": 0, "total": 0},
            "last_result": None,
        }
        self._playwright = None
        self._context: BrowserContext | None = None
        self._page: Page | None = None
        self._thread.start()

    def get_status(self) -> dict[str, Any]:
        with self._lock:
            return dict(self.status)

    def _set_status(self, **kwargs: Any) -> None:
        with self._lock:
            self.status.update(kwargs)

    def set_progress(self, done: int, total: int, message: str = "") -> None:
        with self._lock:
            self.status["progress"] = {"done": done, "total": total}
            if message:
                self.status["message"] = message

    def should_stop(self) -> bool:
        return self._stop_requested

    def request_stop(self) -> None:
        self._stop_requested = True
        self._resume_event.set()
        self._set_status(message="Stopping current task safely...")

    def resume_from_human(self) -> None:
        self._set_status(state="running", human_prompt="", message="Resuming after human check...")
        self._resume_event.set()

    def wait_for_human(self, prompt: str) -> bool:
        """Pause worker safely until user clicks Resume or Stop in the dashboard."""
        self._resume_event.clear()
        self._set_status(state="waiting_human", human_prompt=prompt, message=prompt)
        self._resume_event.wait()
        return not self._stop_requested

    def submit(self, task_name: str, fn: Callable[[Page, "BrowserWorker"], Any]) -> bool:
        with self._lock:
            if self.status["state"] in ("running", "waiting_human"):
                return False
            self._stop_requested = False
            self.status.update(
                {
                    "state": "running",
                    "current_task": task_name,
                    "message": f"Starting {task_name}...",
                    "human_prompt": "",
                    "progress": {"done": 0, "total": 0},
                }
            )
        self._task_queue.put((task_name, fn))
        return True

    def export_storage_state_b64(self) -> str:
        """Export current persistent browser cookies/session safely from BrowserWorker thread."""
        state_file = DATA_DIR / "cloud_session.json"
        done_evt = threading.Event()
        err_box: list[str] = []

        def _do_export(page: Page, _worker: "BrowserWorker") -> dict[str, Any]:
            try:
                page.context.storage_state(path=str(state_file))
                return {"exported": True}
            except Exception as exc:
                err_box.append(str(exc))
                return {"exported": False}
            finally:
                done_evt.set()

        # If worker is currently idle, submit export task; if waiting_human/running, read saved file if present
        with self._lock:
            busy = self.status["state"] in ("running", "waiting_human")
        if not busy:
            if self.submit("Export Cloud Session", _do_export):
                done_evt.wait(timeout=25.0)
        if err_box:
            raise RuntimeError(err_box[0])
        if not state_file.is_file():
            raise RuntimeError("Open Browser & Log In first (or click Resume if login tab is open), then export.")
        return base64.b64encode(state_file.read_bytes()).decode("ascii")

    def _ensure_browser(self) -> Page:
        if self._context is not None and self._page is not None:
            try:
                _ = self._page.url
                return self._page
            except Exception:
                self._close_browser()

        self._playwright = sync_playwright().start()
        headless = os.environ.get("HEADLESS_BROWSER", "").lower() in ("1", "true", "yes")
        launch_kwargs = {
            "user_data_dir": str(BROWSER_PROFILE_DIR),
            "headless": headless,
            "viewport": {"width": 1320, "height": 860},
            "args": [
                "--disable-blink-features=AutomationControlled",
                "--start-maximized",
            ],
        }
        # Prefer real Chrome or Edge so sessions and browser fingerprint look completely natural
        for channel in ("chrome", "msedge", None):
            try:
                kwargs = dict(launch_kwargs)
                if channel:
                    kwargs["channel"] = channel
                self._context = self._playwright.chromium.launch_persistent_context(**kwargs)
                break
            except Exception:
                if channel is None:
                    raise
        assert self._context is not None
        Stealth().apply_stealth_sync(self._context)
        self._page = self._context.pages[0] if self._context.pages else self._context.new_page()
        return self._page

    def _close_browser(self) -> None:
        try:
            if self._context:
                self._context.close()
        except Exception:
            pass
        try:
            if self._playwright:
                self._playwright.stop()
        except Exception:
            pass
        self._context = None
        self._page = None
        self._playwright = None

    def _run_loop(self) -> None:
        while True:
            task_name, fn = self._task_queue.get()
            try:
                page = self._ensure_browser()
                result = fn(page, self)
                self._set_status(
                    state="idle",
                    current_task="",
                    human_prompt="",
                    message=f"Completed {task_name}",
                    last_result=result,
                )
            except Exception as exc:
                short_err = str(exc).splitlines()[0][:180]
                self._set_status(
                    state="error",
                    current_task="",
                    human_prompt="",
                    message=f"{task_name} paused: {short_err}",
                    last_result={"error": short_err},
                )
            finally:
                self._task_queue.task_done()
