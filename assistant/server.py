"""MCP server giving Claude Code access to Firefly III (see the README, "Assistant").

Runs over stdio in the `assistant` container, launched on demand by Claude Code (.mcp.json), or as an
HTTP service (`assistant-http`, MCP_TRANSPORT=http) reachable on the tailnet only.
Needs FIREFLY_URL and FIREFLY_TOKEN; reads and edits the PEA positions in PEA_POSITIONS and the
savings goals in GOALS_FILE. The trip tools go through the dashboard's API (DASHBOARD_URL), so the
assistant sees and changes exactly what the dashboard's Voyage page shows.
"""

import calendar
import datetime as dt
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

FIREFLY_URL = os.environ.get("FIREFLY_URL", "http://app:8080").rstrip("/")
FIREFLY_TOKEN = os.environ["FIREFLY_TOKEN"]
PEA_POSITIONS = os.environ.get("PEA_POSITIONS", "/patrimoine/pea.txt")
GOALS_FILE = os.environ.get("GOALS_FILE", "/patrimoine/objectifs.json")
DASHBOARD_URL = os.environ.get("DASHBOARD_URL", "http://dashboard:8787").rstrip("/")

# Asset accounts that are not money the user spends from: family debts (negative balance = what
# the user owes) and the PEA (balance kept at market value by cron/valuation.sh).
DEBT_PREFIX = "Dette"
INVESTMENT_PREFIX = "PEA"
LIFE_PREFIX = "Assurance vie"
INVESTMENT_PREFIXES = (INVESTMENT_PREFIX, LIFE_PREFIX)

INSTRUCTIONS = f"""\
Personal finances of one person in France, from their Firefly III instance. Amounts are in EUR.
- Accounts named "{DEBT_PREFIX} <person>" are informal family debts kept as asset accounts: a negative
  balance is what the user owes that person. They are already counted (negatively) in net worth.
- "{LIFE_PREFIX} ..." accounts are life insurance contracts (investments); their value is typed by the
  user (dashboard_action form "value"), the gap going to category "Valorisation".
- The "{INVESTMENT_PREFIX} ..." account is a stock savings plan whose balance is set to its market value every
  day; category "Valorisation" holds those unrealised gains and losses, which are not income or spending.
- Spending and income tools (summary, by_category, monthly_history) only look at everyday accounts,
  so debt adjustments and PEA valuations are left out. search_transactions returns everything.
- To know how much the user really saves, use net_worth_history (its "saved" counts money borrowed
  from family); projection builds on it. A projection is an estimate: always state its assumptions
  and offer to rerun it with other ones (higher saving, PEA contributions, debt repayment, returns).
- Dates are YYYY-MM-DD. Without dates, tools cover the current month.
- Firefly III rules file new transactions automatically (category, budget, bill...). To fix how
  transactions get filed for good, prefer a rule (rules, save_rule) over editing them one by one;
  run preview_rule to see what a rule matches before apply_rule runs it on past transactions.
- update_transaction, create_transaction, set_budget, save_rule and apply_rule change the user's data.
  Before calling one, say exactly what will change (transaction or rule, field, old and new value;
  for apply_rule, the transactions preview_rule lists) and wait for the user's go-ahead.
  Never use them on transactions in category "Valorisation": cron/valuation.sh manages those.
- You can create things: a trip (create_trip), an account (create_account), a category
  (create_category), and through the other tools transactions, budgets, bills, piggy banks, goals
  and rules. Ask for what is missing, say what will be created and wait for the go-ahead.
- set_pea_position also changes the user's data (the PEA positions file): say the old and new
  quantity first and wait for the go-ahead. The valuation books the gap at its next daily run.
- Piggy banks (tirelires) are Firefly III objects holding part of an account's money for a purpose (a trip, an emergency fund). piggy_bank_overview lists them with the money still free on each account,
  goals shows their pace and arrival date. set_piggy_bank and move_piggy_bank_money change them: say exactly what will change and wait for the go-ahead.
  Several piggy banks can share one account (e.g. the Livret A), and an account with no free money cannot fill another piggy bank.
  For a savings goal prefer a piggy bank (set_piggy_bank): it is shared with Firefly III and the dashboard. set_goal is for other goals (an account balance to reach, a debt to repay).
- Savings goals are balance targets on an account (a savings account reaching 3000, a family debt
  reaching 0) or Firefly III piggy banks, with an optional deadline. goals shows progress at the pace of the last 3 months;
  set_goal and remove_goal change the goals file: say what will change and wait for the go-ahead.
- The dashboard (the web app the user looks at, with the tabs Vue d'ensemble, Patrimoine, Budget,
  Transactions, Placements, Avenir, Voyage, Récurrent, Bilan): dashboard_view returns what any tab
  shows, with the same figures, so answer about "the page" or "the app" from it; the user's message
  starts with what they are looking at. dashboard_action does what the app's forms do (piggy banks,
  categorising or adding a transaction, the trip): say what will change and wait for the go-ahead.
- The strategy (the dashboard's Avenir page): dashboard_view plan gives the profile (situation, job to
  come, risk, home and financial-independence goals, market assumptions), a diagnosis with a score,
  the steps in order (dated projects, emergency reserve, home down payment, financial independence)
  with targets, dates and chances, the split of this month's savings (and after the job starts), a
  Monte Carlo projection (p10/p50/p90 by year, nominal and in today's euros), stress tests and the
  recommended actions. Explain and challenge it from those figures; to change an assumption use
  dashboard_action form "plan" save (say what will change and wait for the go-ahead). Stay factual:
  it is decision support, not personalised investment advice.
- The trip (the dashboard's Voyage page): trip gives everything the page shows: dates, budget, what is
  paid, what is still expected (forecast), what is left to finance and to save per month on its piggy
  bank, the envelopes (budget split: 🧳 bookings paid once, 📍 spending on the spot with a daily
  allowance), the nights and stays (accommodation), and the trip's expenses with their envelope.
  A transaction counts when it carries the trip's tag (or an envelope's), or is a withdrawal dated
  within the trip. Several trips live side by side: create_trip adds one; trip_update changes the trip, its envelopes, its stays, or files an expense in an
  envelope: say exactly what will change and wait for the go-ahead, then report what the page now shows."""

mcp = MCPServer("firefly", instructions=INSTRUCTIONS)
READ_ONLY = ToolAnnotations(readOnlyHint=True, openWorldHint=False)
WRITE = ToolAnnotations(readOnlyHint=False, destructiveHint=False, openWorldHint=False)


