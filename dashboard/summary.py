"""The financial situation as plain text (Markdown), to paste into an AI chosen by the user.

Nothing is sent anywhere: the page shows the text and the user copies it. Bank labels carry other
people's names, so the transaction lines are a part of their own, left out unless asked for.
"""

import datetime as dt

import figures
import firefly
import goals
import invest
import plan
import transactions
import trip
import ttlcache

# (key, title in the dialog, ticked by default)
PARTS = [("comptes", "Comptes et patrimoine", True), ("flux", "Revenus et dépenses", True),
         ("budgets", "Budgets et abonnements", True), ("projets", "Tirelires et voyage", True),
         ("placements", "Placements", True), ("profil", "Profil et stratégie", True),
         ("operations", "Opérations des 60 derniers jours (libellés bancaires, avec des noms)", False)]
DEFAULT = [k for k, _, on in PARTS if on]
RECENT_DAYS = 60
MONTHS = ["", "janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août", "septembre",
          "octobre", "novembre", "décembre"]


def eur(x: float) -> str:
    text = f"{abs(x):,.2f}".replace(",", " ").replace(".", ",").removesuffix(",00")
    return ("-" if x < 0 and text != "0" else "") + text + " €"


def month_name(month: str) -> str:
    year, mon = month[:7].split("-")
    return f"{MONTHS[int(mon)]} {year}"


def day(date: str) -> str:
    d = dt.date.fromisoformat(date[:10])
    return f"{d.day} {MONTHS[d.month]} {d.year}"


def figures_data() -> dict:
    return ttlcache.cached("data24", lambda: figures.build(24))


def table(head: list[str], rows: list[list[str]]) -> list[str]:
    line = lambda cells: "| " + " | ".join(str(c).replace("|", "/") for c in cells) + " |"
    return [line(head), line(["---"] * len(head)), *(line(r) for r in rows)]


def accounts_part(today: dt.date) -> list[str]:
    months = figures_data()["months"]
    now = months[-1]["net_worth"]
    out = [f"Patrimoine net : {eur(now['total'])}."]
    if len(months) > 12:
        out.append(f"Il y a 12 mois : {eur(months[-13]['net_worth']['total'])}.")
    labels = {"courant": "Compte courant", "epargne": "Épargne", "investissements": "Placement", "dettes": "Dette"}
    out += table(["Compte", "Type", "Solde"], [[a["name"], labels[a["group"]], eur(a["balance"])]
                                               for a in now["accounts"] if a["balance"]])
    return out


def flows_part(today: dt.date) -> list[str]:
    months = figures_data()["months"]
    full = [m for m in months if m["month"] < today.isoformat()[:7]][-6:]
    current = months[-1]
    rows = [[month_name(m["month"]), eur(m["earned"]), eur(m["spent"]), eur(m["earned"] - m["spent"])] for m in full]
    if current["month"] == today.isoformat()[:7]:
        rows.append([month_name(current["month"]) + " (en cours)", eur(current["earned"]), eur(current["spent"]),
                     eur(current["earned"] - current["spent"])])
    out = table(["Mois", "Revenus", "Dépenses", "Solde"], rows)
    if full:
        last = full[-1]
        for kind, title in (("expenses", "Dépenses par catégorie"), ("income", "Revenus par source")):
            total: dict[str, float] = {}
            for m in full:
                for name, amount in m[kind].items():
                    total[name] = total.get(name, 0) + amount
            out += ["", f"### {title}"]
            out += table(["Catégorie", f"Moyenne par mois ({len(full)} mois)", month_name(last["month"])],
                         [[name, eur(round(v / len(full), 2)), eur(last[kind].get(name, 0))]
                          for name, v in sorted(total.items(), key=lambda x: -x[1])])
    return out


def budgets_part(today: dt.date) -> list[str]:
    month = today.isoformat()[:7]
    rows = ttlcache.cached(f"/api/budgets{month}", lambda: figures.month_budgets(month))
    out = [f"### Budgets de {month_name(month)} (mois en cours)"]
    out += table(["Budget", "Dépensé", "Plafond"],
                 [[b["name"], eur(b["spent"]), eur(b["limit"] if b["limit"] is not None else b["default"])
                   if (b["limit"] is not None or b["default"] is not None) else "aucun"] for b in rows])
    bills = ttlcache.cached("bills", figures.bills_data)["bills"]
    if bills:
        every = {"weekly": "semaine", "monthly": "mois", "quarterly": "trimestre", "half-year": "semestre", "yearly": "an"}
        out += ["", "### Abonnements et factures"]
        out += [f"- {b['name']} : {eur(b['amount'])} par {every.get(b['frequency'], b['frequency'])}" for b in bills]
    return out


