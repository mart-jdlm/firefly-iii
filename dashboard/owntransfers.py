"""Money moved between the user's own accounts, put right after each bank import.

The bank sync only knows one side of a move. A move from the Livret A (not synced) to the current
account arrives as a deposit, a move the other way as a withdrawal: both would count as income or
spending. A move between two synced banks (current account -> Boursobank) arrives twice: a
withdrawal on one side and a deposit on the other. `run` turns the first kind into transfers and
merges the second into one transfer. cron/daily.sh calls it after the import (POST
/api/own-transfers); `dry` only says what it would do.

The bank gives no account number for these moves, only the wording, so they are recognised by it:
- to the Livret A:   "VIREMENT EMIS WEB M. JOUBERT DE LA MOT <label>"
- from the Livret A: "VIREMENT EN VOTRE FAVEUR <label> M. JOUBE <label>" (the owner's name, cut
  to whatever room is left, then the label again). A relative's transfer reads
  "VIREMENT EN VOTRE FAVEUR DE M. JOUBERT..." and is left alone.
- between two banks: the owner's name on both sides, same amount, at most 4 days apart.
"""

import datetime as dt
import re

import firefly

SAVINGS = "Livret A"
TO_SAVINGS = re.compile(r"^VIREMENT EMIS WEB M\.\s+JOUBERT DE LA MOT", re.I)
# the owner's name after "M." is cut anywhere, down to nothing: J, JO, ... JOUBERT
FROM_SAVINGS = re.compile(r"^VIREMENT EN VOTRE FAVEUR (?!DE\s)(?P<label>.+?) M\.\s*"
                          r"(?:J(?:O(?:U(?:B(?:E(?:R(?:T)?)?)?)?)?)?)?\s+(?P=label)\s*$", re.I)
OWNER = re.compile(r"martin joubert|m\.\s+joubert de la mot", re.I)
DAYS_APART = 4
LOOK_BACK = 45


def recent(days: int) -> list[dict]:
    since = dt.date.today() - dt.timedelta(days=days + 1)
    out, page = [], 1
    while True:
        body = firefly.api("/search/transactions", {"query": f"date_after:{since}", "limit": 200, "page": page})
        for group in body["data"]:
            splits = group["attributes"]["transactions"]
            if len(splits) != 1:  # a split transaction was made by hand: leave it
                continue
            t = splits[0]
            out.append({"group": group["id"], "journal": t["transaction_journal_id"], "type": t["type"],
                        "date": t["date"][:10], "amount": firefly.money(t["amount"]), "description": t["description"],
                        "source_id": t["source_id"], "source": t["source_name"],
                        "destination_id": t["destination_id"], "destination": t["destination_name"]})
        if page >= body["meta"]["pagination"]["total_pages"]:
            return out
        page += 1


def plan(rows: list[dict], assets: dict[str, str]) -> list[dict]:
    """What to change, from the recent transactions and the asset accounts {id: name}."""
    savings = next((i for i, n in assets.items() if n == SAVINGS), None)
    steps, used = [], set()

    def step(kind, t, why, **change):
        used.add(t["journal"])
        steps.append({"action": kind, "group": t["group"], "journal": t["journal"], "date": t["date"],
                      "amount": t["amount"], "description": t["description"], "why": why, **change})

    for t in rows:
        if savings and t["type"] == "withdrawal" and t["source_id"] in assets and t["source_id"] != savings \
                and TO_SAVINGS.search(t["description"]):
            step("convert", t, f"virement vers {SAVINGS}", source_id=t["source_id"], destination_id=savings)
        elif savings and t["type"] == "deposit" and t["destination_id"] in assets and t["destination_id"] != savings \
                and FROM_SAVINGS.search(t["description"]):
            step("convert", t, f"virement depuis {SAVINGS}", source_id=savings, destination_id=t["destination_id"])

    def near(a, b):
        return a["amount"] == b["amount"] and abs((dt.date.fromisoformat(a["date"]) - dt.date.fromisoformat(b["date"])).days) <= DAYS_APART

    # one side of a move between two synced accounts, still a withdrawal or a deposit
    halves = [t for t in rows if t["journal"] not in used and OWNER.search(t["description"]) and (
        (t["type"] == "withdrawal" and t["source_id"] in assets) or (t["type"] == "deposit" and t["destination_id"] in assets))]
    # the move already recorded as a transfer: the other half is a duplicate
    for move in (t for t in rows if t["type"] == "transfer"):
        for t in halves:
            if t["journal"] in used or not near(move, t):
                continue
            if (t["type"] == "withdrawal" and t["source_id"] == move["source_id"]) or \
                    (t["type"] == "deposit" and t["destination_id"] == move["destination_id"]):
                step("delete", t, f"doublon du transfert {move['source']} → {move['destination']} du {move['date']}")
    # both halves still apart: the withdrawal becomes the transfer, the deposit goes
    for out in (t for t in halves if t["type"] == "withdrawal"):
        if out["journal"] in used:
            continue
        back = next((t for t in halves if t["type"] == "deposit" and t["journal"] not in used
                     and t["destination_id"] != out["source_id"] and near(out, t)), None)
        if back:
            step("convert", out, f"virement vers {back['destination']}", source_id=out["source_id"], destination_id=back["destination_id"])
            step("delete", back, f"autre moitié du virement {out['source']} → {back['destination']}")
    return steps


def run(body: dict | None = None) -> dict:
    dry = bool((body or {}).get("dry"))
    assets = {a["id"]: a["attributes"]["name"] for a in firefly.api_all("/accounts", {"type": "asset"})}
    steps = plan(recent(LOOK_BACK), assets)
    if not dry:
        for s in steps:
            if s["action"] == "convert":
                firefly.api_write("PUT", f"/transactions/{s['group']}", {"apply_rules": True, "fire_webhooks": False, "transactions": [
                    {"transaction_journal_id": s["journal"], "type": "transfer",
                     "source_id": s["source_id"], "destination_id": s["destination_id"]}]})
            else:
                firefly.api_write("DELETE", f"/transactions/{s['group']}")
    for s in steps:
        print(f"own-transfers{' (dry)' if dry else ''}: {s['action']} {s['date']} {s['amount']} {s['description'][:60]!r}: {s['why']}", flush=True)
    return {"dry": dry, "steps": steps}
