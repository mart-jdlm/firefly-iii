"""Trip budget: what a trip has cost so far against a fixed budget, from Firefly III transactions.

Several trips are kept side by side in the file ({"trips": [...]}); a file holding a single trip, the
older form, is read as a list of one. The functions below work on the "selected" trip: the one the
request names, else the next one to leave. `room` says how much money can go into a trip.

A trip is described by a small JSON object, for instance
{"name": "Japon", "start": "2027-01-29", "end": "2027-02-19", "budget": 3000, "tag": "japon", "piggy": "Projet japon"}.
Everything is edited from the page and kept in DATA_FILE, the one file the dashboard writes; until
something is saved, the read-only TRIP_FILE (patrimoine/voyage.json) is used as the starting point.
A transaction counts toward the trip when it is a withdrawal dated within the trip (recurring bills
left out, they are not the trip's), or when it carries the tag, whatever its date: that is how
flights, hotels and activities booked before leaving are included. A tagged deposit is a refund.

Optional "enveloppes" split the budget: [{"name": "Hébergement", "budget": 750, "tags": ["japon-hotel"],
"categories": []}, ...]. An expense goes to the first envelope whose tags it carries, else to the first
envelope listing its Firefly III category, else to "Non classé". Envelope tags count like the main tag.

The same file keeps the plan: the stays (place, check-in, check-out, total price, the Firefly III payments that paid them), from which
it counts the nights booked and paid out of the trip's nights, the booking envelopes kept open and the
transactions taken out of the trip (a purchase at home made during the trip). A
booking envelope (flights…) is settled as soon as something is paid in it, unless it is kept open: its
unused budget is then no longer expected, so it is not asked to be saved.
"""

import contextvars
import datetime as dt
import json
import os
import re
import unicodedata
import urllib.parse
import uuid

import figures as money_figures
import firefly
import goals
import plan as strategy
import transactions
import ttlcache


TRIP_FILE = os.environ.get("TRIP_FILE", "/patrimoine/voyage.json")

MAX_DAYS = 365

MAX_TRIPS = 30

# the trip the current request is about (its id), None for the default one
SELECTED: contextvars.ContextVar[str | None] = contextvars.ContextVar("trip", default=None)

UNSORTED = "Non classé"

DATA_FILE = os.environ.get("TRIP_DATA", "/data/voyage.json")

PLAN_FILE = os.environ.get("TRIP_PLAN", "/data/voyage-plan.json")  # where older versions kept the stays

MAX_ENVELOPES = 20

LODGING = re.compile(r"h[ée]bergement|h[ôo]tel|logement|nuit", re.I)


def slug(text: str) -> str:
    """"Hébergement" -> "hebergement": a tag name from a name."""
    t = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "-", t).strip("-")[:30]


def load_all() -> list[dict]:
    """Every trip as stored, each with its "id": the dashboard's own file once something was saved, else the read-only
    seed (with the stays an older version kept apart)."""
    try:
        with open(DATA_FILE, encoding="utf-8") as f:
            raw = json.load(f)
    except FileNotFoundError:
        raw = None
    except ValueError as e:
        raise ValueError("Le fichier du voyage est illisible") from e
    if raw is not None:
        if not isinstance(raw, dict):
            raise ValueError("Le fichier du voyage est illisible")
        if "trips" in raw:
            return [t for t in raw["trips"] if isinstance(t, dict) and t.get("id")]
        return [] if raw.get("deleted") else [{**raw, "id": str(raw.get("id") or "t1")}]
    try:
        with open(TRIP_FILE, encoding="utf-8") as f:
            raw = json.load(f)
    except FileNotFoundError:
        return []
    except ValueError as e:
        raise ValueError("voyage.json illisible") from e
    if not isinstance(raw, dict):
        raise ValueError("voyage.json invalide")
    raw = dict(raw)
    try:
        with open(PLAN_FILE, encoding="utf-8") as f:
            old = json.load(f)
        if isinstance(old, dict) and old.get("trip") == f"{str(raw.get('name') or 'Voyage').strip()[:60]}|{raw.get('start')}":
            raw.setdefault("stays", old.get("stays") or [])
            raw.setdefault("open", old.get("open") or [])
    except (OSError, ValueError):
        pass
    return [{**raw, "id": str(raw.get("id") or "t1")}]


def default_id(trips: list[dict], today: dt.date) -> str | None:
    """The next trip to leave (or the one under way), else the one that ended last."""
    now = today.isoformat()
    ahead = [t for t in trips if str(t.get("end")) >= now]
    if ahead:
        return min(ahead, key=lambda t: str(t.get("start")))["id"]
    return max(trips, key=lambda t: str(t.get("end")))["id"] if trips else None


def load_raw() -> dict | None:
    """The selected trip as stored, None when there is no trip."""
    trips = load_all()
    wanted = SELECTED.get() or default_id(trips, dt.date.today())
    raw = next((t for t in trips if t["id"] == wanted), None)
    if raw is None and SELECTED.get():
        raise ValueError("Voyage introuvable")
    return raw


def other_trips() -> list[dict]:
    """The other trips, checked; a broken one is left out."""
    mine = (load_raw() or {}).get("id")
    out = []
    for raw in load_all():
        if raw["id"] != mine:
            try:
                out.append({**clean_trip(raw), "id": raw["id"]})
            except (ValueError, TypeError, AttributeError):
                continue
    return out


def tags_of(cfg: dict) -> set[str]:
    return {t for t in [cfg["tag"], *(t for e in cfg["envelopes"] for t in e["tags"])] if t}


