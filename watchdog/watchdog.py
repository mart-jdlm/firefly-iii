#!/usr/bin/env python3
"""Hourly health check of the server; mails when something is wrong (see the README, "Monitoring").

Checks: every container is up and healthy (Popote included), the web pages answer, the Firefly III, Obsidian, Popote and other-apps backups are recent,
the popote-ia user service (Popote's AI assistant) runs and shows signs of life, no job of the cron service keeps failing, the disk is not
full. Mails once per set of problems (and once more when they are gone), not every hour.
Standard library only; runs on the host.

  watchdog.py            check and mail
  watchdog.py --print    check, only print
"""

import json
import shutil
import sqlite3
import subprocess
import sys
import time
import urllib.request
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "update"))
from update import ROOT, read_env, send_text  # noqa: E402

STATE = ROOT / "backups" / ".state"
CONTAINERS = ["firefly_iii_core", "firefly_iii_db", "firefly_iii_importer", "firefly_iii_pico",
              "firefly_iii_cron", "obsidian_couchdb", "popote"]
PAGES = {"Firefly III": "http://127.0.0.1:8080/login", "Importer": "http://127.0.0.1:8181/",
         "Pico": "http://127.0.0.1:8282/", "Popote": "http://127.0.0.1:8790/healthz"}
BACKUP_MAX_HOURS = 30   # the nightly jobs run every ~24 h; a missed day shows after 30 h
FAILED_MAX_HOURS = 6    # a failing job is retried every 2 hours: 3 failures in a row is a problem
DISK_MAX_PERCENT = 85
POPOTE_IA_MAX_MINUTES = 15  # popote-ia writes a heartbeat every 30 s (a Claude call can hold it up to 5 min)


def hours_since(timestamp: float) -> float:
    return (time.time() - timestamp) / 3600


def problems() -> list[str]:
    found = []
    ps = subprocess.run(["docker", "ps", "-a", "--format", "{{.Names}}|{{.Status}}"], capture_output=True, text=True)
    if ps.returncode:
        # One message, not nine "absent": the check could not ask Docker (daemon stopped, no permission).
        found.append(f"Docker inaccessible depuis la surveillance : {ps.stderr.strip()[:120]}")
    else:
        status = dict(line.split("|", 1) for line in ps.stdout.splitlines() if "|" in line)
        for name in CONTAINERS:
            text = status.get(name, "absent")
            if not text.startswith("Up") or "unhealthy" in text or "Restarting" in text:
                found.append(f"Conteneur {name} : {text}")
    for name, url in PAGES.items():
        try:
            code = urllib.request.urlopen(url, timeout=20).status
        except Exception as error:
            code = getattr(error, "code", str(error)[:60])
        if code != 200:
            found.append(f"{name} ne répond pas correctement ({code})")

    backup = STATE / "backup"
    if not backup.exists() or hours_since(backup.stat().st_mtime) > BACKUP_MAX_HOURS:
        found.append("La sauvegarde de Firefly III n'a pas réussi depuis plus de 30 h")
    for marker in sorted(STATE.glob("*.failed")):
        if hours_since(marker.stat().st_mtime) > FAILED_MAX_HOURS:
            found.append(f"La tâche « {marker.stem} » échoue depuis {hours_since(marker.stat().st_mtime):.0f} h "
                         "(voir : docker logs firefly_iii_cron)")

    obs = Path.home() / "server/obsidian-livesync/backups/.last-success"
    if not obs.exists() or hours_since(obs.stat().st_mtime) > BACKUP_MAX_HOURS:
        found.append("La sauvegarde Obsidian (CouchDB) n'a pas réussi depuis plus de 30 h")

    popote = Path.home() / "popote/backups/.last-success"
    if not popote.exists() or hours_since(popote.stat().st_mtime) > BACKUP_MAX_HOURS:
        found.append("La sauvegarde de Popote n'a pas réussi depuis plus de 30 h "
                     "(voir : ~/popote/backups/backup.log)")

    applis = Path.home() / "sauvegardes-applis/.last-success"
    if not applis.exists() or hours_since(applis.stat().st_mtime) > BACKUP_MAX_HOURS:
        found.append("La sauvegarde des autres applis n'a pas réussi depuis plus de 30 h "
                     "(voir : ~/sauvegardes-applis/sauvegarde.log)")

    found += popote_ia()

    usage = shutil.disk_usage("/")
    if usage.used / usage.total * 100 > DISK_MAX_PERCENT:
        found.append(f"Disque plein à {usage.used / usage.total * 100:.0f} %")
    return found


def popote_ia() -> list[str]:
    """Popote's AI assistant (systemd user service popote-ia): checked only while it is enabled."""
    enabled = subprocess.run(["systemctl", "--user", "is-enabled", "popote-ia"], capture_output=True, text=True).stdout.strip()
    if enabled != "enabled":
        return []
    active = subprocess.run(["systemctl", "--user", "is-active", "popote-ia"], capture_output=True, text=True).stdout.strip()
    if active != "active":
        return [f"Service popote-ia (assistant IA de Popote) : {active or 'inconnu'} "
                "(voir : journalctl --user -u popote-ia)"]
    try:
        db = sqlite3.connect(f"file:{Path.home() / 'popote/popote.db'}?mode=ro", uri=True, timeout=10)
        row = db.execute("SELECT seen_at FROM ai_worker WHERE id = 1").fetchone()
        db.close()
    except sqlite3.Error as error:
        return [f"Service popote-ia : base de Popote illisible ({str(error)[:80]})"]
    if not row or (time.time() - row[0] / 1000) / 60 > POPOTE_IA_MAX_MINUTES:
        return [f"Service popote-ia : actif mais sans signe de vie depuis plus de {POPOTE_IA_MAX_MINUTES} min "
                "(voir : journalctl --user -u popote-ia)"]
    return []


def main() -> None:
    found = problems()
    print("\n".join(found) if found else "Tout va bien.")
    if "--print" in sys.argv:
        return
    state_file = STATE / "watchdog.json"
    before = json.loads(state_file.read_text()).get("problems", []) if state_file.exists() else []
    if found and found != before:
        send_text(f"Serveur : {len(found)} problème(s)", "Problèmes détectés :\n\n- " + "\n- ".join(found))
        print("Mail envoyé.")
    elif not found and before:
        send_text("Serveur : tout est rentré dans l'ordre", "Les problèmes signalés précédemment ont disparu :\n\n- "
                  + "\n- ".join(before))
        print("Mail de rétablissement envoyé.")
    state_file.write_text(json.dumps({"problems": found}))


if __name__ == "__main__":
    main()
