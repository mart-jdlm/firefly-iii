"""Avenir: a savings and investment strategy built from the Firefly III figures and a small profile.

The strategy follows the usual order of personal-finance planning, each step fed before the next:
  1. dated projects (piggy banks with a deadline, e.g. the trip) get what they need per month;
  2. the emergency reserve (months of spending, more when income is irregular) on the livrets;
  3. the home down payment (deposit + notary fees), invested more cautiously as the date nears;
  4. the long term (financial independence: the capital that pays the spending, 4 % rule style),
     on the PEA in world equity ETFs for a dynamic profile.
The monthly savings change with the phases of the profile (internship now, a job later).

Everything is computed here so the page and the assistant show the same figures: a diagnosis, the
steps with their dates, the split of this month's savings, a Monte Carlo projection (market returns and
irregular months), stress tests, and the recommended actions. The profile is edited on the page and
kept in DATA_FILE (same writable mount as the trip).
"""

import datetime as dt
import json
import math
import os
import random
import re
import statistics

import figures
import firefly
import goals
import invest
import ttlcache


DATA_FILE = os.environ.get("AVENIR_DATA", "/data/avenir.json")

# Regulated savings ceilings (versements) and the PEA ceiling, France 2026.
CAPS = {"livret_jeune": 1600, "livret_a": 22950, "ldds": 12000, "pea": 150000}

NOTARY = 0.075  # notary fees on an existing home, share of the price

RISKS = ("prudent", "equilibre", "dynamique")

EQUITY = {"prudent": 0.3, "equilibre": 0.6, "dynamique": 1.0}   # long-term money in equities

RESERVE_SHARE = {"prudent": 1.0, "equilibre": 0.85, "dynamique": 0.7}  # while the reserve fills, the rest starts the PEA

SITUATIONS = {"stage": "Stage / études", "cdi": "CDI", "cdd": "CDD / intérim", "independant": "Indépendant"}

DEFAULTS = {
    "birth_year": None, "situation": "stage", "job_start": None, "job_net": None, "spend_after": None,
    "risk": "dynamique", "emergency_months": None, "monthly": None,
    "home_enabled": True, "home_price": None, "home_year": None, "home_down_pct": 10,
    "fi_enabled": True, "fi_spending": None, "fi_rate": 3.5,
    "rate_livret": 1.7, "rate_pea": 6.0, "volatility": 16.0, "inflation": 2.0, "horizon": 30,
}

RUNS = 300

RESERVE_NAME = re.compile(r"matelas|s[ée]curit[ée]|urgence|pr[ée]caution|r[ée]serve", re.I)


# ---------- profile ----------

def read_profile() -> dict:
    try:
        with open(DATA_FILE, encoding="utf-8") as f:
            raw = json.load(f)
    except FileNotFoundError:
        raw = {}
    except ValueError as e:
        raise ValueError("Le fichier du profil Avenir est illisible") from e
    if not isinstance(raw, dict):
        raw = {}
    return {**DEFAULTS, **{k: v for k, v in raw.items() if k in DEFAULTS}}


def _num(value, low: float, high: float, name: str, integer: bool = False):
    if value in (None, ""):
        return None
    try:
        n = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{name} : nombre attendu") from None
    if not math.isfinite(n) or not low <= n <= high:
        raise ValueError(f"{name} : entre {low:g} et {high:g}")
    return int(round(n)) if integer else round(n, 2)


def _month(value, name: str):
    if value in (None, ""):
        return None
    try:
        dt.datetime.strptime(str(value), "%Y-%m")
    except ValueError:
        raise ValueError(f"{name} : mois AAAA-MM attendu") from None
    return str(value)