def clean_trip(raw: dict) -> dict:
    """The validated trip; ValueError with a message saying what is wrong."""
    try:
        start, end = dt.date.fromisoformat(str(raw["start"])), dt.date.fromisoformat(str(raw["end"]))
    except (KeyError, TypeError, ValueError):
        raise ValueError("Dates du voyage invalides (AAAA-MM-JJ)") from None
    past = end < dt.date.today()  # a trip already over may have no budget: only its cost matters
    try:
        budget = round(float(str(raw.get("budget") or (0 if past else "")).replace(",", ".").replace(" ", "")), 2)
    except (TypeError, ValueError):
        raise ValueError("Budget invalide") from None
    name = " ".join(str(raw.get("name") or "Voyage").split())[:60]
    if end < start:
        raise ValueError("Le retour doit être après le départ")
    if (end - start).days + 1 > MAX_DAYS:
        raise ValueError(f"Un voyage dure {MAX_DAYS} jours au plus")
    if not 0 <= budget < 10_000_000 or (budget == 0 and not past) or budget != budget:
        raise ValueError("Le budget doit être un montant positif")
    envelopes = []
    for e in raw.get("enveloppes") or []:
        envelopes.append(clean_envelope(e))
    names = [e["name"].casefold() for e in envelopes]
    if len(set(names)) < len(names):
        raise ValueError("Deux enveloppes portent le même nom")
    if len(envelopes) > MAX_ENVELOPES:
        raise ValueError(f"{MAX_ENVELOPES} enveloppes au plus")
    tag = str(raw.get("tag") or "").strip()[:40]
    return {"name": name, "start": start, "end": end, "budget": budget, "envelopes": envelopes,
            "tag": tag, "piggy": str(raw.get("piggy") or "").strip()[:60]}


def clean_envelope(e) -> dict:
    if not isinstance(e, dict):
        raise ValueError("Enveloppe invalide")
    name = " ".join(str(e.get("name") or "").split())[:40]
    if not name or name.casefold() == UNSORTED.casefold():
        raise ValueError("Il faut un nom d'enveloppe")
    try:
        budget = round(float(str(e.get("budget", "")).replace(",", ".").replace(" ", "")), 2)
    except (TypeError, ValueError):
        raise ValueError(f"Budget invalide pour « {name} »") from None
    if not 0 <= budget < 10_000_000 or budget != budget:
        raise ValueError(f"Budget invalide pour « {name} »")
    tags = e.get("tags") or []
    if isinstance(tags, str):
        tags = tags.split(",")
    tags = list(dict.fromkeys(str(t).strip()[:40] for t in tags if str(t).strip()))
    categories = list(dict.fromkeys(str(c) for c in e.get("categories") or [] if str(c).strip()))
    if len(tags) > 10 or len(categories) > 30:
        raise ValueError("Trop d'étiquettes ou de catégories")
    kind = {"reservation": "booking", "sur place": "onsite"}.get(e.get("type"), e.get("kind"))
    return {"name": name, "budget": budget, "tags": tags, "categories": categories,
            "nights": bool(e.get("nuits", e.get("nights"))), "kind": kind if kind in ("booking", "onsite") else None}


def read_trip() -> dict | None:
    """The validated trip, or None when there is none."""
    raw = load_raw()
    if raw is None:
        return None
    try:
        return clean_trip(raw)
    except ValueError as e:
        raise ValueError(f"Voyage invalide : {e}") from e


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


def envelope_of(cfg: dict, row: dict) -> str:
    for e in cfg["envelopes"]:
        if set(e["tags"]) & set(row.get("tags") or []):
            return e["name"]
    for e in cfg["envelopes"]:
        if row["category"] in e["categories"]:
            return e["name"]
    return UNSORTED


def envelope_kind(e: dict) -> str:
    """"booking" (flights, hotels: paid once, often before leaving) or "onsite" (meals, transport:
    spent day by day), as chosen on the page; else "booking" for an envelope filled only by tags,
    "onsite" for one that takes Firefly III categories."""
    if e.get("kind") in ("booking", "onsite"):
        return e["kind"]
    return "booking" if e["tags"] and not e["categories"] else "onsite"


def lodging_envelope(cfg: dict) -> str | None:
    """The envelope the stays belong to: the one marked "nuits": true, else the first whose name
    says accommodation."""
    marked = [e["name"] for e in cfg["envelopes"] if e.get("nights")]
    named = [e["name"] for e in cfg["envelopes"] if LODGING.search(e["name"])]
    return (marked or named or [None])[0]


# ---------- the plan: stays, open envelopes, transactions left out ----------

def read_plan(cfg: dict) -> dict:
    """The plan of the trip; empty when there is none or it cannot be read. A bad stay is skipped,
    never the others."""
    try:
        raw = load_raw() or {}
    except ValueError:
        raw = {}
    stays = []
    for s in raw.get("stays") or []:
        try:
            stays.append(clean_stay(s, cfg, strict=False))
        except (KeyError, TypeError, ValueError, AttributeError):
            continue
    names = {e["name"] for e in cfg["envelopes"]}
    program = []
    for i in raw.get("program") or []:
        try:
            program.append(clean_item(i))
        except (TypeError, ValueError, AttributeError):
            continue
    excluded = []
    for i in raw.get("excluded") or []:
        try:
            excluded.append(int(i))
        except (TypeError, ValueError):
            continue
    return {"stays": stays, "open": [str(n) for n in raw.get("open") or [] if str(n) in names],
            "excluded": sorted(set(excluded)), "program": program}


def write_all(cfg: dict, plan: dict) -> None:
    """The trip and its plan, atomically: a crash never leaves half a file."""
    raw = {"name": cfg["name"], "start": cfg["start"].isoformat(), "end": cfg["end"].isoformat(),
           "budget": cfg["budget"], "tag": cfg["tag"], "piggy": cfg["piggy"],
           "enveloppes": [{"name": e["name"], "budget": e["budget"], "tags": e["tags"], "categories": e["categories"],
                           **({"nuits": True} if e.get("nights") else {}),
                           **({"type": {"booking": "reservation", "onsite": "sur place"}[e["kind"]]} if e.get("kind") else {})}
                          for e in cfg["envelopes"]],
           "stays": plan.get("stays", []), "open": plan.get("open", []), "excluded": plan.get("excluded", []),
           "program": plan.get("program", [])}
    write_raw(raw)


def write_raw(raw: dict) -> None:
    """Puts the selected trip back among the others (a new id is added at the end)."""
    trips = load_all()
    wanted = SELECTED.get() or default_id(trips, dt.date.today()) or "t1"
    raw = {**raw, "id": wanted}
    if any(t["id"] == wanted for t in trips):
        write_file([raw if t["id"] == wanted else t for t in trips])
    else:
        write_file(trips + [raw])


