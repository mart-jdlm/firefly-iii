"""Fetches the latest bank transactions on demand: the same Data Importer call as the daily job
(cron/import.sh), then the user's own transfers put right.

The importer always answers "Seems to have worked", so the verdict comes from its log, mounted at
LOG_DIR, as in cron/import.sh. An import takes from a few seconds to some minutes, so it runs in the
background and the page asks for its state. Banks limit how often an account may be read without
the user (PSD2), hence the pause between two requests.
"""

import datetime as dt
import glob
import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

import owntransfers
import ttlcache


IMPORTER_URL = os.environ.get("IMPORTER_URL", "http://importer:8080").rstrip("/")
SECRET = os.environ.get("AUTO_IMPORT_SECRET", "")
LOG_DIR = os.environ.get("IMPORTER_LOGS", "/importer-logs")
STATE_FILE = os.environ.get("BANK_STATE", "/data/bank.json")

PAUSE_OK, PAUSE_FAILED = 30 * 60, 2 * 60

# an empty answer of a bank is logged as an error: it is not one (same list as cron/import.sh)
BENIGN = re.compile(r"Zero transactions|Too many errors in the data conversion|Exit code is (SUCCESS|NOTHING_WAS_IMPORTED)"
                    # both banks tag their import with the same minute: the second tag is refused, nothing is lost
                    r'|"tag":\["This name is already in use')

_guard = threading.Lock()
_running = False


def read_state() -> dict:
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def write_state(state: dict) -> None:
    os.makedirs(os.path.dirname(STATE_FILE) or ".", exist_ok=True)
    with open(STATE_FILE + ".tmp", "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False)
    os.replace(STATE_FILE + ".tmp", STATE_FILE)


def newest_log() -> str | None:
    files = glob.glob(os.path.join(LOG_DIR, "*.log"))
    return max(files, key=os.path.getmtime) if files else None


def mark() -> tuple[str | None, int]:
    path = newest_log()
    return path, os.path.getsize(path) if path else 0


def errors_since(before: tuple[str | None, int]) -> list[str]:
    path = newest_log()
    if not path:
        return ["no importer log"]
    with open(path, "rb") as f:
        f.seek(before[1] if path == before[0] else 0)
        text = f.read().decode("utf-8", "replace")
    return [line[:400] for line in text.splitlines() if "production.ERROR" in line and not BENIGN.search(line)]


def explain(errors: list[str]) -> str:
    text = " ".join(errors).lower()
    if "429" in text or "rate limit" in text or "too many requests" in text:
        return "La banque limite le nombre de consultations par jour : réessaie demain."
    if "expired" in text or "401" in text or "consent" in text:
        return "L'accès à la banque a expiré : reconnecte-le dans l'importateur."
    if "timed out" in text or "timeout" in text:
        return "La banque n'a pas répondu : réessaie dans quelques minutes."
    return "L'import a signalé une erreur : détail dans le journal de l'importateur."


def fetch() -> None:
    query = urllib.parse.urlencode({"directory": "/import", "secret": SECRET})
    request = urllib.request.Request(f"{IMPORTER_URL}/autoimport?{query}", data=b"", method="POST")
    with urllib.request.urlopen(request, timeout=600) as response:
        if b"Seems to have worked" not in response.read():
            raise ValueError("unexpected answer of the importer")


def recent_ids() -> set[str]:
    return {r["journal"] for r in owntransfers.recent(10)}


def sync() -> None:
    """One import, from start to verdict; never raises."""
    global _running
    result = {"at": dt.datetime.now().astimezone().isoformat(timespec="seconds"), "ok": False, "new": None, "error": None}
    try:
        known, before = recent_ids(), mark()
        failure = None
        try:
            fetch()
        except (urllib.error.URLError, OSError, ValueError) as e:
            failure = e
        errors = errors_since(before)
        try:
            owntransfers.run()  # a bank that failed does not undo what the others brought
        except Exception as e:
            print(f"bank own transfers: {type(e).__name__}: {e}", flush=True)
        result["new"] = len(recent_ids() - known)
        if errors or failure:
            result["error"] = explain(errors or [str(failure)])
            print(f"bank sync failed: {failure} {errors[:3]}", flush=True)
        else:
            result["ok"] = True
    except Exception as e:
        result["error"] = "La mise à jour a échoué."
        print(f"bank sync: {type(e).__name__}: {e}", flush=True)
    finally:
        try:
            write_state({**result, "ended": time.time(), "last_ok": result["at"] if result["ok"] else read_state().get("last_ok")})
        finally:
            ttlcache.cache.expire_all()
            _running = False


def status() -> dict:
    state = read_state()
    pause = PAUSE_OK if state.get("ok") else PAUSE_FAILED
    wait = max(0, int(state.get("ended", 0) + pause - time.time()))
    # the daily job writes the same log: its time says when the bank was last asked
    log = newest_log()
    seen = dt.datetime.fromtimestamp(os.path.getmtime(log)).astimezone().isoformat(timespec="seconds") if log else None
    return {"available": bool(SECRET), "running": _running, "wait": wait, "asked": seen,
            **{k: state.get(k) for k in ("at", "ok", "new", "error", "last_ok")}}


def start(body: dict | None = None) -> dict:
    global _running
    with _guard:
        if not SECRET:
            raise ValueError("La mise à jour à la demande n'est pas configurée")
        if not _running:
            wait = status()["wait"]
            if wait:
                raise ValueError(f"Déjà fait à l'instant : réessaie dans {wait // 60 + 1} min")
            _running = True
            threading.Thread(target=sync, daemon=True).start()
    return status()