def projects_part(today: dt.date) -> list[str]:
    out = ["### Tirelires et objectifs"]
    rows = ttlcache.cached("goals", goals.goals_data)["goals"]
    for g in rows:
        line = f"- {g['name']} : {eur(g['balance'])} sur {eur(g['target'])}"
        if g.get("deadline"):
            line += f", échéance {day(g['deadline'])}"
        line += f", rythme actuel {eur(g['pace'])} par mois"
        if g.get("needed_monthly"):
            line += f", il faudrait {eur(g['needed_monthly'])} par mois"
        out.append(line)
    if not rows:
        out.append("Aucune.")
    t = ttlcache.cached("trip", trip.trip_data)
    if not t.get("configured") or t.get("status") == "after":
        return out
    out += ["", f"### Voyage : {t['name']}",
            f"Du {day(t['start'])} au {day(t['end'])} ({t['days']} jours). Budget {eur(t['budget'])}, "
            f"déjà dépensé {eur(t['spent'])}."]
    funding = t.get("funding") or {}
    if funding:
        out.append(f"Reste à payer {eur(funding['to_pay'])}, mis de côté {eur(funding['saved'])}, "
                   f"manque {eur(funding['missing'])}.")
    out += table(["Enveloppe", "Dépensé", "Prévu"],
                 [[e["name"], eur(e["spent"]), eur(e["budget"])] for e in t.get("envelopes", [])])
    r = t.get("room")
    if r:
        out.append(f"Ce que je peux mettre dans ce voyage : {eur(r['easy'])} sans toucher à mon épargne, "
                   f"{eur(r['most'])} au maximum.")
    for other in t.get("trips", []):
        if other["id"] != t.get("id") and other["status"] != "after":
            out.append(f"Autre voyage prévu : {other['name']}, du {day(other['start'])} au {day(other['end'])}, budget {eur(other['budget'])}.")
    lodging = t.get("lodging") or {}
    if lodging.get("total"):
        out.append(f"Nuits réservées : {lodging['covered']} sur {lodging['total']}.")
    return out


def investments_part(today: dt.date) -> list[str]:
    pea = ttlcache.cached("pea", invest.pea_data)
    out = [f"PEA : {eur(pea['balance'])} (versé : {eur(pea['invested'])})."]
    for p in pea["positions"]:
        value = f", valeur {eur(p['value'])}" if p["value"] is not None else ""
        cost = f", prix de revient {eur(p['pru'])}" if p["pru"] else ""
        out.append(f"- {p['label'] or p['symbol']} ({p['symbol']}) : {p['quantity']:g} parts{value}{cost}")
    if pea["cash"]:
        out.append(f"- Liquidités du PEA : {eur(pea['cash'])}")
    for c in pea["life"]:
        opened = f", ouverte en {month_name(c['opened'])}" if c.get("opened") else ""
        out.append(f"{c['name']} : {eur(c['balance'])} (versé : {eur(c['invested'])}{opened}).")
    return out


def profile_part(today: dt.date) -> list[str]:
    d = ttlcache.cached("plan", plan.plan_data)
    p = d["profile"]
    out = []
    if p["birth_year"]:
        out.append(f"- Âge : environ {today.year - p['birth_year']} ans")
    out.append(f"- Situation : {d['situations'].get(p['situation'], p['situation'])}")
    if p["job_start"]:
        net = f", salaire net attendu {eur(p['job_net'])} par mois" if p["job_net"] else ""
        out.append(f"- Début de l'emploi : {month_name(p['job_start'])}{net}")
    risk = {"equilibre": "équilibré"}.get(p["risk"], p["risk"])
    out.append(f"- Profil de risque : {risk}")
    if p["home_enabled"]:
        price = f" à {eur(p['home_price'])}" if p["home_price"] else " (prix non fixé)"
        year = f" vers {p['home_year']}" if p["home_year"] else ""
        out.append(f"- Projet d'achat d'un logement{price}{year}")
    if p["fi_enabled"]:
        out.append("- Objectif d'indépendance financière")
    out.append(f"- Capacité d'épargne estimée : {eur(d['capacity']['now'])} par mois")
    if d["capacity"]["after"] is not None:
        out.append(f"- Capacité estimée après l'embauche : {eur(d['capacity']['after'])} par mois")
    if d["recommendations"]:
        out += ["", "### Ce que mon tableau de bord recommande (règles automatiques)"]
        out += [f"- {r['title']} : {r['why']}" for r in d["recommendations"]]
    return out


def operations_part(today: dt.date) -> list[str]:
    start, end = (today - dt.timedelta(days=RECENT_DAYS)).isoformat(), today.isoformat()
    rows = ttlcache.cached(f"range{start}{end}", lambda: transactions.range_transactions(start, end))
    sign = {"withdrawal": -1, "deposit": 1}
    return table(["Date", "Libellé", "Catégorie", "Montant"],
                 [[r["date"], r["description"], r["category"] or "",
                   eur(r["amount"] * sign[r["type"]]) if r["type"] in sign else f"{eur(r['amount'])} (virement interne)"]
                  for r in rows])


BUILDERS = {"comptes": accounts_part, "flux": flows_part, "budgets": budgets_part, "projets": projects_part,
            "placements": investments_part, "profil": profile_part, "operations": operations_part}


def build(wanted: list[str]) -> dict:
    """{"text": the Markdown, "parts": the choices of the dialog}. A part that cannot be read says so
    in the text instead of losing the others."""
    today = dt.date.today()
    chosen = [k for k, _, _ in PARTS if k in wanted]
    titles = {k: title for k, title, _ in PARTS} | {"operations": f"Opérations des {RECENT_DAYS} derniers jours"}
    out = [f"# Ma situation financière au {day(today.isoformat())}", "",
           "Données réelles de mon suivi de budget, en euros. Le mois en cours est incomplet. "
           "Utilise-les pour répondre à ma question ; dis-le si une information te manque."]
    for key in chosen:
        try:
            body = BUILDERS[key](today)
        except Exception as e:
            print(f"summary {key}: {type(e).__name__}: {e}", flush=True)
            body = ["Indisponible pour le moment."]
        out += ["", f"## {titles[key]}", *body]
    return {"text": "\n".join(out) + "\n", "parts": [{"key": k, "title": t, "default": on} for k, t, on in PARTS]}