def write_file(trips: list[dict]) -> None:
    os.makedirs(os.path.dirname(DATA_FILE) or ".", exist_ok=True)
    tmp = DATA_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"trips": trips}, f, ensure_ascii=False, indent=1)
    os.replace(tmp, DATA_FILE)


def clean_stay(s: dict, cfg: dict, strict: bool = True) -> dict:
    """A stay as kept. `strict` (a save) also wants it within a week of the trip; a stay already
    saved is kept when the trip's dates move, and shows as nights outside the trip."""
    place = " ".join(str(s.get("place") or "").split())
    if not 1 <= len(place) <= 60:
        raise ValueError("Il faut un lieu (60 caractères au plus)")
    try:
        checkin, checkout = dt.date.fromisoformat(str(s["checkin"])), dt.date.fromisoformat(str(s["checkout"]))
    except (KeyError, ValueError):
        raise ValueError("Dates d'arrivée et de départ invalides") from None
    if checkout <= checkin:
        raise ValueError("Le départ doit être après l'arrivée")
    if strict and (checkin < cfg["start"] - dt.timedelta(days=7) or checkout > cfg["end"] + dt.timedelta(days=7)):
        raise ValueError("Ce séjour est en dehors du voyage")
    try:
        price = round(float(str(s.get("price", "")).replace(",", ".").replace(" ", "")), 2)
    except ValueError:
        raise ValueError("Prix invalide") from None
    if not 0 <= price <= 100_000 or price != price:
        raise ValueError("Prix invalide")
    payments = sorted({int(p) for p in s.get("payments") or []})
    return {"id": str(s.get("id") or uuid.uuid4().hex[:12]), "place": place, "checkin": checkin.isoformat(),
            "checkout": checkout.isoformat(), "price": price, "on_site": bool(s.get("on_site")), "payments": payments}


def stays_view(cfg: dict, plan: dict, rows: list[dict]) -> dict:
    """Each stay with its nights, what is paid (its linked payments) and what is still due, and the
    trip's nights one by one: which stay covers it and whether that stay is paid."""
    by_id = {int(r["id"]): r for r in rows}
    stays = []
    for s in sorted(plan["stays"], key=lambda s: (s["checkin"], s["place"])):
        paid = firefly.money(sum(by_id[p]["amount"] for p in s["payments"] if p in by_id))
        due = firefly.money(max(s["price"] - paid, 0))
        nights = (dt.date.fromisoformat(s["checkout"]) - dt.date.fromisoformat(s["checkin"])).days
        stays.append({**s, "nights": nights, "paid": paid, "due": due,
                      "per_night": firefly.money(s["price"] / nights) if nights else None,
                      "status": "paid" if due < 0.5 else "partial" if paid > 0 else "unpaid",
                      "missing_payments": [p for p in s["payments"] if p not in by_id]})
    night_list = []
    for i in range((cfg["end"] - cfg["start"]).days):  # the nights of the trip: from the first day to the eve of the last
        date = (cfg["start"] + dt.timedelta(days=i)).isoformat()
        mine = [s for s in stays if s["checkin"] <= date < s["checkout"]]
        night_list.append({"date": date, "stay": mine[0]["id"] if mine else None, "place": mine[0]["place"] if mine else None,
                           "status": mine[0]["status"] if mine else "none", "double": len(mine) > 1})
    covered = sum(1 for n in night_list if n["stay"])
    paid_nights = sum(1 for n in night_list if n["status"] == "paid")
    gaps, run = [], None  # uncovered nights as ranges [first, last]
    for n in night_list:
        if n["stay"] is None:
            run = [n["date"], n["date"]] if run is None else [run[0], n["date"]]
        elif run:
            gaps.append(run); run = None
    if run:
        gaps.append(run)
    outside = sum(max((min(dt.date.fromisoformat(s["checkout"]), cfg["start"]) - dt.date.fromisoformat(s["checkin"])).days, 0)
                  + max((dt.date.fromisoformat(s["checkout"]) - max(dt.date.fromisoformat(s["checkin"]), cfg["end"])).days, 0)
                  for s in stays)
    return {"stays": stays, "nights": night_list, "total": len(night_list), "covered": covered, "paid": paid_nights,
            "gaps": gaps, "doubles": [n["date"] for n in night_list if n["double"]], "outside": outside,
            "price": firefly.money(sum(s["price"] for s in stays)), "due": firefly.money(sum(s["due"] for s in stays)),
            "linked": sorted({p for s in stays for p in s["payments"]})}


def clean_item(i: dict) -> dict:
    """One thing of the programme: a day, what, and what it should cost (optional)."""
    title = " ".join(str(i.get("title") or "").split())
    if not 1 <= len(title) <= 80:
        raise ValueError("Il faut un intitulé (80 caractères au plus)")
    try:
        date = dt.date.fromisoformat(str(i["date"]))
    except (KeyError, ValueError):
        raise ValueError("Date invalide") from None
    try:
        price = round(float(str(i.get("price") or 0).replace(",", ".").replace(" ", "")), 2)
    except ValueError:
        raise ValueError("Prix invalide") from None
    if not 0 <= price <= 100_000:
        raise ValueError("Prix invalide")
    return {"id": str(i.get("id") or uuid.uuid4().hex[:12]), "date": date.isoformat(), "title": title, "price": price}


# ---------- the figures ----------