def clean_profile(body: dict) -> dict:
    """The profile fields of a form or of the assistant, checked; absent fields keep their value."""
    year = dt.date.today().year
    p = read_profile()
    checks = {
        "birth_year": lambda v: _num(v, 1940, year - 14, "Année de naissance", True),
        "situation": lambda v: v if v in SITUATIONS else (_ for _ in ()).throw(ValueError("Situation inconnue")),
        "job_start": lambda v: _month(v, "Début de l'emploi"),
        "job_net": lambda v: _num(v, 0, 50000, "Salaire net attendu"),
        "spend_after": lambda v: _num(v, 0, 50000, "Dépenses après l'embauche"),
        "risk": lambda v: v if v in RISKS else (_ for _ in ()).throw(ValueError("Profil de risque inconnu")),
        "emergency_months": lambda v: _num(v, 0, 24, "Mois de réserve"),
        "monthly": lambda v: _num(v, 0, 50000, "Épargne mensuelle"),
        "home_enabled": bool, "fi_enabled": bool,
        "home_price": lambda v: _num(v, 10000, 5000000, "Prix du logement"),
        "home_year": lambda v: _num(v, year, year + 40, "Année d'achat", True),
        "home_down_pct": lambda v: _num(v, 0, 100, "Apport") if v not in (None, "") else 10,
        "fi_spending": lambda v: _num(v, 0, 50000, "Dépenses visées"),
        "fi_rate": lambda v: _num(v, 2, 6, "Taux de retrait") or 3.5,
        "rate_livret": lambda v: _num(v, 0, 10, "Taux des livrets") if v not in (None, "") else 1.7,
        "rate_pea": lambda v: _num(v, -5, 15, "Rendement du PEA") if v not in (None, "") else 6.0,
        "volatility": lambda v: _num(v, 0, 40, "Volatilité") if v not in (None, "") else 16.0,
        "inflation": lambda v: _num(v, 0, 10, "Inflation") if v not in (None, "") else 2.0,
        "horizon": lambda v: _num(v, 5, 50, "Horizon", True) or 30,
    }
    for key, check in checks.items():
        if key in body:
            p[key] = check(body[key])
    return p


def save_profile(body: dict) -> dict:
    profile = clean_profile(body.get("profile") if isinstance(body.get("profile"), dict) else body)
    os.makedirs(os.path.dirname(DATA_FILE) or ".", exist_ok=True)
    tmp = DATA_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(profile, f, ensure_ascii=False, indent=1)
    os.replace(tmp, DATA_FILE)
    return {"profile": profile}


ACTIONS = {"save": save_profile}


# ---------- the situation today ----------

def add_months(day: dt.date, n: int) -> str:
    y, m = divmod(day.year * 12 + day.month - 1 + n, 12)
    return f"{y}-{m + 1:02d}"


def months_between(today: dt.date, month: str) -> int:
    y, m = map(int, month[:7].split("-"))
    return (y * 12 + m) - (today.year * 12 + today.month)


def stats(months: list[dict]) -> dict:
    """Income, spending and savings of the last 12 complete months."""
    done = months[:-1][-12:]
    earned = [m["earned"] for m in done]
    spent = [m["spent"] for m in done]
    net = [e - s for e, s in zip(earned, spent)]
    mean_in = statistics.fmean(earned) if earned else 0
    cv = statistics.pstdev(earned) / mean_in if len(earned) > 1 and mean_in > 0 else 0
    return {
        "months": len(done), "income_mean": firefly.money(mean_in),
        "income_median": firefly.money(statistics.median(earned)) if earned else 0,
        "income_min": firefly.money(min(earned)) if earned else 0, "income_max": firefly.money(max(earned)) if earned else 0,
        "income_cv": round(cv, 2), "spend_median": firefly.money(statistics.median(spent)) if spent else 0,
        "spend_mean": firefly.money(statistics.fmean(spent)) if spent else 0,
        "net_mean": firefly.money(statistics.fmean(net)) if net else 0,
        "net_median": firefly.money(statistics.median(net)) if net else 0,
        "net_std": firefly.money(statistics.pstdev(net)) if len(net) > 1 else 0,
        "negative_months": sum(1 for n in net if n < 0),
        "savings_rate": round(sum(net) / sum(earned), 3) if sum(earned) > 0 else 0,
        "series": [{"month": m["month"], "earned": firefly.money(e), "spent": firefly.money(s)} for m, e, s in zip(done, earned, spent)],
    }


def accounts(last: dict) -> dict:
    """Balances by envelope, from the account names."""
    out = {"livret_jeune": 0.0, "livret_a": 0.0, "ldds": 0.0, "other_savings": 0.0, "pea": 0.0}
    for a in last.get("accounts", []):
        name, bal = a["name"].casefold(), a["balance"]
        if a["group"] == "investissements":
            out["pea" if "pea" in name else "other_savings"] += bal
        elif a["group"] == "epargne":
            key = ("livret_jeune" if "jeune" in name else "livret_a" if "livret a" in name
                   else "ldds" if "ldds" in name or "développement durable" in name else "other_savings")
            out[key] += bal
    return {k: firefly.money(v) for k, v in out.items()}


def round10(x: float) -> float:
    return float(max(0, int(round(x / 10.0)) * 10))


# ---------- the plan's parameters ----------

