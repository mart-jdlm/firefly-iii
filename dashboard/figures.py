"""Monthly figures: income, spending, net worth, budgets, bills and the spending tree."""

import concurrent.futures
import datetime as dt

import firefly


def insight(path: str, start: str, end: str, ids: list[str]) -> list[dict]:
    if not ids:
        return []
    return firefly.api(f"/insight/{path}", [("start", start), ("end", end)] + [("accounts[]", i) for i in ids])


def by_category(kind: str, start: str, end: str, ids: list[str]) -> dict[str, float]:
    rows = {r["name"]: firefly.money(r["difference"]) for r in insight(f"{kind}/category", start, end, ids)}
    other = sum(float(r["difference"]) for r in insight(f"{kind}/no-category", start, end, ids))
    if other:
        rows[firefly.UNCATEGORISED] = firefly.money(other)
    # Expenses come back negative; the page works with positive amounts.
    return {name: abs(v) for name, v in rows.items() if v}


def split_refunds(income: dict[str, float], expenses: dict[str, float]):
    """Takes the money given back out of the income: each refund is deducted from the spending of
    its own category, what is left (a refund with no spending of that category this month, or the
    generic "Remboursements") is returned apart, to be deducted from the total spending.
    Returns (income, net expenses, refunds by category, unmatched amount)."""
    income, expenses, refunds, other = dict(income), dict(expenses), {}, 0.0
    for cat in [c for c in income if firefly.is_refund(c)]:
        amount = refunds[cat] = income.pop(cat)
        taken = min(amount, expenses.get(cat, 0.0))
        if taken:
            left = firefly.money(expenses[cat] - taken)
            if left > 0:
                expenses[cat] = left
            else:
                del expenses[cat]
        other += amount - taken
    return income, expenses, refunds, firefly.money(other)


def net_worth_at(date: str) -> dict:
    groups = {"courant": 0.0, "epargne": 0.0, "investissements": 0.0, "dettes": 0.0}
    accounts = []
    for kind in ("asset", "liabilities"):
        for a in firefly.api_all("/accounts", {"type": kind, "date": date}):
            attr = a["attributes"]
            if not attr["active"] or not attr["include_net_worth"]:
                continue
            name, balance = attr["name"], firefly.money(attr["current_balance"])
            if attr["type"] == "liabilities" or name.startswith(firefly.DEBT_PREFIX):
                group = "dettes"
            elif name.startswith(firefly.INVESTMENT_PREFIXES):
                group = "investissements"
            elif attr["account_role"] == "savingAsset":
                group = "epargne"
            else:
                group = "courant"
            groups[group] += balance
            accounts.append({"id": a["id"], "name": name, "group": group, "balance": balance})
    groups = {g: firefly.money(v) for g, v in groups.items()}
    return {**groups, "total": firefly.money(sum(groups.values())), "accounts": accounts}


def month_figures(year: int, month: int, everyday: list[str], investments: list[str]) -> dict:
    start, end = firefly.month_bounds(year, month)
    today = dt.date.today()
    end_date = min(today, dt.date.fromisoformat(end))
    income, expenses, refunds, other = split_refunds(by_category("income", start, end, everyday),
                                                     by_category("expense", start, end, everyday))
    market = firefly.money(sum(float(r["difference"]) for kind in ("income", "expense")
                       for r in insight(f"{kind}/total", start, end, investments)))
    return {
        "month": start[:7],
        "expenses": expenses,
        "income": income,
        "earned": firefly.money(sum(income.values())),
        # net of every refund: the ones matched to a category are already off `expenses`
        "spent": firefly.money(sum(expenses.values()) - other),
        "refunds": refunds,
        "refunds_other": other,
        "market": market,
        "net_worth": net_worth_at(end_date.isoformat()),
    }


def build(months: int) -> dict:
    accounts = firefly.api_all("/accounts", {"type": "asset"})
    names = {a["id"]: a["attributes"]["name"] for a in accounts}
    investments = [i for i, n in names.items() if n.startswith(firefly.INVESTMENT_PREFIXES)]
    everyday = [i for i, n in names.items() if not n.startswith((firefly.DEBT_PREFIX, *firefly.INVESTMENT_PREFIXES))]

    # One extra month before the first, to know how much net worth moved during it.
    periods = firefly.months_back(months + 1)
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
        rows = list(pool.map(lambda p: month_figures(*p, everyday, investments), periods))

    result = []
    for previous, row in zip(rows, rows[1:]):
        change = firefly.money(row["net_worth"]["total"] - previous["net_worth"]["total"])
        row["change"] = change
        # What was really put aside: net worth growth without the PEA's market moves. Money
        # borrowed from family counts negatively.
        row["saved"] = firefly.money(change - row["market"])
        row["saved_simple"] = firefly.money(row["earned"] - row["spent"])
        # Part of `saved` that comes from family debts (negative: borrowed), so the page can say why
        # it differs from income minus spending.
        row["debts"] = firefly.money(row["net_worth"]["dettes"] - previous["net_worth"]["dettes"])
        result.append(row)
    return {
        "generated": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        "currency": "EUR",
        "months": result,
        # Net worth at the end of the month before the first one, so a change "over N months"
        # can start where the first month started, as the overview's total does.
        "start": rows[0]["net_worth"],
    }