def figures(cfg: dict, rows: list[dict], today: dt.date, plan: dict | None = None) -> dict:
    """What the page shows. Without envelopes, everything not booked before leaving is spending on
    the spot. With envelopes, the daily allowance only comes from the "onsite" envelopes (plus the
    part of the budget in no envelope): an unbooked hotel is not money to spend each day.

    `forecast` is what the trip should cost in the end: what is spent, plus for each envelope what
    is still expected (nothing for a settled booking, the stays' unpaid part and the budget of the
    nights not booked yet for the accommodation, the rest of the budget for anything else)."""
    plan = {"stays": [], "open": [], "excluded": [], **(plan or {})}
    left_out = set(plan["excluded"])  # taken out of the trip on the page: shown apart, never counted
    excluded = [r for r in rows if int(r["id"]) in left_out]
    rows = [r for r in rows if int(r["id"]) not in left_out]
    start, end, budget = cfg["start"], cfg["end"], cfg["budget"]
    days = (end - start).days + 1
    for r in rows:
        r["envelope"] = envelope_of(cfg, r)
    kinds = {e["name"]: envelope_kind(e) for e in cfg["envelopes"]}
    for r in rows:
        r["kind"] = "booked" if r["booked"] else kinds.get(r["envelope"], "onsite")
    booked = firefly.money(sum(r["amount"] for r in rows if r["booked"]))
    onsite = firefly.money(sum(r["amount"] for r in rows if not r["booked"]))
    spent = firefly.money(booked + onsite)
    status = "before" if today < start else "after" if today > end else "during"
    day = 0 if status == "before" else days if status == "after" else (today - start).days + 1
    lodging = stays_view(cfg, plan, rows)
    lodging_name = lodging_envelope(cfg)

    per_env = {}
    for e in cfg["envelopes"] + [{"name": UNSORTED, "budget": 0.0, "tags": [], "categories": []}]:
        mine = [r for r in rows if r["envelope"] == e["name"]]
        per_env[e["name"]] = (firefly.money(sum(r["amount"] for r in mine if r["booked"])),
                              firefly.money(sum(r["amount"] for r in mine if not r["booked"])))
    unplanned = firefly.money(budget - sum(e["budget"] for e in cfg["envelopes"]))

    def expected(e: dict) -> tuple[float, str]:
        """What envelope e should still cost, and why: "settled", "stays", "budget" or "over"."""
        e_spent = sum(per_env[e["name"]])
        if status == "after":
            return 0.0, "settled"
        if e["name"] == lodging_name and lodging["stays"]:
            linked = set(lodging["linked"])
            loose = sum(r["amount"] for r in rows if r["envelope"] == e["name"] and int(r["id"]) not in linked)
            rest = max(e["budget"] - lodging["price"] - loose, 0) if lodging["covered"] < lodging["total"] else 0
            return firefly.money(lodging["due"] + rest), "stays"
        # one hotel paid does not cover every night: the accommodation is settled by its stays, not by a payment
        if envelope_kind(e) == "booking" and e_spent > 0 and e["name"] not in plan["open"] and e["name"] != lodging_name:
            return 0.0, "settled"
        return firefly.money(max(e["budget"] - e_spent, 0)), "budget" if e_spent <= e["budget"] else "over"

    if cfg["envelopes"]:
        expect = {e["name"]: expected(e) for e in cfg["envelopes"]}
        to_book = firefly.money(sum(v for n, (v, _) in expect.items() if kinds[n] == "booking"))
        pool = sum(max(e["budget"] - per_env[e["name"]][0], 0) for e in cfg["envelopes"] if envelope_kind(e) == "onsite")
        pool = firefly.money(pool + max(unplanned, 0))
        daily_rows = [r for r in rows if r["kind"] == "onsite"]
        still = sum(v for v, _ in expect.values()) + (max(unplanned - sum(r["amount"] for r in rows if r["envelope"] == UNSORTED), 0) if status != "after" else 0)
    else:
        expect = {}
        to_book, pool = 0.0, firefly.money(budget - booked)
        daily_rows = [r for r in rows if not r["booked"]]
        still = max(budget - spent, 0) if status != "after" else 0
    still = firefly.money(still)
    daily = firefly.money(pool / days)  # what each day on the spot may cost
    daily_spent = firefly.money(sum(r["amount"] for r in daily_rows))

    out = {"configured": True, "name": cfg["name"], "start": start.isoformat(), "end": end.isoformat(), "days": days,
           "day": day, "status": status, "tag": cfg["tag"], "budget": budget, "booked": booked, "onsite": onsite,
           "spent": spent, "remaining": firefly.money(budget - spent), "daily_budget": daily, "daily_pool": pool,
           "daily_spent": daily_spent, "to_book": to_book, "still": still, "forecast": firefly.money(spent + still),
           "days_to_go": max((start - today).days, 0), "lodging": {**lodging, "envelope": lodging_name}}
    if status == "during":
        today_spent = firefly.money(sum(r["amount"] for r in daily_rows if r["date"] == today.isoformat()))
        out["today_spent"] = today_spent
        out["today_allowance"] = firefly.money((pool - (daily_spent - today_spent)) / ((end - today).days + 1))
        # what is spent, the days left at the same daily pace, and the bookings still expected
        out["projected"] = firefly.money(spent + daily_spent / day * (days - day) + to_book)
    out["ahead"] = firefly.money(daily_spent - pool / days * day) if status != "before" else 0.0  # > 0: spending faster than planned
    per_day: dict[str, float] = {}
    for r in daily_rows:
        per_day[r["date"]] = per_day.get(r["date"], 0) + r["amount"]
    series, total = [], 0.0
    for i in range(days):
        date = (start + dt.timedelta(days=i)).isoformat()
        total += per_day.get(date, 0)
        series.append({"date": date, "day": firefly.money(per_day.get(date, 0)) if i < day else None,
                       "target": firefly.money(pool / days * (i + 1)),
                       "spent": firefly.money(total) if i < day else None,
                       "projected": firefly.money(total + daily_spent / day * (i + 1 - day)) if status == "during" and i + 1 >= day else None})
    out["series"] = series
    cats: dict[str, float] = {}
    for r in rows:
        name = r["category"] or firefly.UNCATEGORISED
        cats[name] = cats.get(name, 0) + r["amount"]
    out["categories"] = sorted(([n, firefly.money(v)] for n, v in cats.items() if v > 0), key=lambda c: -c[1])
    linked = {p: s["place"] for s in lodging["stays"] for p in s["payments"]}
    for r in rows:
        r["stay"] = linked.get(int(r["id"]))
    out["rows"] = rows
    out["excluded"] = excluded
    out["program"] = sorted(plan.get("program", []), key=lambda i: i["date"])  # same day: in the order added
    out["envelope_names"] = [e["name"] for e in cfg["envelopes"]]
    out["piggy_name"] = cfg["piggy"]
    if cfg["envelopes"]:
        envelopes = []
        for e in cfg["envelopes"] + [{"name": UNSORTED, "budget": 0.0, "tags": [], "categories": []}]:
            e_booked, e_onsite = per_env[e["name"]]
            if e["name"] == UNSORTED and not (e_booked or e_onsite):
                continue
            kind = envelope_kind(e) if e["name"] != UNSORTED else "onsite"
            item = {"name": e["name"], "kind": kind, "budget": e["budget"], "booked": e_booked, "onsite": e_onsite,
                    "spent": firefly.money(e_booked + e_onsite), "lodging": e["name"] == lodging_name,
                    "tags": e["tags"], "categories": e["categories"], "nights": bool(e.get("nights"))}
            item["left"] = firefly.money(e["budget"] - item["spent"])
            item["expected"], item["state"] = expect.get(e["name"], (0.0, "budget"))
            item["open"] = e["name"] in plan["open"]
            if kind == "onsite" and e["budget"]:
                item["per_day"] = firefly.money(max(e["budget"] - e_booked, 0) / days)
                if status == "during":
                    item["projected"] = firefly.money(e_booked + e_onsite / day * days)
            envelopes.append(item)
        out["envelopes"] = envelopes
        out["unplanned"] = unplanned
    return out