def reserve_months(profile: dict, st: dict) -> float:
    if profile["emergency_months"] is not None:
        return float(profile["emergency_months"])
    base = 3 if profile["situation"] == "cdi" else 4 if profile["situation"] in ("stage", "cdd") else 6
    return base + (1 if st["income_cv"] > 0.4 else 0)


def build_params(profile: dict, st: dict, envelopes: dict, piggies: list[dict], last: dict, today: dt.date) -> dict:
    infl = profile["inflation"] / 100
    spend_now = st["spend_median"]
    cap_now = profile["monthly"] if profile["monthly"] is not None else round10(max(st["net_median"], 0))
    job_at = months_between(today, profile["job_start"]) if profile["job_start"] else None
    if job_at is not None and job_at < 1:
        job_at = 1
    spend_after = profile["spend_after"] if profile["spend_after"] is not None else round10(spend_now * 1.25)
    cap_after = round10(profile["job_net"] - spend_after) if profile["job_net"] else cap_now
    projects = []
    for g in piggies:
        if g.get("deadline") and g["status"] != "reached" and g["deadline"] >= today.isoformat():
            projects.append({"name": g["name"], "target": g["target"], "balance": g["balance"],
                             "month": max(1, months_between(today, g["deadline"]))})
    savings = sum(envelopes[k] for k in ("livret_jeune", "livret_a", "ldds", "other_savings"))
    in_projects = min(savings, sum(p["balance"] for p in projects))
    months_res = reserve_months(profile, st)
    reserve_target = round10(months_res * spend_now)
    free = savings - in_projects
    reserve0 = min(free, reserve_target)
    home = None
    if profile["home_enabled"] and profile["home_price"] and profile["home_year"]:
        target = profile["home_price"] * (profile["home_down_pct"] / 100 + NOTARY)
        home = {"target_today": firefly.money(target), "month": max(1, (profile["home_year"] - today.year) * 12 + 6 - today.month),
                "price": profile["home_price"]}
    fi_spend = profile["fi_spending"] or (spend_after if profile["job_net"] else spend_now)
    fi = {"spending": fi_spend, "target_today": firefly.money(fi_spend * 12 / (profile["fi_rate"] / 100))} if profile["fi_enabled"] else None
    horizon = int(profile["horizon"])
    if profile["birth_year"]:
        horizon = max(5, min(horizon, 70 - (today.year - profile["birth_year"])))
    return {
        "months": horizon * 12, "infl": infl, "spend_now": spend_now, "spend_after": spend_after,
        "cap_now": cap_now, "cap_after": cap_after, "job_at": job_at,
        "noise_now": st["net_std"] * 0.5, "noise_after": st["net_std"] * 0.2,
        "projects": projects, "reserve_months": months_res, "reserve_target": reserve_target,
        "reserve0": reserve0, "lt_livret0": free - reserve0, "projects0": in_projects,
        "pea0": envelopes["pea"], "has_life": any(a["name"].startswith(firefly.LIFE_PREFIX) for a in last.get("accounts", [])), "fixed": last.get("courant", 0) + last.get("dettes", 0),
        "home": home, "fi": fi, "risk": profile["risk"],
        "rl": (1 + profile["rate_livret"] / 100) ** (1 / 12) - 1,
        "mu": math.log(1 + profile["rate_pea"] / 100) / 12,
        "sigma": profile["volatility"] / 100 / math.sqrt(12),
    }


# ---------- the monthly split and the simulation ----------

def capacity(p: dict, t: int) -> float:
    after = p["job_at"] is not None and t >= p["job_at"]
    return (p["cap_after"] if after else p["cap_now"]) * (1 + p["infl"]) ** ((t - 1) / 12)


def spending(p: dict, t: int) -> float:
    after = p["job_at"] is not None and t >= p["job_at"]
    return (p["spend_after"] if after else p["spend_now"]) * (1 + p["infl"]) ** ((t - 1) / 12)


def home_equity_share(p: dict, t: int) -> float:
    """Glide path: all in equities 8 years or more before buying, none in the last 2 years."""
    years = (p["home"]["month"] - t) / 12
    return max(0.0, min(1.0, (years - 2) / 6)) * EQUITY[p["risk"]]


