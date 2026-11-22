"""Trip budget: what a trip has cost so far against a fixed budget, from Firefly III transactions.

The trip is described in a small JSON file (TRIP_FILE, read-only here), for instance
{"name": "Japon", "start": "2027-01-29", "end": "2027-02-19", "budget": 3000, "tag": "japon", "piggy": "Projet japon"}.
A transaction counts toward the trip when it is a withdrawal dated within the trip (recurring bills
left out, they are not the trip's), or when it carries the tag, whatever its date: that is how
flights, hotels and activities booked before leaving are included. A tagged deposit is a refund.
"""

import datetime as dt
import json
import os

import firefly
import transactions


TRIP_FILE = os.environ.get("TRIP_FILE", "/patrimoine/voyage.json")

MAX_DAYS = 365


def read_trip() -> dict | None:
    """The validated trip file, or None when there is none."""
    try:
        with open(TRIP_FILE, encoding="utf-8") as f:
            raw = json.load(f)
    except FileNotFoundError:
        return None
    except ValueError as e:
        raise ValueError("voyage.json illisible") from e
    try:
        start, end = dt.date.fromisoformat(raw["start"]), dt.date.fromisoformat(raw["end"])
        budget = float(raw["budget"])
        name = str(raw.get("name") or "Voyage").strip()[:60]
    except (KeyError, TypeError, ValueError) as e:
        raise ValueError("voyage.json invalide : name, start, end (AAAA-MM-JJ) et budget sont attendus") from e
    if not 0 < (end - start).days + 1 <= MAX_DAYS or not 0 < budget < 10_000_000:
        raise ValueError("voyage.json invalide : dates ou budget hors limites")
    return {"name": name, "start": start, "end": end, "budget": budget,
            "tag": str(raw.get("tag") or "").strip(), "piggy": str(raw.get("piggy") or "").strip()}


def count_rows(cfg: dict, in_trip: list[dict], tagged: list[dict]) -> list[dict]:
    """The transactions that count, as {…row, "amount": spent (negative for a refund), "booked": bool}."""
    start, end = cfg["start"].isoformat(), cfg["end"].isoformat()
    tagged_ids = {r["id"] for r in tagged}
    counted: dict[int, dict] = {}
    for row in in_trip + tagged:
        if row["id"] in counted:
            continue
        mine = row["id"] in tagged_ids
        if row["type"] == "withdrawal" and (mine or (start <= row["date"] <= end and not row["bill"])):
            sign = 1
        elif row["type"] == "deposit" and mine:
            sign = -1
        else:
            continue
        counted[row["id"]] = {**row, "amount": firefly.money(sign * row["amount"]), "booked": row["date"] < start}
    return sorted(counted.values(), key=lambda r: (r["date"], r["id"]), reverse=True)


def figures(cfg: dict, rows: list[dict], today: dt.date) -> dict:
    start, end, budget = cfg["start"], cfg["end"], cfg["budget"]
    days = (end - start).days + 1
    booked = firefly.money(sum(r["amount"] for r in rows if r["booked"]))
    onsite = firefly.money(sum(r["amount"] for r in rows if not r["booked"]))
    spent = firefly.money(booked + onsite)
    status = "before" if today < start else "after" if today > end else "during"
    day = 0 if status == "before" else days if status == "after" else (today - start).days + 1
    daily = firefly.money((budget - booked) / days)  # what each day of the trip may cost once the bookings are paid
    out = {"configured": True, "name": cfg["name"], "start": start.isoformat(), "end": end.isoformat(), "days": days,
           "day": day, "status": status, "tag": cfg["tag"], "budget": budget, "booked": booked, "onsite": onsite,
           "spent": spent, "remaining": firefly.money(budget - spent), "daily_budget": daily,
           "days_to_go": max((start - today).days, 0)}
    if status == "during":
        today_spent = firefly.money(sum(r["amount"] for r in rows if r["date"] == today.isoformat()))
        left_days = (end - today).days + 1
        out["today_spent"] = today_spent
        out["today_allowance"] = firefly.money((budget - (spent - today_spent)) / left_days)
        out["projected"] = firefly.money(booked + onsite / day * days)
    out["ahead"] = firefly.money(onsite - (budget - booked) / days * day) if status != "before" else 0.0  # > 0: spending faster than planned
    per_day: dict[str, float] = {}
    for r in rows:
        if not r["booked"]:
            per_day[r["date"]] = per_day.get(r["date"], 0) + r["amount"]
    series, total = [], 0.0
    for i in range(days):
        date = (start + dt.timedelta(days=i)).isoformat()
        total += per_day.get(date, 0)
        series.append({"date": date, "target": firefly.money((budget - booked) / days * (i + 1)),
                       "spent": firefly.money(total) if i < day else None})
    out["series"] = series
    cats: dict[str, float] = {}
    for r in rows:
        name = r["category"] or firefly.UNCATEGORISED
        cats[name] = cats.get(name, 0) + r["amount"]
    out["categories"] = sorted(([n, firefly.money(v)] for n, v in cats.items() if v > 0), key=lambda c: -c[1])
    out["rows"] = rows
    return out


def piggy_progress(name: str) -> dict | None:
    if not name:
        return None
    for piggy in firefly.api_all("/piggy-banks"):
        attr = piggy["attributes"]
        if attr["name"] == name:
            return {"name": name, "saved": firefly.money(attr["current_amount"]), "target": firefly.money(attr["target_amount"])}
    return None


def trip_data() -> dict:
    cfg = read_trip()
    if cfg is None:
        return {"configured": False}
    in_trip = transactions.range_transactions(cfg["start"].isoformat(), cfg["end"].isoformat())
    tagged = transactions.tagged_transactions(cfg["tag"]) if cfg["tag"] else []
    out = figures(cfg, count_rows(cfg, in_trip, tagged), dt.date.today())
    out["piggy"] = piggy_progress(cfg["piggy"])
    return out