def piggy_progress(name: str) -> dict | None:
    if not name:
        return None
    for piggy in firefly.api_all("/piggy-banks"):
        attr = piggy["attributes"]
        if attr["name"] == name:
            return {"name": name, "saved": firefly.money(attr["current_amount"]), "target": firefly.money(attr["target_amount"])}
    return None


def months_until(today: dt.date, start: dt.date) -> int:
    """Pay days left before departure: one per month change, at least one."""
    return max((start.year - today.year) * 12 + start.month - today.month, 1)


def funding(out: dict, piggy: dict | None, cfg: dict, today: dt.date) -> dict:
    """Is the money ready? What the trip will still cost (`still`: nothing more for what is settled),
    what the piggy bank holds for it, what is missing and, before departure, how much to put aside
    each month."""
    to_pay = firefly.money(max(out.get("still", out["budget"] - out["spent"]), 0))
    saved = piggy["saved"] if piggy else None
    missing = firefly.money(max(to_pay - (saved or 0), 0)) if piggy else None
    per_month = (firefly.money(missing / months_until(today, cfg["start"]))
                 if missing and today < cfg["start"] else None)
    return {"to_pay": to_pay, "saved": saved, "missing": missing, "per_month": per_month,
            "months": months_until(today, cfg["start"]) if today < cfg["start"] else 0}


def money_room(*, liquid: float, reserve: float, reserved: float, saved: float, spent: float, coming: float,
               committed: float, months: int) -> dict:
    """How much can go into a trip. `liquid`: current and savings accounts, debts taken off;
    `reserve`: the safety cushion, never counted; `reserved`: piggy banks of other purposes;
    `saved`: this trip's piggy bank; `coming`: what should be saved before leaving; `committed`:
    what trips leaving earlier still need. Trips before this one are served first, out of the
    coming savings, then out of the free savings.
    `easy` uses only what is paid, set aside and still to be saved; `most` adds the free savings."""
    free = max(liquid - reserve - reserved - saved, 0)
    left = max(coming - committed, 0)
    free = max(free - max(committed - coming, 0), 0)
    easy = spent + saved + left
    return {"spent": firefly.money(spent), "saved": firefly.money(saved), "coming": firefly.money(coming),
            "free": firefly.money(free), "committed": firefly.money(committed), "reserve": firefly.money(reserve),
            "reserved": firefly.money(reserved), "months": months, "easy": firefly.money(easy),
            "most": firefly.money(easy + free)}


def room(start: dt.date, today: dt.date, spent: float = 0.0, piggy: str = "", others: list[dict] | None = None) -> dict:
    """`money_room` for a trip leaving on `start`, from the accounts, the piggy banks and the savings
    pace of the strategy page. `others`: the other trips (every one of them for a new trip)."""
    months = ttlcache.cached("data24", lambda: money_figures.build(24))["months"]
    last = months[-1]["net_worth"]
    st = strategy.stats(months)
    p = strategy.build_params(strategy.read_profile(), st, strategy.accounts(last), [], last, today)
    pay_days = months_until(today, start) if start > today else 0
    coming = sum(strategy.capacity(p, t) for t in range(1, pay_days + 1))
    piggies = {x["attributes"]["name"]: firefly.money(x["attributes"]["current_amount"])
               for x in firefly.api_all("/piggy-banks") if x["attributes"]["active"]}
    cushion = sum(v for n, v in piggies.items() if strategy.RESERVE_NAME.search(n) and n != piggy)
    reserved = sum(v for n, v in piggies.items() if not strategy.RESERVE_NAME.search(n) and n != piggy)
    committed = 0.0
    for other in others if others is not None else []:
        if today <= other["end"] and other["start"] <= start:
            token = SELECTED.set(other["id"])
            try:
                view = figures(other, trip_rows(other), today, read_plan(other))
            finally:
                SELECTED.reset(token)
            committed += max(view["still"] - piggies.get(other["piggy"], 0), 0)
    out = money_room(liquid=last["courant"] + last["epargne"] + last["dettes"],
                      reserve=max(p["reserve_target"], cushion), reserved=reserved,
                      saved=piggies.get(piggy, 0), spent=spent, coming=coming, committed=committed, months=pay_days)
    return {**out, "month_spend": st["spend_median"]}


def trip_list(today: dt.date) -> list[dict]:
    out = []
    for raw in load_all():
        try:
            cfg = clean_trip(raw)
        except (ValueError, TypeError, AttributeError):
            continue
        out.append({"id": raw["id"], "name": cfg["name"], "start": cfg["start"].isoformat(), "end": cfg["end"].isoformat(),
                    "budget": cfg["budget"], "status": "before" if today < cfg["start"] else "after" if today > cfg["end"] else "during"})
    return sorted(out, key=lambda t: (t["status"] == "after", t["start"]))