def allocate(p: dict, s: dict, t: int, amount: float) -> dict:
    """Where one month's savings go, in the strategy's order. s is the simulation state."""
    flows = {"projects": {}, "reserve": 0.0, "home": 0.0, "long_term": 0.0}
    left = amount
    for i, pr in enumerate(p["projects"]):
        if t <= pr["month"] and left > 0:
            need = max(0.0, (pr["target"] - s["proj"][i]) / (pr["month"] - t + 1))
            give = min(left, need)
            flows["projects"][pr["name"]] = give
            left -= give
    reserve_target = p["reserve_months"] * spending(p, t)
    gap = reserve_target - s["reserve"]
    if gap > 0 and left > 0:
        share = 1.0 if s["reserve"] < spending(p, t) else RESERVE_SHARE[p["risk"]]
        give = min(gap, left * share)
        flows["reserve"] = give
        left -= give
    full = s["reserve"] + flows["reserve"] >= reserve_target - 1
    if p["home"] and not s["bought"] and full and left > 0:
        target = p["home"]["target_today"] * (1 + p["infl"]) ** (t / 12)
        need = max(0.0, (target - s["home"]) / max(1, p["home"]["month"] - t + 1))
        give = min(left, need)
        flows["home"] = give
        left -= give
    flows["long_term"] = max(0.0, left)
    return flows


def start_state(p: dict) -> dict:
    proj, left = [], p["projects0"]
    for pr in p["projects"]:
        take = min(left, pr["balance"])
        proj.append(take)
        left -= take
    return {"reserve": p["reserve0"], "proj": proj, "lt_l": p["lt_livret0"], "lt_p": p["pea0"],
            "home": 0.0, "house": 0.0, "bought": False}


def simulate(p: dict, rng: random.Random | None = None, shock: dict | None = None) -> dict:
    """One path, month by month. rng None = median markets and steady savings."""
    s = start_state(p)
    eq_lt = EQUITY[p["risk"]]
    rl, mu, sigma = p["rl"], p["mu"], p["sigma"]
    shock = shock or {}
    out = {"nw": [], "reserve_full": None, "home_month": None, "home_on_time": None, "home_at_date": None,
           "fi_month": None, "projects": {}}
    nw0 = p["fixed"] + s["reserve"] + sum(s["proj"]) + s["lt_l"] + s["lt_p"]
    out["nw"].append(nw0)
    for t in range(1, p["months"] + 1):
        z = rng.gauss(0, 1) if rng else 0.0
        req = math.exp(mu + sigma * z) * shock.get(t, 1.0) - 1
        s["reserve"] *= 1 + rl
        s["proj"] = [b * (1 + rl) for b in s["proj"]]
        s["lt_l"] *= 1 + rl
        s["lt_p"] *= 1 + req
        if p["home"] and not s["bought"]:
            eq = home_equity_share(p, t)
            s["home"] *= 1 + eq * req + (1 - eq) * rl
        amount = capacity(p, t)
        if rng:
            noise = p["noise_after"] if p["job_at"] is not None and t >= p["job_at"] else p["noise_now"]
            amount += rng.gauss(0, noise) * (1 + p["infl"]) ** (t / 12)
        if amount < 0:
            need = -amount
            for key in ("reserve", "lt_l", "lt_p", "home"):
                take = min(need, s[key])
                s[key] -= take
                need -= take
        else:
            f = allocate(p, s, t, amount)
            for i, pr in enumerate(p["projects"]):
                s["proj"][i] += f["projects"].get(pr["name"], 0)
            s["reserve"] += f["reserve"]
            s["home"] += f["home"]
            s["lt_p"] += f["long_term"] * eq_lt
            s["lt_l"] += f["long_term"] * (1 - eq_lt)
        for i, pr in enumerate(p["projects"]):
            if t == pr["month"]:  # the project happens: its money is spent
                out["projects"][pr["name"]] = s["proj"][i] >= pr["target"] * 0.98
                s["proj"][i] = 0.0
        if out["reserve_full"] is None and s["reserve"] >= p["reserve_months"] * spending(p, t) - 1:
            out["reserve_full"] = t
        if p["home"] and not s["bought"]:
            target = p["home"]["target_today"] * (1 + p["infl"]) ** (t / 12)
            if t == p["home"]["month"]:
                out["home_at_date"] = s["home"] / target
            if t >= p["home"]["month"] and s["home"] >= target:
                out["home_month"], out["home_on_time"] = t, t == p["home"]["month"]
                s["bought"] = True
                # the deposit becomes home equity (the fees are gone), kept flat: a prudent view
                share_fees = NOTARY / (NOTARY + max(0.001, target / (p["home"]["price"] * (1 + p["infl"]) ** (t / 12)) - NOTARY))
                s["house"] = s["home"] * (1 - share_fees)
                s["home"] = 0.0
        if p["fi"] and out["fi_month"] is None:
            if s["lt_l"] + s["lt_p"] >= p["fi"]["target_today"] * (1 + p["infl"]) ** (t / 12):
                out["fi_month"] = t
        out["nw"].append(p["fixed"] + s["reserve"] + sum(s["proj"]) + s["lt_l"] + s["lt_p"] + s["home"] + s["house"])
    if p["home"] and out["home_on_time"] is None:
        out["home_on_time"] = False
    out["state"] = s
    return out


