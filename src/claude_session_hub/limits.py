"""Plan limits (Pro / Max) as last seen by the Claude desktop app.

The app now and then saves how much of the plan is used in
``plan-usage-history.json``: ``fh`` is the 5-hour window and ``sd`` the 7-day
window, in percent; ``xu`` appears when extra usage is on. The file has no
reset times, and readings are sparse (when the app happened to check), so the
page always says how old the reading is. Nothing is fetched from the network.
"""

from __future__ import annotations

import bisect
import json
import statistics
import time
from pathlib import Path
from typing import List, Optional, Sequence, Tuple

from . import sessions as S

HISTORY_DAYS = 14
STALE_S = 6 * 3600
WEEK = 7 * 86400
STEP = 900          # the weekly reset time is found to the quarter of an hour
ESTIMATE_WEEKS = 3  # readings from this week and the two before are used for the estimate
MIN_READINGS = 3


def history_file() -> Optional[Path]:
    desktop = S.desktop_sessions_dir()
    if not desktop:
        return None
    path = desktop.parent / "plan-usage-history.json"
    return path if path.is_file() else None


def _phase(t: float) -> int:
    """Seconds since Monday 00:00, local time."""
    lt = time.localtime(t)
    return lt.tm_wday * 86400 + lt.tm_hour * 3600 + lt.tm_min * 60 + lt.tm_sec


def weekly_reset_phase(readings: Sequence[Tuple[float, float]]) -> Optional[int]:
    """When in the week the weekly limit starts again, from the readings alone.

    The file has no reset time, but each time the weekly percent drops the reset
    happened between those two readings. The reset is at the same time every
    week, so the moment that falls inside most of these gaps is the answer (the
    middle of them, when several quarters of an hour fit).
    """
    gaps = [(_phase(a[0]), b[0] - a[0]) for a, b in zip(readings, readings[1:])
            if b[1] < a[1] and b[0] - a[0] < WEEK]
    if not gaps:
        return None
    counts = {p: sum(1 for start, length in gaps if (p - start) % WEEK <= length) for p in range(0, WEEK, STEP)}
    best = max(counts.values())
    hits = {p for p, n in counts.items() if n == best}
    first = next((p for p in sorted(hits) if (p - STEP) % WEEK not in hits), min(hits))
    run = [first]
    while (run[-1] + STEP) % WEEK in hits and len(run) < len(hits):
        run.append((run[-1] + STEP) % WEEK)
    return run[len(run) // 2]


def week_start(t: float, phase: int) -> float:
    return t - ((_phase(t) - phase) % WEEK)


def week_tokens(readings: Sequence[Tuple[float, float]], events: Sequence[Tuple[float, int]],
                now: float) -> Optional[dict]:
    """Tokens used since the weekly reset, and about how many make 100 %.

    ``events`` are (unix time, tokens) of every answer on this computer. The
    estimate divides the tokens used up to a reading by its percent, over the
    readings of the last weeks (25 % or more, below 100 %), and takes the median.
    It is only an estimate: the limit is not counted in plain tokens, and chats
    outside Claude Code use it too.
    """
    phase = weekly_reset_phase(readings)
    if phase is None:
        return None
    times: List[float] = []
    sums: List[int] = [0]
    for ts, n in sorted(events):
        times.append(ts)
        sums.append(sums[-1] + n)

    def used(a: float, b: float) -> int:
        return sums[bisect.bisect_right(times, b)] - sums[bisect.bisect_right(times, a)]

    start = week_start(now, phase)
    ratios = []
    for t, pct in readings:
        if t >= start - (ESTIMATE_WEEKS - 1) * WEEK and 25 <= pct < 100 and t <= now:
            ratios.append(used(week_start(t, phase), t) * 100 / pct)
    full = statistics.median(ratios) if len(ratios) >= MIN_READINGS else None
    return {"since": start, "used": used(start, now), "full": round(full) if full else None,
            "readings": len(ratios)}


def read_limits(path: Optional[Path] = None, now: Optional[float] = None,
                events: Optional[Sequence[Tuple[float, int]]] = None) -> Optional[dict]:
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
    readings = [(s["t"] / 1000.0, s["u"]["sd"]) for s in mine if isinstance(s["u"].get("sd"), (int, float))]
    # A weekly percent read before this week began belongs to last week.
    phase = weekly_reset_phase(readings)
    week_reset = phase is not None and read_at < week_start(now, phase)
    return {
        "week_tokens": week_tokens(readings, events, now) if events is not None else None,
        "read_at": read_at,
        # A 5-hour window read more than 5 hours ago has reset since: the old number would mislead.
        "five_hours": last["u"].get("fh") if age < 5 * 3600 else None,
        "five_hours_reset": age >= 5 * 3600,
        "week": last["u"].get("sd") if age < 7 * 86400 and not week_reset else None,
        "week_reset": week_reset,
        # Older than this, the reading is shown as old: the real number is higher by now.
        "stale": age >= STALE_S,
        "extra": last["u"].get("xu"),
        "history": history,
    }
