"""One account at a time: its operations over the last three years and its daily balance.

The page (static/js/account.js) does the sums for the span it shows, so one answer serves every
span. The balance is walked back from Firefly's current balance through the operations, which
gives a figure for every day without one request per day.
"""

import datetime as dt

import firefly


YEARS = 3


def group_of(attr: dict) -> str:
    """The class of an account, as the net worth counts it (same rules as figures.net_worth_at)."""
    name = attr["name"]
    if attr["type"] == "liabilities" or name.startswith(firefly.DEBT_PREFIX):
        return "dettes"
    if name.startswith(firefly.INVESTMENT_PREFIXES):
        return "investissements"
    if attr.get("account_role") == "savingAsset":
        return "epargne"
    return "courant"


def accounts_list() -> list[dict]:
    """Every active account counted in the net worth, for the picker."""
    out = []
    for kind in ("asset", "liabilities"):
        for a in firefly.api_all("/accounts", {"type": kind}):
            attr = a["attributes"]
            if attr["active"] and attr["include_net_worth"]:
                out.append({"id": a["id"], "name": attr["name"], "group": group_of(attr),
                            "balance": firefly.money(attr["current_balance"])})
    return out


def account_data(account_id: str) -> dict:
    if not account_id.isdigit():
        raise ValueError("Compte inconnu")
    attr = firefly.api(f"/accounts/{account_id}")["data"]["attributes"]
    if attr["type"] not in ("asset", "liabilities"):
        raise ValueError("Compte inconnu")
    today = dt.date.today()
    opened = (attr.get("opening_balance_date") or "")[:10]
    start = dt.date(today.year - YEARS, today.month, 1)
    if opened and dt.date.fromisoformat(opened) > start:
        start = dt.date.fromisoformat(opened)

    rows, page = [], 1
    while True:
        body = firefly.api(f"/accounts/{account_id}/transactions",
                           {"start": start.isoformat(), "end": today.isoformat(), "limit": 200, "page": page})
        for group in body["data"]:
            for t in group["attributes"]["transactions"]:
                incoming = t["destination_id"] == account_id
                if not incoming and t["source_id"] != account_id:
                    continue
                amount = firefly.money(t["amount"])
                rows.append({"id": t["transaction_journal_id"], "group": group["id"], "date": t["date"][:10],
                             "type": t["type"], "description": t["description"], "amount": amount,
                             "signed": amount if incoming else -amount,
                             "other": t["source_name"] if incoming else t["destination_name"],
                             "other_type": (t["source_type"] if incoming else t["destination_type"]) or "",
                             "category": t["category_name"], "budget": t["budget_name"],
                             "source": t["source_name"], "destination": t["destination_name"],
                             "notes": t["notes"], "bill": t["bill_name"], "tags": t.get("tags") or []})
        if page >= body["meta"]["pagination"]["total_pages"]:
            break
        page += 1
    rows.sort(key=lambda r: (r["date"], int(r["id"])), reverse=True)

    # balance at the end of each day, from today back to the day before `start`
    by_day: dict[str, float] = {}
    for r in rows:
        by_day[r["date"]] = by_day.get(r["date"], 0) + r["signed"]
    balance, day, daily = float(attr["current_balance"] or 0), today, []
    while day >= start - dt.timedelta(days=1):
        daily.append([day.isoformat(), firefly.money(balance)])
        balance -= by_day.get(day.isoformat(), 0)
        day -= dt.timedelta(days=1)
    daily.reverse()
    # a running balance after each operation, newest first, for the list
    running = float(attr["current_balance"] or 0)
    for r in rows:
        r["balance"] = firefly.money(running)
        running -= r["signed"]

    return {"id": account_id, "name": attr["name"], "group": group_of(attr), "role": attr.get("account_role"),
            "balance": firefly.money(attr["current_balance"]), "opened": opened or None,
            "opening_balance": firefly.money(attr.get("opening_balance")),
            "iban": attr.get("iban"), "last_activity": (attr.get("last_activity") or "")[:10] or None,
            "start": start.isoformat(), "daily": daily, "transactions": rows,
            "life": attr["name"].startswith(firefly.LIFE_PREFIX)}