def pct(values: list[float], q: float) -> float:
    v = sorted(values)
    if not v:
        return 0.0
    k = (len(v) - 1) * q
    lo, hi = math.floor(k), math.ceil(k)
    return v[lo] + (v[hi] - v[lo]) * (k - lo)


def monte_carlo(p: dict, runs: int = RUNS) -> dict:
    rng = random.Random(42)
    paths = [simulate(p, rng) for _ in range(runs)]
    years = p["months"] // 12
    band = []
    for y in range(years + 1):
        vals = [r["nw"][y * 12] for r in paths]
        deflate = (1 + p["infl"]) ** y
        band.append({"year": y, "p10": round(pct(vals, .1)), "p50": round(pct(vals, .5)), "p90": round(pct(vals, .9)),
                     "p10r": round(pct(vals, .1) / deflate), "p50r": round(pct(vals, .5) / deflate), "p90r": round(pct(vals, .9) / deflate)})

    def months_q(key):
        got = [r[key] for r in paths if r[key] is not None]
        if not got:
            return {"share": 0.0, "p10": None, "p50": None, "p90": None}
        full = got + [None] * (runs - len(got))
        order = sorted(full, key=lambda m: math.inf if m is None else m)
        return {"share": round(len(got) / runs, 3), **{k: order[int((runs - 1) * q)] for k, q in (("p10", .1), ("p50", .5), ("p90", .9))}}
    out = {"band": band, "reserve": months_q("reserve_full"), "fi": months_q("fi_month"), "home": months_q("home_month")}
    if p["home"]:
        out["home"]["on_time"] = round(sum(1 for r in paths if r["home_on_time"]) / runs, 3)
        out["home"]["at_date_p50"] = round(pct([r["home_at_date"] or 0 for r in paths], .5), 3)
    out["projects"] = {pr["name"]: round(sum(1 for r in paths if r["projects"].get(pr["name"])) / runs, 3) for pr in p["projects"]}
    return out


# ---------- what it means ----------

def when(today: dt.date, months: int | None) -> str | None:
    return add_months(today, months) if months is not None else None


def stress_tests(p: dict, today: dt.date) -> list[dict]:
    def run(q, shock=None):
        r = simulate(q, None, shock)
        return {"reserve": when(today, r["reserve_full"]), "home": when(today, r["home_month"]),
                "fi": when(today, r["fi_month"]), "nw10": round(r["nw"][min(120, len(r["nw"]) - 1)])}
    base = run(p)
    tests = [("base", "Scénario central", "rendement moyen, épargne régulière", p, None),
             ("crash", "Krach de 30 % dans un an", "actions −30 % puis retour au rythme normal", p, {13: 0.7}),
             ("late_job", "Emploi 6 mois plus tard", "6 mois de plus à l'épargne actuelle", {**p, "job_at": (p["job_at"] or 1) + 6} if p["job_at"] else None, None),
             ("spend", "Dépenses +10 %", "épargne réduite d'autant", {**p, "cap_now": max(0, p["cap_now"] - p["spend_now"] * .1),
                                                                                                "cap_after": max(0, p["cap_after"] - p["spend_after"] * .1),
                                                                                                "spend_now": p["spend_now"] * 1.1, "spend_after": p["spend_after"] * 1.1}, None),
             ("plus100", "+100 € par mois", "épargne supplémentaire", {**p, "cap_now": p["cap_now"] + 100, "cap_after": p["cap_after"] + 100}, None)]
    out = []
    for key, name, detail, q, shock in tests:
        if q is None:
            continue
        r = base if key == "base" else run(q, shock)
        out.append({"key": key, "name": name, "detail": detail, **r})
    return out


def fi_sensitivity(p: dict, today: dt.date) -> list[dict]:
    """FI date and 10-year net worth with more savings each month (for the levers)."""
    out = []
    for extra in (0, 25, 50, 100, 200, 300):
        r = simulate({**p, "cap_now": p["cap_now"] + extra, "cap_after": p["cap_after"] + extra})
        out.append({"extra": extra, "fi_month": r["fi_month"], "nw10": round(r["nw"][min(120, len(r["nw"]) - 1)])})
    return out


