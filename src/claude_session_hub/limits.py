"""Plan limits (Pro / Max) as last seen by the Claude desktop app.

The app now and then saves how much of the plan is used in
``plan-usage-history.json``: ``fh`` is the 5-hour window and ``sd`` the 7-day
window, in percent; ``xu`` appears when extra usage is on. The file has no
reset times, and readings are sparse (when the app happened to check), so the
page always says how old the reading is. Nothing is fetched from the network.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Optional

from . import sessions as S

HISTORY_DAYS = 14


def history_file() -> Optional[Path]:
    desktop = S.desktop_sessions_dir()
    if not desktop:
        return None
    path = desktop.parent / "plan-usage-history.json"
    return path if path.is_file() else None


def read_limits(path: Optional[Path] = None, now: Optional[float] = None) -> Optional[dict]:
    path = path or history_file()
    now = now if now is not None else time.time()
    if not path:
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    samples = [s for s in data.get("samples") or [] if isinstance(s, dict) and isinstance(s.get("u"), dict)]
    samples = [s for s in samples if "fh" in s["u"] or "sd" in s["u"]]
    if not samples:
        return None
    samples.sort(key=lambda s: s.get("t", 0))
    # Several accounts can share the app: follow the one read most recently.
    org = samples[-1].get("org")
    mine = [s for s in samples if s.get("org") == org]
    last = mine[-1]
    since = now - HISTORY_DAYS * 86400
    history = [{"t": s["t"] / 1000.0, "week": s["u"].get("sd"), "five_hours": s["u"].get("fh")}
               for s in mine if s.get("t", 0) / 1000.0 >= since]
    read_at = last["t"] / 1000.0
    age = now - read_at
    return {
        "read_at": read_at,
        # A 5-hour window read more than 5 hours ago has reset since: the old number would mislead.
        "five_hours": last["u"].get("fh") if age < 5 * 3600 else None,
        "five_hours_reset": age >= 5 * 3600,
        "week": last["u"].get("sd") if age < 7 * 86400 else None,
        "extra": last["u"].get("xu"),
        "history": history,
    }