def history() -> dict:
    """Every trip already over (or under way), most recent first, with what it cost all told: to see
    what trips add up to."""
    today = dt.date.today()
    out = []
    for raw in load_all():
        try:
            cfg = clean_trip(raw)
        except (ValueError, TypeError, AttributeError):
            continue
        if cfg["start"] > today:
            continue
        token = SELECTED.set(raw["id"])
        try:
            view = figures(cfg, trip_rows(cfg), today, read_plan(cfg))
        finally:
            SELECTED.reset(token)
        days = (min(cfg["end"], today) - cfg["start"]).days + 1
        out.append({"id": raw["id"], "name": cfg["name"], "start": cfg["start"].isoformat(), "end": cfg["end"].isoformat(),
                    "days": days, "spent": view["spent"], "per_day": firefly.money(view["spent"] / days),
                    "categories": view["categories"]})
    return {"trips": sorted(out, key=lambda t: t["start"], reverse=True)}


def trip_data(trip_id: str | None = None) -> dict:
    token = SELECTED.set(trip_id or None)
    try:
        today = dt.date.today()
        try:
            cfg = read_trip()
        except ValueError:
            if not trip_id:
                raise
            SELECTED.set(None)  # a trip deleted elsewhere: show the default one
            cfg = read_trip()
        if cfg is None:
            return {"configured": False, "trips": []}
        others = other_trips()
        out = figures(cfg, trip_rows(cfg), today, read_plan(cfg))
        out["id"] = load_raw()["id"]
        out["trips"] = trip_list(today)
        out["piggy"] = piggy_progress(cfg["piggy"])
        out["funding"] = funding(out, out["piggy"], cfg, today)
        if out["status"] == "before":
            out["room"] = room(cfg["start"], today, out["spent"], cfg["piggy"], others)
        return out
    finally:
        SELECTED.reset(token)


def room_for(start: str) -> dict:
    """What a new trip leaving on `start` could cost (for the creation form)."""
    day = dt.date.fromisoformat(start)
    today = dt.date.today()
    trips = []
    for raw in load_all():
        try:
            trips.append({**clean_trip(raw), "id": raw["id"]})
        except (ValueError, TypeError, AttributeError):
            continue
    return room(day, today, others=trips)


def trip_rows(cfg: dict) -> list[dict]:
    in_trip = transactions.range_transactions(cfg["start"].isoformat(), cfg["end"].isoformat())
    # a booking for another trip paid during this one is not this trip's
    foreign = set().union(*(tags_of(t) for t in other_trips()), set()) - tags_of(cfg)
    in_trip = [r for r in in_trip if not foreign & set(r.get("tags") or [])]
    tags = list(dict.fromkeys(t for t in [cfg["tag"], *(t for e in cfg["envelopes"] for t in e["tags"])] if t))
    tagged_by_id = {}
    for tag in tags:
        for row in transactions.tagged_transactions(tag):
            tagged_by_id.setdefault(row["id"], row)
    return count_rows(cfg, in_trip, list(tagged_by_id.values()))


# ---------- writes (POST /api/trip) ----------

def configured() -> dict:
    cfg = read_trip()
    if cfg is None:
        raise ValueError("Aucun voyage défini")
    return cfg


def rename_tag(old: str, new: str) -> None:
    """Renames a Firefly III tag, so the transactions that carry it follow. Nothing to do when the
    old tag was never used."""
    if not old or not new or old == new:
        return
    tags = {t["attributes"]["tag"]: t["id"] for t in firefly.api_all("/tags")}
    if old not in tags:
        return
    if new in tags:
        raise ValueError(f"L'étiquette « {new} » existe déjà dans Firefly III : choisis-en une autre")
    firefly.api_write("PUT", f"/tags/{urllib.parse.quote(str(tags[old]))}", {"tag": new})


def save_trip(body: dict) -> dict:
    """Creates a trip or changes the selected one's name, dates, budget, tag and piggy bank; its
    envelopes and plan stay. A changed tag is renamed in Firefly III, so the tagged bookings keep
    counting. With "reset" (or when there is no trip yet): a new trip, added beside the others.
    With "piggy_account": the piggy bank is created, its target the budget."""
    try:
        old = read_trip()
    except ValueError:
        old = None  # a broken file: saving the form repairs it
    reset = bool(body.get("reset")) or old is None
    raw = {"name": body.get("name"), "start": body.get("start"), "end": body.get("end"), "budget": body.get("budget"),
           "tag": body.get("tag"), "piggy": body.get("piggy"), "enveloppes": [] if old is None else [
               {**e, "nuits": e["nights"]} for e in old["envelopes"]]}  # clean_envelope reads "kind" too
    cfg = clean_trip(raw)
    if not str(body.get("name") or "").strip():
        raise ValueError("Il faut un nom de voyage")
    cfg["tag"] = cfg["tag"] or slug(cfg["name"]) or "voyage"
    if any(c in cfg["tag"] for c in '",'):
        raise ValueError("L'étiquette ne peut contenir ni virgule ni guillemet")
    trips = load_all()
    mine = None if reset else load_raw()["id"]
    if reset and len(trips) >= MAX_TRIPS:
        raise ValueError(f"{MAX_TRIPS} voyages au plus : supprime un ancien")
    for raw_other in trips:
        if raw_other["id"] == mine:
            continue
        try:
            other = clean_trip(raw_other)
        except (ValueError, TypeError, AttributeError):
            continue
        if cfg["start"] <= other["end"] and cfg["end"] >= other["start"]:
            raise ValueError(f"Ces dates chevauchent le voyage « {other['name']} »")
        if cfg["tag"] in tags_of(other):
            raise ValueError(f"L'étiquette « {cfg['tag']} » sert déjà au voyage « {other['name']} »")
        if cfg["piggy"] and cfg["piggy"] == other["piggy"] and other["end"] >= dt.date.today():
            raise ValueError(f"La tirelire « {cfg['piggy']} » sert déjà au voyage « {other['name']} »")
    if cfg["piggy"]:
        names = {p["attributes"]["name"] for p in firefly.api_all("/piggy-banks")}
        if cfg["piggy"] not in names:
            if not body.get("piggy_account"):
                raise ValueError(f"Aucune tirelire nommée « {cfg['piggy']} »")
            goals.create_piggy({"name": cfg["piggy"], "target": cfg["budget"], "account": body["piggy_account"],
                                "date": (cfg["start"] - dt.timedelta(days=1)).isoformat()})
    if old is not None and not reset:
        rename_tag(old["tag"], cfg["tag"])
    kept = {"stays": [], "open": [], "excluded": []} if reset else read_plan(old)
    if reset:
        mine = uuid.uuid4().hex[:12]
    token = SELECTED.set(mine)
    try:
        write_all(cfg, kept)
    finally:
        SELECTED.reset(token)
    return {"tag": cfg["tag"], "id": mine}