def grade(value, good, warn, higher=True) -> str:
    if value is None:
        return "info"
    if higher:
        return "good" if value >= good else "warn" if value >= warn else "bad"
    return "good" if value <= good else "warn" if value <= warn else "bad"


def diagnosis(st: dict, p: dict, envelopes: dict, nw_months: list[dict]) -> dict:
    reserve_cover = p["reserve0"] / p["spend_now"] if p["spend_now"] else None
    total = sum(envelopes.values()) or 1
    rows = [
        {"key": "rate", "name": "Taux d'épargne", "value": st["savings_rate"], "fmt": "pct", "grade": grade(st["savings_rate"], .15, .05),
         "detail": "Part des revenus épargnée, 12 mois. Repère : 15 % et plus."},
        {"key": "reserve", "name": "Réserve de sécurité", "value": round(reserve_cover, 1) if reserve_cover is not None else None, "fmt": "months",
         "grade": grade(reserve_cover, p["reserve_months"], 1), "detail": f"Épargne libre en mois de dépenses. Cible : {p['reserve_months']:g}."},
        {"key": "stability", "name": "Régularité des revenus", "value": st["income_cv"], "fmt": "cv", "grade": grade(st["income_cv"], .2, .4, higher=False),
         "detail": f"Revenus de {firefly.money(st['income_min']):.0f} à {firefly.money(st['income_max']):.0f} € par mois, 12 mois."},
        {"key": "red", "name": "Mois dans le rouge", "value": st["negative_months"], "fmt": "count", "grade": grade(st["negative_months"], 1, 3, higher=False),
         "detail": "Dépenses supérieures aux revenus, sur 12 mois."},
        {"key": "invested", "name": "Part investie", "value": round(envelopes["pea"] / total, 3), "fmt": "pct", "grade": "info",
         "detail": "Part de l'épargne placée en actions (PEA)."},
    ]
    weights = {"rate": 30, "reserve": 30, "stability": 15, "red": 25}
    score = round(sum(w * {"good": 1, "warn": .5, "bad": 0, "info": .5}[next(r["grade"] for r in rows if r["key"] == k)] for k, w in weights.items()))
    nw = [m["net_worth"]["total"] for m in nw_months[:-1]]
    growth = firefly.money(nw[-1] - nw[-13]) if len(nw) >= 13 else None
    return {"score": score, "rows": rows, "net_worth": firefly.money(nw_months[-1]["net_worth"]["total"]), "growth_12m": growth}