def expense_tree(month: str) -> dict:
    return month_spending(month)[0]


def month_spending(month: str) -> tuple[dict, dict[str, float]]:
    """(tree, {budget: amount given back}).

    Spending of one month as {budget: {category: amount}}, from the withdrawals of everyday
    accounts. Budgets are the coarse groups (Vie courante, Loisirs...), categories the detail."""
    year, mon = map(int, month.split("-"))
    start, end = firefly.month_bounds(year, mon)
    names = {a["id"]: a["attributes"]["name"] for a in firefly.api_all("/accounts", {"type": "asset"})}
    everyday = {i for i, n in names.items() if not n.startswith((firefly.DEBT_PREFIX, *firefly.INVESTMENT_PREFIXES))}
    # Widened by a day and checked below, so the bounds are inclusive whatever the operators do.
    query = (f"date_after:{dt.date.fromisoformat(start) - dt.timedelta(days=1)} "
             f"date_before:{dt.date.fromisoformat(end) + dt.timedelta(days=1)}")
    tree: dict[str, dict[str, float]] = {}
    refunds: dict[str, float] = {}
    page = 1
    while True:
        body = firefly.api("/search/transactions", {"query": query, "limit": 200, "page": page})
        for group in body["data"]:
            for t in group["attributes"]["transactions"]:
                if t["category_name"] == "Valorisation" or not start <= t["date"][:10] <= end:
                    continue
                if t["type"] == "deposit" and t["destination_id"] in everyday and firefly.is_refund(t["category_name"]):
                    refunds[t["category_name"]] = refunds.get(t["category_name"], 0) + float(t["amount"])
                if t["type"] != "withdrawal" or t["source_id"] not in everyday:
                    continue
                budget = t["budget_name"] or "Sans budget"
                category = t["category_name"] or firefly.UNCATEGORISED
                tree.setdefault(budget, {})
                tree[budget][category] = tree[budget].get(category, 0) + float(t["amount"])
        if page >= body["meta"]["pagination"]["total_pages"]:
            break
        page += 1
    # a refund comes off its category, in the budget where that category weighs most
    refunded: dict[str, float] = {}
    for cat, amount in refunds.items():
        for budget, cats in sorted((x for x in tree.items() if cat in x[1]), key=lambda x: -x[1][cat]):
            taken = min(amount, cats[cat])
            refunded[budget] = refunded.get(budget, 0) + taken
            cats[cat] -= taken
            amount -= taken
    return ({b: {c: firefly.money(v) for c, v in cats.items() if v > 0.005} for b, cats in tree.items()},
            {b: firefly.money(v) for b, v in refunded.items() if v > 0.005})


def month_budgets(month: str) -> list[dict]:
    year, mon = map(int, month.split("-"))
    start, end = firefly.month_bounds(year, mon)

    refunded = month_spending(month)[1]

    def one(b: dict) -> dict:
        limits = firefly.api(f"/budgets/{b['id']}/limits", {"start": start, "end": end})["data"]
        amount = sum(float(l["attributes"]["amount"]) for l in limits)
        spent = sum(float(x["sum"]) for x in
                    firefly.api(f"/budgets/{b['id']}", {"start": start, "end": end})["data"]["attributes"]["spent"])
        a = b["attributes"]
        default = firefly.money(a.get("auto_budget_amount")) if a.get("auto_budget_type") in ("reset", "rollover") else None
        # net of what was given back, like every other spending figure
        back = refunded.get(a["name"], 0)
        return {"name": a["name"], "limit": firefly.money(amount) if limits else None,
                "spent": firefly.money(-spent - back), "refunded": back, "default": default}

    active = [b for b in firefly.api_all("/budgets") if b["attributes"]["active"]]
    # Two calls per budget: run side by side rather than one after the other.
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
        return list(pool.map(one, active))


def bills_data() -> dict:
    today = dt.date.today()
    end = today + dt.timedelta(days=90)
    bills, upcoming = [], []
    for b in firefly.api_all("/bills", {"start": today.isoformat(), "end": end.isoformat()}):
        attr = b["attributes"]
        if not attr["active"]:
            continue
        average = firefly.money((float(attr["amount_min"]) + float(attr["amount_max"])) / 2)
        bills.append({"id": b["id"], "date": attr["date"][:10], "name": attr["name"], "amount": average, "frequency": attr["repeat_freq"],
                      "min": firefly.money(attr["amount_min"]), "max": firefly.money(attr["amount_max"])})
        for date in attr["pay_dates"]:
            if today.isoformat() <= date[:10] <= end.isoformat():
                upcoming.append({"date": date[:10], "name": attr["name"], "amount": average})
    piggies = [{"name": p["attributes"]["name"], "current": firefly.money(p["attributes"]["current_amount"]),
                "target": firefly.money(p["attributes"]["target_amount"]),
                "date": (p["attributes"]["target_date"] or "")[:10] or None}
               for p in firefly.api_all("/piggy-banks") if p["attributes"]["active"]]
    return {"bills": bills, "upcoming": sorted(upcoming, key=lambda u: u["date"]), "piggies": piggies}
