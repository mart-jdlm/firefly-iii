"""Everything the page edits besides piggy banks and the trip: one transaction in full (or its
deletion), budgets and their monthly limits, and bills. Firefly III stays the source of truth;
every function validates first and raises ValueError with a French message the page shows."""

import datetime as dt

import firefly
import transactions

FREQUENCIES = {"weekly": "Hebdomadaire", "monthly": "Mensuel", "quarterly": "Trimestriel",
               "half-year": "Semestriel", "yearly": "Annuel"}


def amount_of(value, label: str = "Montant", zero: bool = False) -> float:
    try:
        amount = round(float(str(value).replace(",", ".").replace(" ", "").replace(" ", "")), 2)
    except ValueError:
        raise ValueError(f"{label} invalide") from None
    if not (0 <= amount if zero else 0 < amount) or amount > 1_000_000:
        raise ValueError(f"{label} invalide")
    return amount


def text_of(value, label: str, longest: int = 120) -> str:
    text = " ".join(str(value or "").split())
    if not 1 <= len(text) <= longest:
        raise ValueError(f"Il faut un {label} ({longest} caractères au plus)")
    return text


def date_of(value, future: bool = False) -> dt.date:
    try:
        date = dt.date.fromisoformat(str(value))
    except ValueError:
        raise ValueError("Date invalide") from None
    if date < dt.date(2000, 1, 1) or (not future and date > dt.date.today()):
        raise ValueError("La date ne peut pas être dans le futur")
    return date


def journal_of(body: dict) -> tuple[str, dict, int]:
    """(group id, the journal, number of splits in its group) for body["id"], a journal id."""
    journal = int(body.get("id") or 0)
    if journal <= 0:
        raise ValueError("Transaction introuvable")
    group = firefly.api(f"/transaction-journals/{journal}")["data"]
    splits = group["attributes"]["transactions"]
    current = next((t for t in splits if int(t["transaction_journal_id"]) == journal), None)
    if current is None:
        raise ValueError("Transaction introuvable")
    if current["category_name"] == "Valorisation":
        raise ValueError("Les valorisations (PEA, assurance vie) ne se modifient pas ici")
    return group["id"], current, len(splits)


# ---------- transactions ----------

def update_transaction(body: dict) -> None:
    """Change what the page shows of one transaction: label, amount, date, category, budget, notes.
    Only the fields sent are changed; the accounts and tags are kept."""
    group, current, _ = journal_of(body)
    change: dict = {"transaction_journal_id": str(current["transaction_journal_id"])}
    if "description" in body:
        change["description"] = text_of(body["description"], "libellé")
    if "amount" in body:
        change["amount"] = f"{amount_of(body['amount']):.2f}"
    if "date" in body:
        change["date"] = date_of(body["date"]).isoformat()
    if "notes" in body:
        notes = str(body["notes"] or "").strip()
        if len(notes) > 1000:
            raise ValueError("Notes trop longues (1000 caractères au plus)")
        change["notes"] = notes
    known = None
    if "category" in body:
        category = str(body["category"] or "").strip()
        known = known or transactions.taxonomy()
        if category and category not in known["categories"]:
            raise ValueError("Catégorie inconnue")
        change["category_name"] = category
    if "budget" in body and current["type"] == "withdrawal":
        budget = str(body["budget"] or "").strip()
        known = known or transactions.taxonomy()
        if budget and budget not in known["budgets"]:
            raise ValueError("Budget inconnu")
        change["budget_name"] = budget
    if len(change) == 1:
        raise ValueError("Rien à modifier")
    firefly.api_write("PUT", f"/transactions/{group}", {
        "apply_rules": False, "fire_webhooks": False, "transactions": [change]})


def delete_transaction(body: dict) -> None:
    """Delete one transaction (a whole group only when it has a single split, so nothing else goes)."""
    group, current, splits = journal_of(body)
    if splits > 1:
        firefly.api_write("DELETE", f"/transaction-journals/{current['transaction_journal_id']}")
    else:
        firefly.api_write("DELETE", f"/transactions/{group}")


# ---------- budgets ----------

def find_budget(name) -> dict:
    name = str(name or "").strip()
    found = next((b for b in firefly.api_all("/budgets") if b["attributes"]["name"] == name), None)
    if found is None:
        raise ValueError("Budget inconnu")
    return found


def month_of(value) -> tuple[str, str]:
    try:
        year, month = map(int, str(value).split("-"))
        return firefly.month_bounds(year, month)
    except ValueError:
        raise ValueError("Mois invalide") from None