def recommendations(profile: dict, st: dict, p: dict, envelopes: dict, now: dict, mc: dict, pea: dict | None, today: dt.date) -> list[dict]:
    """Short, factual lines: a title and one line of figures. No advice prose."""
    recs = []

    def add(level, title, why, key):
        recs.append({"level": level, "title": title, "why": why, "key": key})
    m = lambda x: f"{round(x):,} €".replace(",", " ")
    months = ["", "janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août", "septembre", "octobre", "novembre", "décembre"]
    parts = [f"{k} {m(v)}" for k, v in now["projects"].items() if v >= 1]
    if now["reserve"] >= 1:
        parts.append(f"réserve {m(now['reserve'])}")
    if now["home"] >= 1:
        parts.append(f"apport {m(now['home'])}")
    if now["long_term"] >= 1:
        parts.append(f"PEA {m(now['long_term'])}")
    if parts:
        add("now", "Virement automatique à chaque rentrée d'argent", "Ce mois-ci : " + " · ".join(parts) + ".", "auto")
    for pr in p["projects"]:
        prob = mc["projects"].get(pr["name"], 0)
        if prob < .6:
            missing = pr["target"] - pr["balance"]
            add("now", f"{pr['name']} : financement insuffisant",
                f"Reste {m(missing)} en {pr['month']} mois, soit {m(missing / pr['month'])} par mois pour une capacité de {m(p['cap_now'])}.", "project")
    if p["reserve0"] < p["reserve_target"]:
        eta = when(today, mc["reserve"]["p50"])
        add("now", f"Réserve de sécurité : {m(p['reserve0'])} sur {m(p['reserve_target'])}",
            f"Objectif de {p['reserve_months']:g} mois de dépenses ({m(p['spend_now'])} par mois)"
            + (f" · complète vers {months[int(eta[5:7])]} {eta[:4]}" if eta else "") + ".", "reserve")
    if envelopes["livret_jeune"] >= CAPS["livret_jeune"] - 1:
        closes = f" Fermeture le 31 décembre {profile['birth_year'] + 25}." if profile["birth_year"] else " Année de naissance non renseignée."
        add("info", "Livret Jeune au plafond", "Les nouveaux versements vont sur le Livret A." + closes, "lj")
    livrets = envelopes["livret_a"] + envelopes["livret_jeune"]
    if livrets > CAPS["livret_a"] - 3000:
        add("soon", "LDDS à ouvrir", f"Livret A proche du plafond ({m(CAPS['livret_a'])}) ; LDDS : même taux, jusqu'à {m(CAPS['ldds'])}.", "ldds")
    first = min((pea or {}).get("contributions", {}) or {"": None}) or None
    if envelopes["pea"] < 100 or not (pea or {}).get("positions"):
        add("now" if p["reserve0"] >= p["spend_now"] else "soon", "PEA : versements mensuels sur un ETF monde",
            "ETF MSCI World ou ACWI éligible au PEA, capitalisant, frais sous 0,3 % par an."
            + (f" Montant prévu : {m(now['long_term'])} par mois." if now["long_term"] >= 1 else ""), "pea")
    if first:
        y, mo = map(int, first.split("-"))
        add("info", f"PEA : 5 ans en {months[mo]} {y + 5}", "Gains exonérés d'impôt sur le revenu après 5 ans, prélèvements sociaux restants.", "pea5")
    if profile["situation"] != "cdi" and not profile["job_net"]:
        add("soon", "Salaire net après le stage non renseigné", "Nécessaire pour prévoir l'épargne à l'embauche.", "job")
    elif profile["job_net"] and profile["situation"] != "cdi":
        rate = p["cap_after"] / profile["job_net"] if profile["job_net"] else 0
        add("soon", f"Épargne à l'embauche : {m(p['cap_after'])} par mois ({rate:.0%} du net)", "Virement à fixer dès le premier salaire.", "job")
    if st["income_cv"] > .4:
        add("info", "Revenus irréguliers",
            f"De {m(st['income_min'])} à {m(st['income_max'])} par mois (médiane {m(st['income_median'])}). Excédent des bons mois vers la réserve.", "smooth")
    if p["home"]:
        h = mc["home"]
        chance = round(h.get("on_time", 0) * 100)
        add("soon" if h.get("on_time", 0) < .6 else "info",
            f"Apport résidence : {m(p['home']['target_today'])} en {profile['home_year']} ({chance} % de chances)",
            f"{profile['home_down_pct']:g} % d'apport et {NOTARY:.1%} de frais de notaire sur {m(p['home']['price'])}.", "home")
    elif profile["home_enabled"]:
        add("soon", "Résidence : prix et année non renseignés", "Nécessaires pour calculer l'apport.", "home")
    if p["fi"]:
        f = mc["fi"]
        age = (lambda mo: f" ({int(today.year + mo / 12) - profile['birth_year']} ans)" if profile["birth_year"] and mo else "")
        if f["p50"]:
            add("info", f"Indépendance financière : {add_months(today, f['p50'])[:4]}{age(f['p50'])}",
                f"Capital visé {m(p['fi']['target_today'])} (euros d'aujourd'hui), retrait {profile['fi_rate']:g} % par an. "
                f"Fourchette {add_months(today, f['p10'])[:4] if f['p10'] else '?'} à {add_months(today, f['p90'])[:4] if f['p90'] else 'au-delà de l\'horizon'}.", "fi")
        else:
            add("info", "Indépendance financière : hors horizon",
                f"Capital visé {m(p['fi']['target_today'])}, non atteint en {p['months'] // 12} ans au rythme actuel.", "fi")
    if p["reserve0"] >= p["reserve_target"] and not p.get("has_life"):
        add("later", "Assurance vie sans frais d'entrée", "Fiscalité allégée après 8 ans ; complète le PEA.", "av")
    order = {"now": 0, "soon": 1, "info": 2, "later": 3}
    return sorted(recs, key=lambda r: order[r["level"]])


def headline(p: dict, now: dict, mc: dict, today: dt.date) -> str:
    """One line for the assistant and the e-mail; the page itself no longer shows it."""
    total = sum(now["projects"].values()) + now["reserve"] + now["home"] + now["long_term"]
    first = next(iter(now["projects"]), None)
    if first and now["projects"][first] >= total * .5:
        focus = f"priorité : {first}, puis réserve"
    elif now["reserve"] >= total * .5:
        focus = "priorité : réserve de sécurité"
    elif now["home"] > now["long_term"]:
        focus = "priorité : apport résidence"
    else:
        focus = "priorité : long terme (PEA)"
    after = f" · {round(p['cap_after'])} € par mois dès {add_months(today, p['job_at'])}" if p["job_at"] else ""
    return f"Épargne de {round(p['cap_now'])} € par mois, {focus}{after}"