def api(path: str, params: dict | list | None = None, method: str = "GET", body: dict | None = None):
    url = f"{FIREFLY_URL}/api/v1{path}"
    if params:
        url += "?" + urllib.parse.urlencode(params, doseq=True)
    request = urllib.request.Request(
        url,
        method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={
            "Authorization": f"Bearer {FIREFLY_TOKEN}",
            "Accept": "application/json",
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            content = response.read()
        if method != "GET":
            dashboard_stale()
        return json.loads(content) if content else None
    except urllib.error.HTTPError as e:
        # Firefly III explains validation errors in the body; pass them on.
        raise ToolError(f"Firefly III answered {e.code}: {e.read().decode(errors='replace')[:1000]}") from e


def api_all(path: str, params: dict | None = None) -> list[dict]:
    """Every item of a paginated list endpoint."""
    items, page = [], 1
    while True:
        body = api(path, {**(params or {}), "limit": 200, "page": page})
        items += body["data"]
        if page >= body["meta"]["pagination"]["total_pages"]:
            return items
        page += 1


def period(start: str | None, end: str | None) -> tuple[str, str]:
    today = dt.date.today()
    first = today.replace(day=1)
    last = today.replace(day=calendar.monthrange(today.year, today.month)[1])
    return start or first.isoformat(), end or last.isoformat()


def money(value) -> float:
    return round(float(value or 0), 2)


def assets() -> list[dict]:
    return api_all("/accounts", {"type": "asset"})


def everyday_account_ids() -> list[str]:
    return [
        a["id"]
        for a in assets()
        if not a["attributes"]["name"].startswith((DEBT_PREFIX, *INVESTMENT_PREFIXES))
    ]


def investment_account_ids() -> list[str]:
    return [a["id"] for a in assets() if a["attributes"]["name"].startswith(INVESTMENT_PREFIXES)]


def insight(path: str, start: str, end: str, account_ids: list[str] | None = None) -> list[dict]:
    if account_ids is None:
        account_ids = everyday_account_ids()
    params = [("start", start), ("end", end)] + [("accounts[]", i) for i in account_ids]
    return api(f"/insight/{path}", params)


def insight_total(kind: str, start: str, end: str, account_ids: list[str] | None = None) -> float:
    return money(sum(float(r["difference"]) for r in insight(f"{kind}/total", start, end, account_ids)))


# Same rule as the dashboard (dashboard/firefly.py): deposits in these categories, or in none, are
# income; a deposit in any other category is money given back and comes off the spending.
INCOME_CATEGORIES = {"Salaire", "Aide familiale", "Ventes", "Intérêts", "Primes", "Bourse", "Allocations", "Revenus"}


def earned_and_spent(start: str, end: str) -> tuple[float, float, float]:
    """(income, spending as a negative number, refunds) with the refunds moved from income to spending."""
    refunds = sum(float(r["difference"]) for r in insight("income/category", start, end)
                  if r["name"] not in INCOME_CATEGORIES)
    earned = insight_total("income", start, end) - refunds
    return money(earned), money(insight_total("expense", start, end) + refunds), money(refunds)


@mcp.tool(annotations=READ_ONLY)
def accounts() -> list[dict]:
    """Asset and liability accounts with their current balance and role."""
    result = []
    for kind in ("asset", "liabilities"):
        for a in api_all("/accounts", {"type": kind}):
            attr = a["attributes"]
            result.append({
                "name": attr["name"],
                "type": attr["type"],
                "role": attr["account_role"],
                "balance": money(attr["current_balance"]),
                "active": attr["active"],
                "in_net_worth": attr["include_net_worth"],
                "last_activity": attr["last_activity"],
            })
    return result


def net_worth_at(date: str | None = None) -> dict:
    """Net worth by group and account, as of the end of `date` (today without one)."""
    groups: dict[str, dict[str, float]] = {"courant": {}, "epargne": {}, "investissements": {}, "dettes": {}}
    params = {"date": date} if date else {}
    for a in api_all("/accounts", {"type": "asset", **params}) + api_all("/accounts", {"type": "liabilities", **params}):
        attr = a["attributes"]
        if not attr["active"] or not attr["include_net_worth"]:
            continue
        name, balance = attr["name"], money(attr["current_balance"])
        if attr["type"] == "liabilities" or name.startswith(DEBT_PREFIX):
            group = "dettes"
        elif name.startswith(INVESTMENT_PREFIXES):
            group = "investissements"
        elif attr["account_role"] == "savingAsset":
            group = "epargne"
        else:
            group = "courant"
        groups[group][name] = balance
    totals = {g: money(sum(v.values())) for g, v in groups.items()}
    return {"accounts": groups, "totals": totals, "net_worth": money(sum(totals.values()))}


@mcp.tool(annotations=READ_ONLY)
def net_worth() -> dict:
    """Current net worth, split into everyday accounts, savings, investments and debts."""
    return net_worth_at()


def month_ends(months: int) -> list[dt.date]:
    """The last day of each of the last `months` months (today for the current one), preceded by
    the end of the month before them."""
    today = dt.date.today()
    ends = []
    for back in range(months, -1, -1):
        year, month = divmod(today.year * 12 + today.month - 1 - back, 12)
        month += 1
        ends.append(min(today, dt.date(year, month, calendar.monthrange(year, month)[1])))
    return ends


def history(months: int) -> tuple[dict, list[dict]]:
    """Net worth before the first of the last `months` months, then one row per month."""
    ends = month_ends(months)
    pea_ids = investment_account_ids()
    base = previous = net_worth_at(ends[0].isoformat())
    rows = []
    for end in ends[1:]:
        start = end.replace(day=1).isoformat()
        current = net_worth_at(end.isoformat())
        # Unrealised gains and losses booked on the PEA by cron/valuation.sh (deposits from
        # "Plus-values latentes", withdrawals to "Moins-values latentes").
        market = money(insight_total("income", start, end.isoformat(), pea_ids)
                       + insight_total("expense", start, end.isoformat(), pea_ids)) if pea_ids else 0.0
        change = money(current["net_worth"] - previous["net_worth"])
        rows.append({
            "month": start[:7],
            **current["totals"],
            "net_worth": current["net_worth"],
            "change": change,
            "market": market,
            "saved": money(change - market),
            "accounts": current["accounts"],
        })
        previous = current
    return base, rows


@mcp.tool(annotations=READ_ONLY)
def net_worth_history(months: int = 12) -> list[dict]:
    """Net worth at the end of each of the last `months` months (today for the current one), by group.

    change is the month's net worth change, market the PEA's unrealised gains or losses in it, and
    saved = change - market: what the user really put aside, debt movements included (money
    borrowed from family lowers it). This is a better measure of saving than monthly_history.
    """
    if not 1 <= months <= 60:
        raise ToolError("months must be between 1 and 60")
    return [{k: v for k, v in row.items() if k != "accounts"} for row in history(months)[1]]


@mcp.tool(annotations=READ_ONLY)
def projection(
    years: int = 5,
    monthly_saving: float | None = None,
    pea_monthly: float | None = None,
    debt_repayment: float | None = None,
    pea_return: float = 0.05,
    savings_rate: float = 0.015,
    inflation: float = 0.02,
) -> dict:
    """Project net worth month by month over `years` years from today, under stated assumptions.

    - monthly_saving: net worth added each month before returns (default: median `saved` of the
      last 12 full months, see net_worth_history).
    - pea_monthly: part of it paid into the PEA (default: average net contribution over 12 months).
    - debt_repayment: part of it repaying family debts, smallest first, until they are cleared
      (default: average monthly decrease of the debts over 12 months, 0 if they grew).
      The rest of monthly_saving goes to cash and savings accounts.
    - pea_return: yearly PEA return; savings_rate: yearly interest on cash and savings accounts;
      inflation: to also give net worth in today's euros. Rates are fractions (0.05 = 5 %).
    Returns the assumptions used (with how defaults were derived), one row per year, and the month
    each debt would be cleared (null if not within the horizon).
    """
    if not 1 <= years <= 50:
        raise ToolError("years must be between 1 and 50")
    base, rows = history(13)
    now, past = rows[-1], rows[:-1]  # today, and the 12 full months before the current one
    derived = {}
    if monthly_saving is None:
        saved = sorted(row["saved"] for row in past)
        monthly_saving = money((saved[5] + saved[6]) / 2)
        derived["monthly_saving"] = "median of the last 12 months"
    if pea_monthly is None:
        contributed = past[-1]["investissements"] - base["totals"]["investissements"] - sum(r["market"] for r in past)
        pea_monthly = money(max(contributed, 0) / 12)
        derived["pea_monthly"] = "average of the last 12 months"
    if debt_repayment is None:
        debt_repayment = money(max(past[-1]["dettes"] - base["totals"]["dettes"], 0) / 12)
        derived["debt_repayment"] = "average of the last 12 months"

    pea = now["investissements"]
    cash = now["courant"] + now["epargne"]
    debts = {name: -balance for name, balance in now["accounts"]["dettes"].items() if balance < 0}
    cleared = {name: None for name in debts}
    put_in = gains = 0.0
    month = dt.date.today().replace(day=1)
    yearly = []
    for step in range(1, years * 12 + 1):
        month = (month + dt.timedelta(days=32)).replace(day=1)
        market = pea * ((1 + pea_return) ** (1 / 12) - 1)
        interest = max(cash, 0) * savings_rate / 12
        repay = left = min(debt_repayment, sum(debts.values()))
        for name in sorted(debts, key=debts.get):
            part = min(left, debts[name])
            debts[name] -= part
            left -= part
            if debts[name] < 0.005 and cleared[name] is None:
                cleared[name] = month.isoformat()[:7]
        pea += market + pea_monthly
        cash += interest + monthly_saving - pea_monthly - repay
        put_in += monthly_saving
        gains += market + interest
        if step % 12 == 0:
            total = cash + pea - sum(debts.values())
            yearly.append({
                "date": month.isoformat()[:7],
                "cash_and_savings": money(cash),
                "pea": money(pea),
                "debts": money(-sum(debts.values())),
                "net_worth": money(total),
                "net_worth_today_eur": money(total / (1 + inflation) ** (step / 12)),
                "total_saved": money(put_in),
                "total_returns": money(gains),
            })
    return {
        "assumptions": {
            "monthly_saving": monthly_saving, "pea_monthly": pea_monthly, "debt_repayment": debt_repayment,
            "pea_return": pea_return, "savings_rate": savings_rate, "inflation": inflation,
            "derived_from_history": derived,
        },
        "today": {"cash_and_savings": money(now["courant"] + now["epargne"]),
                  "pea": now["investissements"], "debts": now["dettes"], "net_worth": now["net_worth"]},
        "years": yearly,
        "debts_cleared": cleared,
    }


@mcp.tool(annotations=READ_ONLY)
def summary(start: str | None = None, end: str | None = None) -> dict:
    """Total income, spending and savings over a period (everyday accounts only). Refunds (deposits
    in a spending category or in "Remboursements") are not income: they are taken off `spent` and
    given apart in `refunds`."""
    start, end = period(start, end)
    earned, spent, refunds = earned_and_spent(start, end)
    return {"start": start, "end": end, "earned": earned, "spent": spent, "refunds": refunds, "saved": money(earned + spent)}


@mcp.tool(annotations=READ_ONLY)
def by_category(start: str | None = None, end: str | None = None, kind: str = "expense") -> dict:
    """Spending (kind="expense") or income (kind="income") per category over a period, largest first.
    Income per category includes refunds (any category but Salaire, Aide familiale, Ventes...):
    those are money given back, not income."""
    if kind not in ("expense", "income"):
        raise ToolError('kind must be "expense" or "income"')
    start, end = period(start, end)
    rows = {r["name"]: money(r["difference"]) for r in insight(f"{kind}/category", start, end)}
    uncategorised = sum(float(r["difference"]) for r in insight(f"{kind}/no-category", start, end))
    if uncategorised:
        rows["(sans catégorie)"] = money(uncategorised)
    ordered = dict(sorted(rows.items(), key=lambda kv: abs(kv[1]), reverse=True))
    return {"start": start, "end": end, "categories": ordered, "total": money(sum(rows.values()))}


@mcp.tool(annotations=READ_ONLY)
def monthly_history(months: int = 12) -> list[dict]:
    """Income, spending (net of refunds) and savings for each of the last `months` months, the current one included."""
    today = dt.date.today()
    result = []
    for back in range(months - 1, -1, -1):
        year, month = divmod(today.year * 12 + today.month - 1 - back, 12)
        month += 1
        start = dt.date(year, month, 1).isoformat()
        end = dt.date(year, month, calendar.monthrange(year, month)[1]).isoformat()
        earned, spent, refunds = earned_and_spent(start, end)
        result.append({"month": start[:7], "earned": earned, "spent": spent, "refunds": refunds, "saved": money(earned + spent)})
    return result


@mcp.tool(annotations=READ_ONLY)
def search_transactions(query: str, limit: int = 50) -> list[dict]:
    """Search transactions with Firefly III's query syntax, newest first.

    Free words match the description. Useful operators: date_after:2026-01-01, date_before:...,
    category_is:"Restaurants & Fast Food", budget_is:..., tag_is:..., source_account_is:...,
    destination_account_is:..., amount_more:50, amount_less:..., type:withdrawal|deposit|transfer.
    """
    body = api("/search/transactions", {"query": query, "limit": min(limit, 200)})
    return [t for group in body["data"] for t in journals(group)][:limit]


def journals(group: dict) -> list[dict]:
    """The transactions (splits) of a transaction group, in the shape the tools return."""
    return [
        {
            "id": t["transaction_journal_id"],
            "date": t["date"][:10],
            "type": t["type"],
            "description": t["description"],
            "amount": money(t["amount"]),
            "source": t["source_name"],
            "destination": t["destination_name"],
            "category": t["category_name"],
            "budget": t["budget_name"],
            "tags": t["tags"],
            "notes": t["notes"],
        }
        for t in group["attributes"]["transactions"]
    ]


def budget_refunds(start: str, end: str) -> dict[str, float]:
    """Money given back over the period, per budget: each refund comes off its category, in the
    budget where that category weighs most (same rule as dashboard/figures.py)."""
    everyday = set(everyday_account_ids())
    query = (f"date_after:{dt.date.fromisoformat(start) - dt.timedelta(days=1)} "
             f"date_before:{dt.date.fromisoformat(end) + dt.timedelta(days=1)}")
    tree: dict[str, dict[str, float]] = {}
    refunds: dict[str, float] = {}
    page = 1
    while True:
        body = api("/search/transactions", [("query", query), ("limit", 200), ("page", page)])
        for group in body["data"]:
            for t in group["attributes"]["transactions"]:
                cat = t["category_name"]
                if cat == "Valorisation" or not start <= t["date"][:10] <= end:
                    continue
                if t["type"] == "deposit" and t["destination_id"] in everyday and cat and cat not in INCOME_CATEGORIES:
                    refunds[cat] = refunds.get(cat, 0) + float(t["amount"])
                elif t["type"] == "withdrawal" and t["source_id"] in everyday and t["budget_name"] and cat:
                    cats = tree.setdefault(t["budget_name"], {})
                    cats[cat] = cats.get(cat, 0) + float(t["amount"])
        if page >= body["meta"]["pagination"]["total_pages"]:
            break
        page += 1
    refunded: dict[str, float] = {}
    for cat, amount in refunds.items():
        for name, cats in sorted((x for x in tree.items() if cat in x[1]), key=lambda x: -x[1][cat]):
            taken = min(amount, cats[cat])
            refunded[name] = refunded.get(name, 0) + taken
            amount -= taken
    return {name: money(v) for name, v in refunded.items() if v > 0.005}


@mcp.tool(annotations=READ_ONLY)
def budgets(start: str | None = None, end: str | None = None) -> list[dict]:
    """Each active budget with its amount and what was spent over a period, net of refunds
    (`spent` is negative; `refunded` is what was already taken off it)."""
    start, end = period(start, end)
    refunded = budget_refunds(start, end)
    result = []
    for b in api_all("/budgets"):
        attr = b["attributes"]
        if not attr["active"]:
            continue
        limits = api(f"/budgets/{b['id']}/limits", {"start": start, "end": end})["data"]
        amount = sum(float(l["attributes"]["amount"]) for l in limits)
        # Everything spent in the budget over the period, including days no amount covers.
        spent_in = api(f"/budgets/{b['id']}", {"start": start, "end": end})["data"]["attributes"]["spent"]
        spent = sum(float(s["sum"]) for s in spent_in) + refunded.get(attr["name"], 0)
        result.append({
            "name": attr["name"],
            "amount": money(amount),
            "spent": money(spent),
            "refunded": refunded.get(attr["name"], 0),
            "left": money(amount + spent) if limits else None,
            "auto_budget": attr["auto_budget_type"] and f'{attr["auto_budget_amount"]} {attr["auto_budget_period"]}',
        })
    return result


@mcp.tool(annotations=READ_ONLY)
def upcoming_bills(days: int = 60) -> list[dict]:
    """Expected bill payments (subscriptions, insurance...) in the next `days` days, by date."""
    start = dt.date.today()
    end = start + dt.timedelta(days=days)
    result = []
    for b in api_all("/bills", {"start": start.isoformat(), "end": end.isoformat()}):
        attr = b["attributes"]
        if not attr["active"]:
            continue
        for date in attr["pay_dates"]:
            if not start.isoformat() <= date[:10] <= end.isoformat():
                continue
            result.append({
                "date": date[:10],
                "name": attr["name"],
                "amount": money(attr["amount_avg"]),
                "frequency": attr["repeat_freq"],
            })
    return sorted(result, key=lambda r: r["date"])


def yahoo_price(symbol: str) -> float:
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(symbol)}?range=1d&interval=1d"
    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(request, timeout=30) as response:
        meta = json.load(response)["chart"]["result"][0]["meta"]
    if meta["currency"] != "EUR":
        raise ToolError(f"{symbol} is quoted in {meta['currency']}, not EUR")
    return meta["regularMarketPrice"]


PRU_WORD = re.compile(r"(?:^|\s)pru=(\d+(?:[.,]\d+)?)(?=\s|$)")


def split_pru(label: str) -> tuple[str, float | None]:
    """A line's comment without its `pru=` word (average purchase price per share), and that price."""
    found = PRU_WORD.search(label)
    if not found:
        return label, None
    return " ".join(PRU_WORD.sub(" ", label).split()), float(found.group(1).replace(",", "."))


@mcp.tool(annotations=READ_ONLY)
def pea_positions() -> dict:
    """Holdings of the PEA at today's prices (from patrimoine/pea.txt), with each line's weight.

    When a line has a purchase price (cost_price), it also gives the gain since purchase."""
    lines = []
    try:
        f = open(PEA_POSITIONS, encoding="utf-8")
    except FileNotFoundError as error:
        raise ToolError("No PEA positions file (patrimoine/pea.txt): there is no PEA to value") from error
    with f:
        for raw in f:
            parts = raw.split(None, 2)
            if not parts or parts[0].startswith("#"):
                continue
            symbol, quantity = parts[0], float(parts[1])
            label, cost_price = split_pru(parts[2].strip() if len(parts) > 2 else "")
            if symbol == "especes":
                lines.append({"symbol": "especes", "label": "Liquidités", "value": money(quantity)})
            else:
                price = yahoo_price(symbol)
                line = {"symbol": symbol, "label": label, "quantity": quantity,
                        "price": price, "value": money(quantity * price)}
                if cost_price:
                    line.update(cost_price=cost_price, gain=money(quantity * (price - cost_price)),
                                gain_pct=round((price / cost_price - 1) * 100, 2))
                lines.append(line)
    total = sum(line["value"] for line in lines)
    for line in lines:
        line["weight"] = round(line["value"] / total, 4) if total else 0
    return {"positions": lines, "total": money(total)}


@mcp.tool(annotations=WRITE)
def set_pea_position(symbol: str, quantity: float, label: str | None = None, cost_price: float | None = None) -> dict:
    """Sets the quantity held of one PEA position in patrimoine/pea.txt (0 removes the line).

    symbol is the Yahoo Finance symbol (CW8.PA for Paris; checked to be quoted in euros), or
    "especes" for the PEA's cash in euros. quantity is the new total held, not the amount bought.
    label is a free comment, kept from the existing line when omitted.
    cost_price is the average purchase price per share (PRU), used to show the gain since purchase;
    kept from the existing line when omitted, 0 removes it.
    Returns the position before and after, and the positions file's total at today's prices.
    """
    if quantity < 0:
        raise ToolError("quantity cannot be negative")
    if cost_price is not None and cost_price < 0:
        raise ToolError("cost_price cannot be negative")
    if symbol != "especes" and quantity:
        try:
            yahoo_price(symbol)
        except (urllib.error.URLError, KeyError, TypeError, IndexError) as error:
            raise ToolError(f"No euro price for {symbol} on Yahoo Finance ({error})") from error
    try:
        with open(PEA_POSITIONS, encoding="utf-8") as f:
            lines = f.read().splitlines()
    except FileNotFoundError as error:
        raise ToolError("No PEA positions file (patrimoine/pea.txt): create it from pea.example.txt first") from error
    index = next((i for i, raw in enumerate(lines)
                  if raw.split(None, 1) and raw.split(None, 1)[0] == symbol), None)
    before = None
    old_label, old_cost = "", None
    if index is not None:
        parts = lines[index].split(None, 2)
        before = float(parts[1])
        old_label, old_cost = split_pru(parts[2].strip() if len(parts) > 2 else "")
    label = old_label if label is None else label
    cost_price = old_cost if cost_price is None else (cost_price or None)
    label = " ".join(filter(None, [f"pru={cost_price:g}" if cost_price else "", label]))
    if quantity == 0 and symbol != "especes":
        if index is None:
            raise ToolError(f"{symbol} is not in the positions file")
        del lines[index]
    else:
        text = f"{symbol:<9}{quantity:g}" + (f"      {label}" if label else "")
        if index is not None:
            lines[index] = text
        else:
            cash = next((i for i, raw in enumerate(lines) if raw.startswith("especes")), len(lines))
            lines.insert(cash, text)
    temp = PEA_POSITIONS + ".tmp"
    with open(temp, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    os.replace(temp, PEA_POSITIONS)
    dashboard_stale()
    return {"symbol": symbol, "before": before, "after": quantity if quantity or symbol == "especes" else None,
            "positions": pea_positions()}


def read_goals() -> list[dict]:
    try:
        with open(GOALS_FILE, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return []


def write_goals(goals: list[dict]) -> None:
    temp = GOALS_FILE + ".tmp"
    with open(temp, "w", encoding="utf-8") as f:
        json.dump(goals, f, ensure_ascii=False, indent=1)
        f.write("\n")
    os.replace(temp, GOALS_FILE)
    dashboard_stale()


def balances_at(date: str | None = None) -> dict[str, float]:
    params = {"date": date} if date else {}
    return {a["attributes"]["name"]: money(a["attributes"]["current_balance"])
            for a in api_all("/accounts", {"type": "asset", **params})}


def piggy_banks() -> dict[str, dict]:
    """Firefly III piggy banks by name: current and target amount, accounts, and contributions."""
    found = {}
    for piggy in api_all("/piggy-banks"):
        attr = piggy["attributes"]
        events = [(e["attributes"]["created_at"][:10], money(e["attributes"]["amount"]))
                  for e in api_all(f"/piggy-banks/{piggy['id']}/events")]
        found[attr["name"]] = {
            "id": piggy["id"],
            "balance": money(attr["current_amount"]),
            "target": money(attr["target_amount"]),
            "date": (attr["target_date"] or "")[:10] or None,
            "account": ", ".join(a["name"] for a in attr["accounts"]),
            "accounts": [{"account_id": a["account_id"], "name": a["name"],
                          "current_amount": money(a["current_amount"])} for a in attr["accounts"]],
            "active": attr["active"],
            "events": events,
        }
    return found


@mcp.tool(annotations=READ_ONLY)
def goals() -> list[dict]:
    """Savings goals with their progress, from patrimoine/objectifs.json.

    A goal is either a target balance on one account, or a Firefly III piggy bank (its amount
    against its target), with an optional deadline. pace is the monthly gain over about the last
    3 months (at least 1 month is assumed); eta is when the target is reached at that pace;
    needed_monthly is what must be added each month to meet the deadline. status: "reached",
    "on track", "late" or "no progress".
    """
    saved = read_goals()
    # Every active piggy bank is a goal; the goals file can override its target and deadline.
    piggies = {n: p for n, p in piggy_banks().items() if p["active"]}
    listed = {g["piggy"] for g in saved if g.get("piggy")}
    saved = saved + [{"name": n, "piggy": n} for n in piggies if n not in listed]
    if not saved:
        return []
    today = dt.date.today()
    first = month_ends(3)[0]
    months_back = max((today - first).days / 30.44, 1)
    now = before = piggies = None
    result = []
    for goal in saved:
        if goal.get("piggy"):
            piggies = piggies or piggy_banks()
            piggy = piggies.get(goal["piggy"])
            if piggy is None:
                result.append({"name": goal["name"], "error": f'No piggy bank named "{goal["piggy"]}"'})
                continue
            source, balance = piggy["account"] + " (tirelire)", piggy["balance"]
            target = goal.get("target") or piggy["target"]
            pace = money(sum(a for d, a in piggy["events"] if d >= first.isoformat()) / months_back)
        else:
            now = now or balances_at()
            before = before or balances_at(first.isoformat())
            source, target = goal["account"], goal["target"]
            if source not in now:
                result.append({"name": goal["name"], "error": f'No asset account named "{source}"'})
                continue
            balance = now[source]
            pace = money((balance - before.get(source, balance)) / months_back)
        remaining = money(target - balance)
        deadline = goal.get("date") or (piggies[goal["piggy"]]["date"] if goal.get("piggy") in piggies else None)
        months_left = (dt.date.fromisoformat(deadline) - today).days / 30.44 if deadline else None
        row = {"name": goal["name"], "account": source, "balance": balance, "target": target,
               "remaining": max(remaining, 0), "deadline": deadline, "pace": pace}
        if remaining <= 0:
            row["status"] = "reached"
        else:
            if pace > 0:
                row["eta"] = (today + dt.timedelta(days=round(remaining / pace * 30.44))).isoformat()
            if months_left is not None and months_left > 0:
                row["needed_monthly"] = money(remaining / months_left)
            if pace <= 0:
                row["status"] = "no progress"
            elif deadline is None or row["eta"] <= deadline:
                row["status"] = "on track"
            else:
                row["status"] = "late"
        result.append(row)
    return result


@mcp.tool(annotations=WRITE)
def set_goal(
    name: str,
    account: str | None = None,
    target: float | None = None,
    date: str | None = None,
    piggy_bank: str | None = None,
) -> list[dict]:
    """Creates a savings goal, or replaces the one with the same name (patrimoine/objectifs.json).

    Either account + target: reached when that asset account (exact name) holds `target` euros,
    e.g. 3000 on a savings account, or 0 on a family debt account whose balance is negative.
    Or piggy_bank (exact name of a Firefly III piggy bank): reached when it is full; target
    overrides the piggy bank's own target. date (YYYY-MM-DD) is an optional deadline.
    Returns the goals with their progress.
    """
    if bool(account) == bool(piggy_bank):
        raise ToolError("Give either account (with target) or piggy_bank")
    goal = {"name": name}
    if piggy_bank:
        if piggy_bank not in piggy_banks():
            raise ToolError(f'No piggy bank named "{piggy_bank}"')
        goal["piggy"] = piggy_bank
        if target is not None:
            goal["target"] = money(target)
    else:
        if target is None:
            raise ToolError("target is required with an account")
        if account not in balances_at():
            raise ToolError(f'No asset account named "{account}"')
        goal.update(account=account, target=money(target))
    if date:
        try:
            dt.date.fromisoformat(date)
        except ValueError as error:
            raise ToolError("date must be YYYY-MM-DD") from error
        goal["date"] = date
    saved = [g for g in read_goals() if g["name"] != name]
    write_goals(saved + [goal])
    return goals()


@mcp.tool(annotations=WRITE)
def remove_goal(name: str) -> list[dict]:
    """Deletes the savings goal with that name. Returns the remaining goals with their progress."""
    saved = read_goals()
    kept = [g for g in saved if g["name"] != name]
    if len(kept) == len(saved):
        raise ToolError(f'No goal named "{name}"')
    write_goals(kept)
    return goals()


def piggy_by_name(name: str) -> dict:
    piggy = piggy_banks().get(name)
    if piggy is None:
        raise ToolError(f'No piggy bank named "{name}"')
    return piggy


@mcp.tool(annotations=READ_ONLY)
def piggy_bank_overview() -> list[dict]:
    """Every Firefly III piggy bank (tirelire): amount saved, target, deadline, account, and how much
    money of that account is still free to put in a piggy bank.

    A piggy bank holds money that stays on a real account: a piggy bank can only be filled with
    money not already assigned to another piggy bank of the same account (free_on_account).
    Use goals for the pace, the estimated arrival and the monthly amount needed.
    """
    piggies = piggy_banks()
    balances = balances_at()
    assigned: dict[str, float] = {}
    for p in piggies.values():
        for a in p["accounts"]:
            assigned[a["name"]] = assigned.get(a["name"], 0) + a["current_amount"]
    return [
        {"name": n, "saved": p["balance"], "target": p["target"], "left": money(p["target"] - p["balance"]),
         "deadline": p["date"], "account": p["account"], "active": p["active"],
         "free_on_account": money(balances.get(p["accounts"][0]["name"], 0)
                                  - assigned.get(p["accounts"][0]["name"], 0)) if p["accounts"] else None}
        for n, p in piggies.items()
    ]


@mcp.tool(annotations=WRITE)
def set_piggy_bank(
    name: str,
    target: float | None = None,
    date: str | None = None,
    account: str | None = None,
    new_name: str | None = None,
) -> dict:
    """Creates a piggy bank (tirelire) in Firefly III, or changes the target, deadline or name of an existing one.

    For a new piggy bank give account (exact name of an asset account holding the money, e.g. a
    savings account) and target (euros); date (YYYY-MM-DD) is an optional deadline. A new piggy bank
    starts empty: use move_piggy_bank_money to put money in it. For an existing one, only the
    arguments given change; account cannot be changed.
    """
    if target is not None and target <= 0:
        raise ToolError("target must be positive")
    if date:
        try:
            dt.date.fromisoformat(date)
        except ValueError as error:
            raise ToolError("date must be YYYY-MM-DD") from error
    existing = piggy_banks().get(name)
    if existing is None:
        if not account or target is None:
            raise ToolError("To create a piggy bank, give account and target")
        accounts = {a["attributes"]["name"]: a["id"] for a in assets()}
        if account not in accounts:
            raise ToolError(f'No asset account named "{account}"')
        body = {"name": name, "accounts": [{"account_id": accounts[account], "current_amount": "0"}],
                "target_amount": f"{target:.2f}", "start_date": dt.date.today().isoformat(),
                "transaction_currency_code": "EUR"}
        if date:
            body["target_date"] = date
        api("/piggy-banks", method="POST", body=body)
        action = "created"
    else:
        if account and account != existing["account"]:
            raise ToolError("The account of an existing piggy bank cannot be changed")
        body = {}
        if target is not None:
            body["target_amount"] = f"{target:.2f}"
        if date:
            body["target_date"] = date
        if new_name:
            body["name"] = new_name
        if not body:
            raise ToolError("Nothing to change: give target, date or new_name")
        api(f"/piggy-banks/{existing['id']}", method="PUT", body=body)
        action = "updated"
    return {"action": action, "piggy_bank": next(p for p in piggy_bank_overview()
                                                 if p["name"] == (new_name or name))}


@mcp.tool(annotations=WRITE)
def move_piggy_bank_money(name: str, amount: float) -> dict:
    """Puts money into a piggy bank (positive amount) or takes money out of it (negative amount).

    The money stays on the piggy bank's account: nothing is transferred. Firefly III refuses to put
    in more than the account has free (see free_on_account in piggy_bank_overview) and cannot go
    below 0. Returns the piggy bank before and after.
    """
    if amount == 0:
        raise ToolError("amount cannot be 0")
    piggy = piggy_by_name(name)
    if not piggy["accounts"]:
        raise ToolError("This piggy bank has no account")
    first = piggy["accounts"][0]
    total = money(first["current_amount"] + amount)
    if total < 0:
        raise ToolError(f"Only {first['current_amount']:.2f} EUR in this piggy bank, cannot take out {-amount:.2f}")
    accounts = [{"account_id": a["account_id"],
                 "current_amount": f"{(total if a is first else a['current_amount']):.2f}"} for a in piggy["accounts"]]
    try:
        api(f"/piggy-banks/{piggy['id']}", method="PUT",
            body={"name": name, "transaction_currency_code": "EUR", "accounts": accounts})
    except ToolError as error:
        if "cannot be added" in str(error):
            free = next(p["free_on_account"] for p in piggy_bank_overview() if p["name"] == name)
            raise ToolError(f"{first['name']} has only {free:.2f} EUR not already assigned to a piggy bank") from error
        raise
    return {"name": name, "before": first["current_amount"], "after": total, "target": piggy["target"]}


@mcp.tool(annotations=WRITE)
def update_transaction(
    id: str,
    category: str | None = None,
    budget: str | None = None,
    tags: list[str] | None = None,
    description: str | None = None,
    notes: str | None = None,
) -> list[dict]:
    """Change fields of one transaction (id from search_transactions). Only the fields given change.

    category and budget take an existing name ("" removes it); budgets only apply to withdrawals.
    tags replaces the whole list.
    Returns the transaction as it is now.
    """
    group = api(f"/transaction-journals/{id}")["data"]
    changes = {"transaction_journal_id": id}
    for field, value in (("category_name", category), ("budget_name", budget), ("tags", tags),
                         ("description", description), ("notes", notes)):
        if value is not None:
            changes[field] = value
    if len(changes) == 1:
        raise ToolError("Nothing to change")
    if budget:
        changes["budget_id"] = budget_id(budget)
        del changes["budget_name"]
    elif budget == "":
        changes["budget_id"] = 0
        del changes["budget_name"]
    updated = api(f"/transactions/{group['id']}", method="PUT",
                  body={"apply_rules": False, "transactions": [changes]})
    return [t for t in journals(updated["data"]) if t["id"] == id]


@mcp.tool(annotations=WRITE)
def create_transaction(
    type: str,
    amount: float,
    description: str,
    source: str,
    destination: str,
    date: str | None = None,
    category: str | None = None,
    budget: str | None = None,
    tags: list[str] | None = None,
    notes: str | None = None,
) -> list[dict]:
    """Record a transaction. type is "withdrawal" (spending), "deposit" (income) or "transfer".

    source and destination are account names: for a withdrawal, an asset account to the payee
    (expense account, created if new); for a deposit, the payer (revenue account) to an asset
    account; for a transfer, two asset accounts. amount is positive. date defaults to today.
    budget (an existing one) only applies to withdrawals.
    Firefly III rules are applied. Returns the transaction as recorded.
    """
    if type not in ("withdrawal", "deposit", "transfer"):
        raise ToolError('type must be "withdrawal", "deposit" or "transfer"')
    if amount <= 0:
        raise ToolError("amount must be positive")
    split = {
        "type": type,
        "amount": f"{amount:.2f}",
        "description": description,
        "date": date or dt.date.today().isoformat(),
        "source_name": source,
        "destination_name": destination,
    }
    for field, value in (("category_name", category), ("tags", tags), ("notes", notes)):
        if value:
            split[field] = value
    if budget:
        split["budget_id"] = budget_id(budget)
    created = api("/transactions", method="POST", body={
        "error_if_duplicate_hash": True,
        "apply_rules": True,
        "transactions": [split],
    })
    return journals(created["data"])


def budget_id(name: str) -> str:
    for b in api_all("/budgets"):
        if b["attributes"]["name"] == name:
            return b["id"]
    raise ToolError(f"No budget named {name!r}")


@mcp.tool(annotations=WRITE)
def set_budget(name: str, amount: float, period: str = "monthly", rollover: bool = False) -> dict:
    """Create a budget, or change an existing one's automatic amount.

    Each period (daily, weekly, monthly, quarterly, half_year or yearly) the budget gets `amount`.
    With rollover, what is left (or overspent) carries over to the next period; otherwise it resets.
    A change applies from the next period; the current one keeps its amount.
    """
    if period not in ("daily", "weekly", "monthly", "quarterly", "half_year", "yearly"):
        raise ToolError("period must be daily, weekly, monthly, quarterly, half_year or yearly")
    body = {
        "name": name,
        "active": True,
        "auto_budget_type": "rollover" if rollover else "reset",
        "auto_budget_amount": f"{amount:.2f}",
        "auto_budget_period": period,
        "auto_budget_currency_code": "EUR",
    }
    existing = [b["id"] for b in api_all("/budgets") if b["attributes"]["name"] == name]
    if existing:
        result = api(f"/budgets/{existing[0]}", method="PUT", body=body)
    else:
        result = api("/budgets", method="POST", body=body)
    attr = result["data"]["attributes"]
    return {
        "name": attr["name"],
        "auto_budget": f'{attr["auto_budget_amount"]} {attr["auto_budget_period"]} ({attr["auto_budget_type"]})',
    }


def rule_summary(rule: dict) -> dict:
    attr = rule["attributes"]
    return {
        "title": attr["title"],
        "group": attr["rule_group_title"],
        "active": attr["active"],
        "strict": attr["strict"],
        "triggers": [{"type": t["type"], "value": t["value"], **({"prohibited": True} if t["prohibited"] else {})}
                     for t in attr["triggers"]],
        "actions": [{"type": a["type"], "value": a["value"]} for a in attr["actions"]],
    }


def rule_id(title: str) -> str:
    for r in api_all("/rules"):
        if r["attributes"]["title"] == title:
            return r["id"]
    raise ToolError(f"No rule named {title!r}")


@mcp.tool(annotations=READ_ONLY)
def rules() -> list[dict]:
    """Every rule, in the order Firefly III runs them (group by group).

    Rules run when a transaction is created (imports included). With strict, every trigger must
    match; otherwise any one is enough.
    """
    groups = {g["attributes"]["title"]: g["attributes"]["order"] for g in api_all("/rule-groups")}
    found = sorted(api_all("/rules"), key=lambda r: (groups.get(r["attributes"]["rule_group_title"], 0),
                                                     r["attributes"]["order"]))
    return [rule_summary(r) for r in found]


@mcp.tool(annotations=WRITE)
def save_rule(
    title: str,
    triggers: list[dict],
    actions: list[dict],
    group: str = "Catégorisation automatique",
    strict: bool = False,
    active: bool = True,
) -> dict:
    """Create a rule, or replace the triggers and actions of the rule with that title.

    triggers: [{"type": ..., "value": ...}], optionally "prohibited": true to negate one. Common
    types: description_contains, description_starts, category_is, budget_is, amount_more,
    amount_less, source_account_is, destination_account_is, transaction_type (withdrawal...).
    actions: [{"type": ..., "value": ...}]. Common types: set_category, set_budget, add_tag,
    set_description, link_to_bill. Categories and budgets must already exist.
    strict: every trigger must match (otherwise any one). The group is created if missing; groups
    run in order, so a rule on category_is belongs in a group after the one that sets categories.
    It applies to new transactions only; use preview_rule and apply_rule for past ones.
    """
    if not triggers or not actions:
        raise ToolError("A rule needs at least one trigger and one action")
    groups = {g["attributes"]["title"]: g["id"] for g in api_all("/rule-groups")}
    if group not in groups:
        groups[group] = api("/rule-groups", method="POST", body={"title": group, "active": True})["data"]["id"]
    body = {
        "title": title,
        "rule_group_id": groups[group],
        "trigger": "store-journal",
        "active": active,
        "strict": strict,
        "triggers": [{"type": t["type"], "value": str(t["value"]), "active": True,
                      "prohibited": bool(t.get("prohibited")), "stop_processing": False} for t in triggers],
        "actions": [{"type": a["type"], "value": str(a["value"]), "active": True, "stop_processing": False}
                    for a in actions],
    }
    existing = [r["id"] for r in api_all("/rules") if r["attributes"]["title"] == title]
    if existing:
        result = api(f"/rules/{existing[0]}", method="PUT", body=body)
    else:
        result = api("/rules", method="POST", body=body)
    return rule_summary(result["data"])


@mcp.tool(annotations=READ_ONLY)
def preview_rule(title: str, start: str | None = None, end: str | None = None) -> list[dict]:
    """Past transactions a rule matches between start and end (default: this month). Changes nothing."""
    start, end = period(start, end)
    found = api(f"/rules/{rule_id(title)}/test", {"start": start, "end": end})["data"]
    return [t for group in found for t in journals(group)]


@mcp.tool(annotations=WRITE)
def apply_rule(title: str, start: str, end: str) -> dict:
    """Run a rule's actions on the past transactions it matches between start and end.

    Run preview_rule first and show the user what will change. Firefly III does the work in the
    background, so changes can take a few seconds to show.
    """
    api(f"/rules/{rule_id(title)}/trigger", {"start": start, "end": end}, method="POST")
    return {"rule": title, "start": start, "end": end, "status": "applied"}


# ---------- the trip (through the dashboard, which keeps it) ----------

def dashboard(path: str, body: dict | None = None):
    request = urllib.request.Request(
        f"{DASHBOARD_URL}{path}", method="POST" if body is not None else "GET",
        data=json.dumps(body).encode() if body is not None else None,
        # the dashboard only accepts its own host names and, for writes, its own header
        headers={"Host": "localhost", "Content-Type": "application/json", "X-Requested-With": "dashboard"})
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            return json.loads(response.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            message = json.loads(e.read()).get("error")
        except ValueError:
            message = None
        raise ToolError(message or f"The dashboard answered {e.code}") from e
    except urllib.error.URLError as e:
        raise ToolError(f"The dashboard is not reachable ({e.reason})") from e


@mcp.tool(annotations=READ_ONLY)
def trip(trip_id: str | None = None) -> dict:
    """A trip of the dashboard's Voyage page, with every figure it shows. Without trip_id: the next
    one to leave. `trips` lists them all (id, name, dates, budget, status). `room` (before leaving)
    says how much money can go into it: easy (paid + piggy bank + savings expected before leaving,
    minus trips leaving earlier), most (easy + free savings above the safety reserve).

    status: before / during / after; spent (booked before leaving + onsite); still (what the trip
    should still cost) and forecast (spent + still); funding: to_pay, saved on the piggy bank,
    missing and per_month until departure; daily_budget (allowance per day on the spot) and, during
    the trip, today_allowance / today_spent / projected; envelopes (budget, spent, expected, state:
    settled / stays / budget / over, kind: booking / onsite, tags, categories); lodging (nights
    covered and paid out of total, gaps = nights not booked yet as [first, last], stays with price,
    paid, due, payments = transaction ids); rows: the trip's expenses (id, date, description,
    amount, envelope, booked before leaving, stay); excluded: transactions taken out of the trip.
    {"configured": false} when no trip is defined.
    """
    data = dashboard("/api/trip" + (f"?id={urllib.parse.quote(trip_id)}" if trip_id else ""))
    if not data.get("configured"):
        return data
    data.pop("series", None)  # one line per day, for the chart
    lodging = data.get("lodging") or {}
    lodging.pop("nights", None)  # gaps and stays say the same in less
    keep = ("id", "date", "description", "amount", "category", "envelope", "booked", "stay", "tags")
    data["rows"] = [{k: r.get(k) for k in keep} for r in data.get("rows", [])]
    data["excluded"] = [{k: r.get(k) for k in keep} for r in data.get("excluded", [])]
    return data


TRIP_ACTIONS = {"save_trip", "delete_trip", "save_envelope", "move_envelope", "delete_envelope", "assign",
                "exclude", "add_expense", "save_stay", "delete_stay", "envelope", "save_item", "delete_item", "attach"}


@mcp.tool(annotations=WRITE)
def sync_bank() -> dict:
    """Fetches the latest transactions from the bank now (the daily import, on demand). Takes up to
    a few minutes; if `running` is still true, say it goes on. The bank only gives booked operations,
    and limits how often it can be read: call it only when the user asks."""
    state = dashboard("/api/sync", {"action": "start"})
    for _ in range(36):
        if not state.get("running"):
            break
        time.sleep(5)
        state = dashboard("/api/sync")
    return state


@mcp.tool(annotations=WRITE)
def create_trip(name: str, start: str, end: str, budget: float = 0, piggy: str = "", piggy_account: str = "",
                tag: str = "", envelopes: list[dict] | None = None, program: list[dict] | None = None) -> dict:
    """Adds a new trip to the Voyage page, beside the existing ones (none is changed). A past trip can
    be added to see what it cost: no budget needed, the expenses of its dates count. start / end:
    YYYY-MM-DD. piggy: an existing piggy bank, or a new name with piggy_account (an asset account)
    to create it with the budget as target. envelopes: [{name, budget, kind: "booking" | "onsite",
    categories, nights: true for accommodation}]. program: [{date, title, price}], the day by day
    plan. Say what will be created and wait for the go-ahead first."""
    made = dashboard("/api/trip", {"action": "save_trip", "reset": True, "name": name, "start": start, "end": end,
                                   "budget": budget, "piggy": piggy, "piggy_account": piggy_account, "tag": tag})
    failed = []
    for action, items in (("save_envelope", envelopes or []), ("save_item", program or [])):
        for item in items:
            fields = {k: v for k, v in item.items() if k not in ("id", "original")}
            try:
                dashboard("/api/trip", {**fields, "action": action, "trip": made["id"]})
            except ToolError as e:  # the trip exists: say what is missing rather than fail as a whole
                failed.append({"item": item.get("name") or item.get("title"), "why": str(e)})
    return {"created": made["id"], **({"not_added": failed} if failed else {}), "trip": trip(made["id"])}


@mcp.tool(annotations=WRITE)
def create_account(name: str, kind: str = "current", opening_balance: float = 0, opening_date: str | None = None) -> dict:
    """Creates an account in Firefly III. kind: "current" or "savings". The name says how Cairn
    counts it: "PEA …" or "Assurance vie …" are investments, "Dette …" a family debt (give what is
    owed as a negative opening_balance). Say what will be created and wait for the go-ahead first."""
    roles = {"current": "defaultAsset", "savings": "savingAsset"}
    if kind not in roles:
        raise ToolError('kind must be "current" or "savings"')
    name = " ".join(name.split())
    if not name:
        raise ToolError("A name is needed")
    if any(a["attributes"]["name"].casefold() == name.casefold() for a in assets()):
        raise ToolError(f"An account named {name!r} already exists")
    body = {"name": name, "type": "asset", "account_role": roles[kind], "currency_code": "EUR"}
    if opening_balance:
        body.update(opening_balance=f"{opening_balance:.2f}", opening_balance_date=opening_date or dt.date.today().isoformat())
    api("/accounts", method="POST", body=body)
    dashboard_stale()
    return {"created": name, "kind": kind, "opening_balance": money(opening_balance)}


@mcp.tool(annotations=WRITE)
def create_category(name: str) -> dict:
    """Creates a transaction category. Money received in a category counts as a refund (taken off
    the spending), except in the income categories (Salaire, Aide familiale, Ventes, Intérêts,
    Primes, Bourse, Allocations, Revenus). Say what will be created and wait for the go-ahead."""
    name = " ".join(name.split())
    if not name:
        raise ToolError("A name is needed")
    if any(c["attributes"]["name"].casefold() == name.casefold() for c in api_all("/categories")):
        raise ToolError(f"The category {name!r} already exists")
    api("/categories", method="POST", body={"name": name})
    dashboard_stale()
    return {"created": name}


@mcp.tool(annotations=WRITE)
def trip_update(action: str, fields: dict | None = None) -> dict:
    """Changes a trip of the dashboard's Voyage page, exactly like its forms. Returns the trip
    afterwards (as the trip tool does). Always put "trip": the trip's id in fields when there are
    several. Say what will change and wait for the go-ahead first.

    action and its fields:
    - save_trip: name, start, end (YYYY-MM-DD), budget, tag (Firefly III tag; changing it renames
      the tag in Firefly III), piggy (an existing piggy bank name, or a new one with piggy_account,
      an asset account, to create it with the budget as target), reset (true: a new trip, added
      beside the others). Give every field, the current values for those that do not change.
    - delete_trip: no field. The trip leaves the page; Firefly III keeps everything.
    - save_envelope: original (current name, "" for a new one), name, budget, kind ("booking" or
      "onsite"), tags (list), categories (list of Firefly III categories), nights (true for the
      accommodation envelope). Give every field.
    - move_envelope: name, step (-1 up, 1 down). Order matters: an expense goes to the first
      envelope whose tag it carries, else the first listing its category.
    - delete_envelope: name.
    - assign: id (transaction id from trip rows), envelope. Sets the envelope's tag (or category)
      on the transaction in Firefly III.
    - exclude: id, excluded (true takes it out of the trip, false puts it back).
    - add_expense: amount, description, date (not in the future), account (an asset account),
      envelope, category (optional). Recorded in Firefly III with the trip's and envelope's tags.
    - save_stay: id (only to change an existing stay), place, checkin, checkout (YYYY-MM-DD, the
      morning of departure), price (total), on_site (paid on arrival), payments (transaction ids of
      the trip that paid it). Give every field when changing one.
    - delete_stay: id.
    - save_item: id (only to change one), date (a day of the trip), title, price (optional estimate):
      the day by day programme (`program` of the trip tool).
    - delete_item: id.
    - attach: id, group (from search_transactions): puts a payment made outside the dates (a train
      booked before, a friend paying back) in the trip, by giving it the trip's tag.
    - envelope: name, open (true: a booking envelope that still expects purchases; false: settled).
    """
    if action not in TRIP_ACTIONS:
        raise ToolError(f"Unknown action; one of: {', '.join(sorted(TRIP_ACTIONS))}")
    fields = fields or {}
    if action in ("save_trip", "delete_trip") and not fields.get("trip") and not fields.get("reset"):
        if dashboard("/api/trip").get("configured"):
            raise ToolError('Say which trip with fields "trip" (ids in the trip tool), or use create_trip for a new one')
    result = dashboard("/api/trip", {**fields, "action": action})
    chosen = (result or {}).get("id") or (fields or {}).get("trip")
    return {"done": action, **({"result": result} if result else {}),
            "trip": trip(None if action == "delete_trip" else chosen)}


# ---------- the dashboard: every tab, as the user sees it ----------

def dashboard_stale() -> None:
    """After a write, the dashboard drops its cached figures, so the page shows the change at once.
    Best effort: the dashboard may be down."""
    try:
        urllib.request.urlopen(urllib.request.Request(f"{DASHBOARD_URL}/api/data?months=1&refresh=1",
                                                      headers={"Host": "localhost"}), timeout=60).read()
    except (urllib.error.URLError, OSError):
        pass


VIEWS = {
    "overview": "/api/data",          # months: income, spending, earned, saved, net worth by account class
    "budgets": "/api/budgets",        # month: each budget, spent and left
    "transactions": "/api/transactions",  # month, or start + end
    "flow": "/api/flow",              # month: income to spending categories (the flow chart)
    "alerts": "/api/alerts",          # what the overview warns about
    "recurring": "/api/bills",        # Récurrent: bills and subscriptions, their cost per month and year
    "goals": "/api/goals",            # Avenir: piggy banks and goals, pace, free money per account
    "plan": "/api/plan",              # Avenir: the strategy (profile, diagnosis, steps, monthly split, projection, stress tests, recommendations)
    "pea": "/api/pea",                # Placements: PEA lines, value, gains, dividends
    "pea_history": "/api/history",    # symbol, span (1m, 6m, 1y, 5y, max…): one line's price history
    "reviews": "/api/bilans",         # Bilan: the monthly reviews available
    "review": "/api/bilan",           # month: one monthly review
    "taxonomy": "/api/taxonomy",      # names of categories, budgets, accounts, piggy banks
    "search": "/api/search",          # query: transactions whose description contains it
}


def account_summary(data: dict, months: int) -> dict:
    """The Par compte page in figures: what one account did over the last `months` months, the
    current one included. The raw answer is too long to read."""
    today = dt.date.today()
    year, month = divmod(today.year * 12 + today.month - months, 12)
    since = max(dt.date(year, month + 1, 1).isoformat(), data["start"])
    rows = [t for t in data["transactions"] if t["date"] >= since]
    by_month: dict[str, dict[str, float]] = {}
    sides: dict[str, dict[str, float]] = {"in": {}, "out": {}}
    payees: dict[str, float] = {}
    for t in rows:
        side = "in" if t["signed"] >= 0 else "out"
        amount = abs(t["signed"])
        m = by_month.setdefault(t["date"][:7], {"in": 0.0, "out": 0.0})
        m[side] = money(m[side] + amount)
        if t["type"] == "transfer":
            key = ("Depuis " if side == "in" else "Vers ") + (t["other"] or "")
        else:
            key = t["category"] or ("Solde initial" if t["type"] == "opening balance" else "Sans catégorie")
        sides[side][key] = money(sides[side].get(key, 0) + amount)
        if side == "out" and t["type"] == "withdrawal":
            name = t["other"] if t["other"] and not t["other"].startswith("(") else t["description"]
            payees[name] = money(payees.get(name, 0) + amount)
    ranked = lambda d: dict(sorted(d.items(), key=lambda x: -x[1]))
    return {"name": data["name"], "balance": data["balance"], "since": since,
            "in": money(sum(sides["in"].values())), "out": money(sum(sides["out"].values())),
            "months": dict(sorted(by_month.items())), "in_by": ranked(sides["in"]), "out_by": ranked(sides["out"]),
            "top_payees": dict(list(ranked(payees).items())[:10]),
            "largest": [{k: t[k] for k in ("date", "description", "signed", "category")}
                        for t in sorted(rows, key=lambda t: -abs(t["signed"]))[:10]]}


def account_view(name: str, months: int) -> dict | list:
    listed = dashboard("/api/accounts")
    if not name:
        return listed
    found = [a for a in listed if a["name"].lower() == name.lower()]
    if not found:
        raise ToolError(f"Unknown account; one of: {', '.join(a['name'] for a in listed)}")
    return account_summary(dashboard(f"/api/account?id={found[0]['id']}"), months)


@mcp.tool(annotations=READ_ONLY)
def dashboard_view(view: str, month: str | None = None, months: int | None = None, start: str | None = None,
                   end: str | None = None, query: str | None = None, symbol: str | None = None,
                   span: str | None = None) -> dict | list:
    """What a tab of the dashboard shows, with its own figures. view is one of: overview (months, 1
    to 24, default 12), budgets (month YYYY-MM), transactions (month, or start and end YYYY-MM-DD),
    flow (month), alerts, recurring, goals, plan (the Avenir strategy), pea, pea_history (symbol, span),
    reviews, review (month), taxonomy, search (query), trip (same as the trip tool), account (the Par
    compte page: query is the account name, months 1 to 36, default 12; without a name, the accounts).
    Month defaults to the current one.
    """
    if view == "trip":
        return trip()
    if view == "account":
        return account_view(query or "", max(1, min(int(months or 12), 36)))
    if view not in VIEWS:
        raise ToolError(f"Unknown view; one of: trip, account, {', '.join(VIEWS)}")
    params = {}
    if view == "overview":
        params["months"] = max(1, min(int(months or 12), 24))
    elif view == "transactions" and (start or end):
        params.update(start=start or end, end=end or start)
    elif view in ("budgets", "transactions", "flow", "review"):
        params["month"] = month or dt.date.today().strftime("%Y-%m")
    elif view == "pea_history":
        params.update(symbol=symbol or "", span=span or "1y")
    elif view == "search":
        params["q"] = query or ""
    return dashboard(VIEWS[view] + ("?" + urllib.parse.urlencode(params) if params else ""))


FORMS = {
    "piggy": ("/api/piggy", {"create": "name, target, account, date (optional deadline)",
                             "update": "name, and target, date or new_name",
                             "move": "name, amount (positive puts in, negative takes out)",
                             "delete": "name"}),
    "transaction": ("/api/transaction", {"categorize": "id, group, category, budget, rule (text to file the next ones the same way), past (also the past ones)",
                                         "create": "kind (expense or income), amount, description, date, account, category, budget",
                                         "suggest": "id, category (only for a transaction without one)",
                                         "update": "id, and any of description, amount, date, category, budget, notes",
                                         "delete": "id (definitive)"}),
    "budget": ("/api/budget", {"save": "name, original (current name; absent creates one), default (limit Firefly sets each month, 0 for none), month (YYYY-MM) + limit (that month only, empty removes it)",
                               "archive": "name"}),
    "bill": ("/api/bill", {"save": "id (absent creates one), name, min, max, frequency (weekly, monthly, quarterly, half-year, yearly), date (one due date)",
                           "delete": "id (from dashboard_view recurring)"}),
    "value": ("/api/value", {"save": "name (a life insurance account), value (what it is worth today)"}),
    "trip": ("/api/trip", {}),
    "plan": ("/api/plan", {"save": "profile: {birth_year, situation (stage, cdi, cdd, independant), risk (prudent, equilibre, dynamique), job_start (YYYY-MM), job_net, spend_after, monthly, emergency_months, home_enabled, home_price, home_year, home_down_pct, fi_enabled, fi_spending, fi_rate, rate_livret, rate_pea, volatility, inflation, horizon}: only the fields to change"}),
}


@mcp.tool(annotations=WRITE)
def dashboard_action(form: str, action: str, fields: dict | None = None) -> dict:
    """Does what one of the dashboard's forms does, with the same checks. Say exactly what will
    change and wait for the go-ahead first.

    form "piggy" (Projets tab): create (name, target, account, date), update (name, target, date,
    new_name), move (name, amount: positive puts in, negative takes out), delete (name).
    form "transaction": categorize (id, group: from dashboard_view transactions, category, budget,
    rule: a piece of the description to file the next ones the same way, past: true to also file the
    past uncategorised ones), create (kind: expense or income, amount, description, date, account,
    category, budget), suggest (id, category: for a transaction without one), update (id, and any of
    description, amount, date, category, budget, notes), delete (id; definitive, confirm twice).
    form "budget" (Budget tab): save (name; original: its current name, absent creates one; default:
    the limit Firefly III sets every month, 0 for none; month YYYY-MM + limit: that month only, empty
    removes it), archive (name).
    form "bill" (Budget tab, Abonnements): save (id from dashboard_view recurring, absent creates one; name, min,
    max, frequency weekly/monthly/quarterly/half-year/yearly, date: one due date), delete (id).
    form "value" (Patrimoine tab): save (name of a life insurance account, value: its worth today).
    form "trip": the actions of trip_update.
    form "plan" (Projets tab): save (profile: the fields to change, e.g. {"job_net": 2300,
    "home_year": 2033}); the strategy is computed again from it.
    Returns what the form returns.
    """
    if form not in FORMS:
        raise ToolError(f"Unknown form; one of: {', '.join(FORMS)}")
    if form == "trip":
        return trip_update(action, fields)
    path, actions = FORMS[form]
    if action not in actions:
        raise ToolError(f"Unknown action for {form}; one of: " + "; ".join(f"{a} ({f})" for a, f in actions.items()))
    return {"done": action, "result": dashboard(path, {**(fields or {}), "action": action})}


if __name__ == "__main__":
    if os.environ.get("MCP_TRANSPORT") == "http":
        # Persistent service behind `tailscale serve` (tailnet only); the Host header is the
        # tailnet name, so DNS-rebinding protection is told to accept it.
        from mcp.server.transport_security import TransportSecuritySettings

        ts_host = os.environ["TS_HOST"]
        mcp.run(
            "streamable-http",
            host="0.0.0.0",
            port=8383,
            transport_security=TransportSecuritySettings(
                allowed_hosts=[ts_host, f"{ts_host}:8383", f"{ts_host}:443", "127.0.0.1:*", "localhost:*"],
                allowed_origins=[f"https://{ts_host}", f"https://{ts_host}:8383"],
            ),
        )
    else:
        mcp.run()
