"""Anonymous usage counts: how many people opened the install link, installed the app, converted a video.

No names, IPs or cookies: just an event name and where the visitor came from (?ref=linkedin).
Counts are kept in DATA_DIR/stats.json. Render's free plan has no persistent disk, so a restart
there resets them; set GOATCOUNTER_CODE to also send each event to a free GoatCounter dashboard,
which keeps them for good.
"""
from __future__ import annotations

import json
import logging
import re
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path

from . import config

log = logging.getLogger("reel2llm.stats")

EVENTS = {
    "install_page": "Opened the install link",
    "installed": "Installed the app",
    "first_app_open": "Opened the installed app (counts iPhone installs too)",
    "visit": "Visited the app",
    "convert": "Converted a video",
}


def clean_ref(ref: str | None) -> str:
    ref = re.sub(r"[^a-z0-9_\-]", "", (ref or "").lower())[:32]
    return ref or "direct"


class Stats:
    def __init__(self, path: Path | None = None):
        self.path = path or (config.DATA_DIR / "stats.json")
        self.lock = threading.Lock()
        self.data: dict = {"since": time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime()), "counts": {}}
        try:
            self.data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass

    def record(self, event: str, ref: str | None = None) -> bool:
        if event not in EVENTS:
            return False
        ref = clean_ref(ref)
        with self.lock:
            per = self.data["counts"].setdefault(event, {})
            per[ref] = per.get(ref, 0) + 1
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                tmp = self.path.with_suffix(".tmp")
                tmp.write_text(json.dumps(self.data, indent=1), encoding="utf-8")
                tmp.replace(self.path)
            except OSError:
                log.warning("couldn't save stats", exc_info=True)
        if config.GOATCOUNTER_CODE:
            threading.Thread(target=_goatcounter, args=(event, ref), daemon=True).start()
        return True

    def summary(self) -> dict:
        with self.lock:
            counts = {e: dict(self.data["counts"].get(e, {})) for e in EVENTS}
        return {"since": self.data.get("since"),
                "totals": {e: sum(c.values()) for e, c in counts.items()},
                "by_source": counts,
                "labels": EVENTS}


def _goatcounter(event: str, ref: str) -> None:
    """GoatCounter's no-JavaScript count endpoint; events show up as /event/<name> in its dashboard."""
    q = urllib.parse.urlencode({"p": f"event/{event}", "t": EVENTS[event], "r": ref, "e": "true"})
    try:
        urllib.request.urlopen(f"https://{config.GOATCOUNTER_CODE}.goatcounter.com/count?{q}", timeout=5).close()
    except Exception:
        log.info("goatcounter send failed", exc_info=True)