def save_budget(body: dict) -> dict:
    """Create a budget or change one. Fields:
    - original: the budget's current name (absent to create one); name: its (new) name;
    - default: the monthly limit Firefly III sets each month (0 or empty: none);
    - month + limit: this month's limit alone (empty: remove it)."""
    name = text_of(body.get("name"), "nom", 40)
    original = str(body.get("original") or "").strip()
    names = {b["attributes"]["name"] for b in firefly.api_all("/budgets")}
    if name != original and name in names:
        raise ValueError("Un budget porte déjà ce nom")
    attrs: dict = {"name": name}
    if "default" in body:
        default = amount_of(body["default"] or 0, "Plafond mensuel", zero=True)
        attrs.update({"auto_budget_type": "reset", "auto_budget_amount": f"{default:.2f}", "auto_budget_period": "monthly",
                      "auto_budget_currency_code": "EUR"} if default else {"auto_budget_type": "none"})
    if original:
        budget = find_budget(original)
        firefly.api_write("PUT", f"/budgets/{budget['id']}", attrs)
    else:
        budget = firefly.api_write("POST", "/budgets", {**attrs, "active": True})["data"]
    if body.get("month"):
        start, end = month_of(body["month"])
        limits = firefly.api(f"/budgets/{budget['id']}/limits", {"start": start, "end": end})["data"]
        raw = body.get("limit")
        if raw in (None, ""):
            for limit in limits:
                firefly.api_write("DELETE", f"/budgets/{budget['id']}/limits/{limit['id']}")
        else:
            amount = f"{amount_of(raw, 'Plafond du mois', zero=True):.2f}"
            if limits:
                firefly.api_write("PUT", f"/budgets/{budget['id']}/limits/{limits[0]['id']}", {"amount": amount})
                for extra in limits[1:]:
                    firefly.api_write("DELETE", f"/budgets/{budget['id']}/limits/{extra['id']}")
            else:
                firefly.api_write("POST", f"/budgets/{budget['id']}/limits",
                                  {"start": start, "end": end, "amount": amount, "currency_code": "EUR"})
    return {"name": name}


def archive_budget(body: dict) -> None:
    """Hide a budget from now on (Firefly III keeps it and its history; it can be restored there)."""
    budget = find_budget(body.get("name"))
    firefly.api_write("PUT", f"/budgets/{budget['id']}", {"name": budget["attributes"]["name"], "active": False})


# ---------- bills ----------

def find_bill(bill_id) -> dict:
    try:
        return firefly.api(f"/bills/{int(bill_id)}")["data"]
    except (ValueError, TypeError):
        raise ValueError("Abonnement introuvable") from None


def save_bill(body: dict) -> dict:
    """Create or change a bill: name, amount (or min and max), frequency, next due date. Firefly III
    matches the bank's payments to it with a rule of the same name it creates itself."""
    name = text_of(body.get("name"), "nom", 60)
    low = amount_of(body.get("min", body.get("amount")), "Montant")
    high = amount_of(body.get("max") or low, "Montant maximum")
    if high < low:
        raise ValueError("Le maximum est sous le minimum")
    frequency = body.get("frequency")
    if frequency not in FREQUENCIES:
        raise ValueError("Fréquence inconnue")
    date = date_of(body.get("date"), future=True)
    attrs = {"name": name, "amount_min": f"{low:.2f}", "amount_max": f"{high:.2f}", "date": date.isoformat(),
             "repeat_freq": frequency, "skip": 0, "currency_code": "EUR", "active": True}
    others = [b for b in firefly.api_all("/bills") if str(b["id"]) != str(body.get("id") or "")]
    if any(b["attributes"]["name"] == name for b in others):
        raise ValueError("Un abonnement porte déjà ce nom")
    if body.get("id"):
        find_bill(body["id"])
        firefly.api_write("PUT", f"/bills/{int(body['id'])}", attrs)
    else:
        firefly.api_write("POST", "/bills", attrs)
    return {"name": name}


def delete_bill(body: dict) -> None:
    """Remove a bill. Payments already made stay, they are only no longer linked to it."""
    bill = find_bill(body.get("id"))
    firefly.api_write("DELETE", f"/bills/{bill['id']}")


# ---------- life insurance ----------

def save_value(body: dict) -> dict:
    """Set a life insurance account to the value the insurer shows today: the gap with its balance
    is booked as an unrealised gain or loss, as cron/valuation.sh does for the PEA."""
    name = str(body.get("name") or "")
    account = next((a for a in firefly.api_all("/accounts", {"type": "asset", "date": dt.date.today().isoformat()})
                    if a["attributes"]["name"] == name and name.startswith(firefly.LIFE_PREFIX)), None)
    if account is None:
        raise ValueError("Assurance vie inconnue")
    value = amount_of(body.get("value"), "Valeur", zero=True)
    gap = round(value - float(account["attributes"]["current_balance"]), 2)
    if gap:
        split = ({"type": "deposit", "source_name": "Plus-values latentes", "destination_id": account["id"]} if gap > 0 else
                 {"type": "withdrawal", "source_id": account["id"], "destination_name": "Moins-values latentes"})
        firefly.api_write("POST", "/transactions", {"apply_rules": False, "transactions": [
            {**split, "amount": f"{abs(gap):.2f}", "date": dt.date.today().isoformat(),
             "description": "Valorisation assurance vie", "category_name": "Valorisation", "tags": ["valorisation"]}]})
    return {"name": name, "value": value, "gap": gap}


ACTIONS = {"/api/value": {"save": save_value},
           "/api/transaction": {"update": update_transaction, "delete": delete_transaction},
           "/api/budget": {"save": save_budget, "archive": archive_budget},
           "/api/bill": {"save": save_bill, "delete": delete_bill}}