def delete_trip(body: dict) -> None:
    """Forgets the selected trip on the page (Firefly III keeps every transaction and tag)."""
    configured()
    gone = load_raw()["id"]
    write_file([t for t in load_all() if t["id"] != gone])


def save_envelope(body: dict) -> dict:
    """Adds an envelope, or changes the one named "original": name, budget, tags (bookings paid
    once), Firefly III categories (spending on the spot), whether it holds the nights. An envelope
    with neither gets a tag of its own, so expenses can be put in it. One tag replaced by another
    is renamed in Firefly III."""
    cfg = configured()
    plan = read_plan(cfg)
    original = str(body.get("original") or "")
    names = [e["name"] for e in cfg["envelopes"]]
    if original and original not in names:
        raise ValueError("Enveloppe introuvable")
    env = clean_envelope({**body, "nuits": body.get("nights")})
    if any(n.casefold() == env["name"].casefold() and n != original for n in names):
        raise ValueError("Une enveloppe porte déjà ce nom")
    if not original and len(names) >= MAX_ENVELOPES:
        raise ValueError(f"{MAX_ENVELOPES} enveloppes au plus")
    if env["categories"]:
        known = set(transactions.taxonomy()["categories"])
        unknown = [c for c in env["categories"] if c not in known]
        if unknown:
            raise ValueError(f"Catégorie inconnue : {unknown[0]}")
    if any(c in t for t in env["tags"] for c in '",'):
        raise ValueError("Une étiquette ne peut contenir ni virgule ni guillemet")
    if not env["tags"] and not env["categories"]:
        env["tags"] = [f"{cfg['tag']}-{slug(env['name'])}".strip("-")]
    before = next((e for e in cfg["envelopes"] if e["name"] == original), None)
    if before and len(before["tags"]) == 1 and len(env["tags"]) == 1:
        rename_tag(before["tags"][0], env["tags"][0])
    if env["nights"]:
        for e in cfg["envelopes"]:
            e["nights"] = False
    if before:
        cfg["envelopes"][names.index(original)] = env
        plan["open"] = [env["name"] if n == original else n for n in plan["open"]]
    else:
        cfg["envelopes"].append(env)
    write_all(cfg, plan)
    return {"name": env["name"]}


def move_envelope(body: dict) -> None:
    """Up or down the list. Order matters: an expense goes to the first envelope that takes it."""
    cfg = configured()
    names = [e["name"] for e in cfg["envelopes"]]
    name, step = str(body.get("name") or ""), -1 if int(body.get("step") or 0) < 0 else 1
    if name not in names:
        raise ValueError("Enveloppe introuvable")
    i = names.index(name)
    j = i + step
    if 0 <= j < len(names):
        envs = cfg["envelopes"]
        envs[i], envs[j] = envs[j], envs[i]
        write_all(cfg, read_plan(cfg))


def delete_envelope(body: dict) -> None:
    cfg = configured()
    plan = read_plan(cfg)
    name = str(body.get("name") or "")
    if name not in {e["name"] for e in cfg["envelopes"]}:
        raise ValueError("Enveloppe introuvable")
    cfg["envelopes"] = [e for e in cfg["envelopes"] if e["name"] != name]
    plan["open"] = [n for n in plan["open"] if n != name]
    write_all(cfg, plan)


def trip_row(cfg: dict, journal: int) -> dict:
    row = next((r for r in trip_rows(cfg) if int(r["id"]) == journal), None)
    if row is None:
        raise ValueError("Cette transaction ne fait pas partie du voyage")
    return row


def assign(body: dict) -> None:
    """Puts an expense in an envelope, in Firefly III: the envelope's tag (and the trip's, so a
    booking made before leaving keeps counting) instead of another envelope's, or, for an envelope
    of categories, its first category."""
    cfg = configured()
    journal = int(body.get("id") or 0)
    target = next((e for e in cfg["envelopes"] if e["name"] == body.get("envelope")), None)
    if target is None:
        raise ValueError("Enveloppe introuvable")
    row = trip_row(cfg, journal)
    others = {t for e in cfg["envelopes"] for t in e["tags"]}
    tags = [t for t in row.get("tags") or [] if t not in others]
    tags += [t for t in [cfg["tag"], *target["tags"][:1]] if t and t not in tags]
    category = row["category"]
    if not target["tags"] and category not in target["categories"]:
        category = target["categories"][0]
    if envelope_of(cfg, {**row, "tags": tags, "category": category}) != target["name"]:
        raise ValueError(f"« {target['name']} » n'a pas d'étiquette qui lui soit propre : ajoute-lui en une")
    change = {"transaction_journal_id": str(journal), "tags": tags}
    if category != row["category"]:
        change["category_name"] = category
    firefly.api_write("PUT", f"/transactions/{row['group']}", {"apply_rules": False, "fire_webhooks": False, "transactions": [change]})


def exclude(body: dict) -> None:
    """Takes a transaction out of the trip (or puts it back): kept in Firefly III, no longer counted."""
    cfg = configured()
    plan = read_plan(cfg)
    journal = int(body.get("id") or 0)
    if body.get("excluded", True):
        trip_row(cfg, journal)
        if any(journal in s["payments"] for s in plan["stays"]):
            raise ValueError("Ce paiement est lié à un hébergement : retire-le d'abord de l'hébergement")
        plan["excluded"] = sorted(set(plan["excluded"]) | {journal})
    else:
        if journal not in plan["excluded"]:
            raise ValueError("Cette transaction n'est pas retirée du voyage")
        plan["excluded"] = [i for i in plan["excluded"] if i != journal]
    write_all(cfg, plan)