def plan_data(today: dt.date | None = None) -> dict:
    today = today or dt.date.today()
    profile = read_profile()
    data = ttlcache.cached("data24", lambda: figures.build(24))
    gl = ttlcache.cached("goals", goals.goals_data)
    try:
        pea = ttlcache.cached("pea", invest.pea_data)
    except Exception:
        pea = None
    months = data["months"]
    last = months[-1]["net_worth"]
    st = stats(months)
    envelopes = accounts(last)
    piggies = [g for g in gl["goals"] if g["kind"] == "piggy"]
    p = build_params(profile, st, envelopes, piggies, last, today)
    now = allocate(p, start_state(p), 1, capacity(p, 1))
    later = None
    if p["job_at"]:
        base = simulate({**p, "months": p["job_at"]})
        later = allocate(p, base["state"], p["job_at"], capacity(p, p["job_at"]))
    mc = monte_carlo(p)
    steps = []
    for pr in p["projects"]:
        steps.append({"key": "project", "name": pr["name"], "target": pr["target"], "current": pr["balance"], "date": add_months(today, pr["month"]),
                      "monthly": firefly.money(now["projects"].get(pr["name"], 0)), "where": "Livret A (tirelire)", "chance": mc["projects"].get(pr["name"])})
    steps.append({"key": "reserve", "name": "Réserve de sécurité", "target": p["reserve_target"], "current": firefly.money(p["reserve0"]),
                  "date": when(today, mc["reserve"]["p50"]), "monthly": firefly.money(now["reserve"]), "where": "Livret A, Livret Jeune, LDDS",
                  "months": p["reserve_months"]})
    if p["home"]:
        steps.append({"key": "home", "name": "Apport résidence principale", "target": p["home"]["target_today"], "current": 0,
                      "date": when(today, p["home"]["month"]), "monthly": firefly.money(now["home"] if now["home"] else (later or {}).get("home", 0)),
                      "where": "PEA puis livrets à l'approche", "chance": mc["home"].get("on_time"), "realistic": when(today, mc["home"]["p50"])})
    elif profile["home_enabled"]:
        steps.append({"key": "home", "name": "Apport résidence principale", "missing": True})
    if p["fi"]:
        steps.append({"key": "fi", "name": "Indépendance financière", "target": p["fi"]["target_today"], "current": firefly.money(p["lt_livret0"] + p["pea0"]),
                      "date": when(today, mc["fi"]["p50"]), "range": [when(today, mc["fi"]["p10"]), when(today, mc["fi"]["p90"])],
                      "monthly": firefly.money(now["long_term"]), "where": "PEA, ETF monde" if p["risk"] == "dynamique" else "PEA et livrets",
                      "chance": mc["fi"]["share"]})
    hist = [{"month": m["month"], "nw": firefly.money(m["net_worth"]["total"])} for m in months[-12:]]
    return {
        "profile": profile, "situations": SITUATIONS, "today": today.isoformat(),
        "headline": headline(p, now, mc, today),
        "capacity": {"now": p["cap_now"], "after": p["cap_after"] if p["job_at"] else None, "job_start": profile["job_start"],
                     "spend_now": p["spend_now"], "spend_after": p["spend_after"], "suggested": round10(max(st["net_median"], 0)),
                     "mean": st["net_mean"], "median": st["net_median"]},
        "split_now": {"projects": {k: firefly.money(v) for k, v in now["projects"].items()}, **{k: firefly.money(now[k]) for k in ("reserve", "home", "long_term")}},
        "split_after": {"projects": {k: firefly.money(v) for k, v in later["projects"].items()}, **{k: firefly.money(later[k]) for k in ("reserve", "home", "long_term")}} if later else None,
        "stats": st, "envelopes": envelopes, "caps": CAPS,
        "diagnosis": diagnosis(st, p, envelopes, months),
        "steps": steps, "projection": mc, "history": hist,
        "stress": stress_tests(p, today), "sensitivity": fi_sensitivity(p, today),
        "recommendations": recommendations(profile, st, p, envelopes, now, mc, pea, today),
        "assumptions": {"rate_livret": profile["rate_livret"], "rate_pea": profile["rate_pea"], "volatility": profile["volatility"],
                        "inflation": profile["inflation"], "runs": RUNS, "years": p["months"] // 12, "notary": NOTARY},
    }