def attach(body: dict) -> None:
    """Puts a transaction already in Firefly III in the trip (a train paid weeks before, a friend
    paying their share back): it gets the trip's tag."""
    cfg = configured()
    journal = int(body.get("id") or 0)
    group = str(body.get("group") or "")
    if not group.isdigit():
        raise ValueError("Transaction introuvable")
    current = next((t for t in firefly.api(f"/transactions/{group}")["data"]["attributes"]["transactions"]
                    if int(t["transaction_journal_id"]) == journal), None)
    if current is None:
        raise ValueError("Transaction introuvable")
    if current["type"] not in ("withdrawal", "deposit"):
        raise ValueError("Un virement entre tes comptes n'est pas une dépense")
    if not cfg["tag"]:
        raise ValueError("Ce voyage n'a pas d'étiquette : enregistre-le d'abord")
    tags = list(dict.fromkeys([*(current.get("tags") or []), cfg["tag"]]))
    firefly.api_write("PUT", f"/transactions/{group}", {"apply_rules": False, "fire_webhooks": False,
                                                       "transactions": [{"transaction_journal_id": str(journal), "tags": tags}]})
    plan = read_plan(cfg)
    if journal in plan["excluded"]:
        plan["excluded"] = [i for i in plan["excluded"] if i != journal]
        write_all(cfg, plan)


def add_expense(body: dict) -> None:
    """Records an expense of the trip (cash, a payment the bank import will not bring), with the
    trip's tag and its envelope's."""
    cfg = configured()
    env = next((e for e in cfg["envelopes"] if e["name"] == body.get("envelope")), None)
    if body.get("envelope") and env is None:
        raise ValueError("Enveloppe introuvable")
    tags = [t for t in [cfg["tag"], *(env["tags"][:1] if env else [])] if t]
    category = str(body.get("category") or "").strip()
    if env and not env["tags"] and category not in env["categories"]:
        category = env["categories"][0]
    transactions.create_transaction({**body, "kind": "expense", "category": category}, tags=list(dict.fromkeys(tags)))


def save_stay(body: dict) -> dict:
    """Adds a stay, or replaces the one with the same id. Its payments must be expenses of the trip
    not already linked to another stay."""
    cfg = configured()
    plan = read_plan(cfg)
    stay = clean_stay(body, cfg)
    if body.get("id") and not any(s["id"] == stay["id"] for s in plan["stays"]):
        raise ValueError("Hébergement introuvable")
    others = [s for s in plan["stays"] if s["id"] != stay["id"]]
    if len(others) >= 60:
        raise ValueError("Trop d'hébergements")
    if stay["payments"]:
        known = {int(r["id"]) for r in trip_rows(cfg)} - set(plan["excluded"])
        if not set(stay["payments"]) <= known:
            raise ValueError("Ce paiement ne fait pas partie du voyage")
        taken = {p for s in others for p in s["payments"]}
        if set(stay["payments"]) & taken:
            raise ValueError("Ce paiement est déjà lié à un autre hébergement")
    plan["stays"] = others + [stay]
    write_all(cfg, plan)
    return {"id": stay["id"]}


def delete_stay(body: dict) -> None:
    cfg = configured()
    plan = read_plan(cfg)
    kept = [s for s in plan["stays"] if s["id"] != str(body.get("id"))]
    if len(kept) == len(plan["stays"]):
        raise ValueError("Hébergement introuvable")
    plan["stays"] = kept
    write_all(cfg, plan)


def save_item(body: dict) -> dict:
    """Adds a thing to the programme, or replaces the one with the same id."""
    cfg = configured()
    plan = read_plan(cfg)
    item = clean_item(body)
    if not cfg["start"].isoformat() <= item["date"] <= cfg["end"].isoformat():
        raise ValueError("Ce jour est en dehors du voyage")
    at = next((n for n, i in enumerate(plan["program"]) if i["id"] == item["id"]), None)
    if body.get("id") and at is None:
        raise ValueError("Activité introuvable")
    if at is None:
        if len(plan["program"]) >= 300:
            raise ValueError("Trop d'activités")
        plan["program"].append(item)
    else:
        plan["program"][at] = item
    write_all(cfg, plan)
    return {"item": item["id"]}


def delete_item(body: dict) -> None:
    cfg = configured()
    plan = read_plan(cfg)
    kept = [i for i in plan["program"] if i["id"] != str(body.get("id"))]
    if len(kept) == len(plan["program"]):
        raise ValueError("Activité introuvable")
    plan["program"] = kept
    write_all(cfg, plan)


def set_envelope(body: dict) -> None:
    """Keeps a booking envelope open (more to pay in it) or lets it be settled by what is paid."""
    cfg = configured()
    name = str(body.get("name") or "")
    if name not in {e["name"] for e in cfg["envelopes"]}:
        raise ValueError("Enveloppe inconnue")
    plan = read_plan(cfg)
    opened = [n for n in plan["open"] if n != name]
    if body.get("open"):
        opened.append(name)
    plan["open"] = opened
    write_all(cfg, plan)


# POST /api/trip actions, by the name of the function that does each
ACTIONS = {"save_trip": "save_trip", "delete_trip": "delete_trip", "save_envelope": "save_envelope",
           "move_envelope": "move_envelope", "delete_envelope": "delete_envelope", "assign": "assign",
           "exclude": "exclude", "add_expense": "add_expense", "save_stay": "save_stay",
           "delete_stay": "delete_stay", "envelope": "set_envelope",
           "save_item": "save_item", "delete_item": "delete_item", "attach": "attach"}

def run(action: str, body: dict):
    """Does `action` on the trip named by body["trip"] (the default one without it)."""
    token = SELECTED.set(str(body.get("trip") or "") or None)
    try:
        return globals()[ACTIONS[action]](body)
    finally:
        SELECTED.reset(token)


# these change Firefly III (tags, transactions, piggy banks): every cached figure is stale after them
FIREFLY_WRITES = {"save_trip", "save_envelope", "assign", "add_expense", "attach"}
