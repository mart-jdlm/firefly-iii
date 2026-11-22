"""Tests of dashboard/app.py. Standard library only: python3 -m unittest discover -s dashboard/tests

Firefly III is never contacted: `api`, `api_all` and `api_write` are replaced by fakes, and the HTTP
tests run the real Handler on a local port.
"""
import contextlib
import datetime
import gzip
import http.client
import io
import json
import os
import sys
import tempfile
import threading
import time
import types
import unittest
import urllib.error
from http.server import ThreadingHTTPServer
from unittest import mock

os.environ.setdefault("FIREFLY_TOKEN", "test-token")
os.environ["DASHBOARD_ALLOWED_HOSTS"] = "cairn.test"
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import app  # noqa: E402
import figures, firefly, goals, invest, reviews, transactions, trip, ttlcache  # noqa: E402

TODAY = datetime.date(2026, 11, 17)


class FakeDate(datetime.date):
    @classmethod
    def today(cls):
        return cls(TODAY.year, TODAY.month, TODAY.day)


FAKE_DT = types.SimpleNamespace(date=FakeDate, datetime=datetime.datetime, timedelta=datetime.timedelta)


@contextlib.contextmanager
def fake_dt():
    """Every module reads the date through its own `dt`: today is TODAY in all of them."""
    with contextlib.ExitStack() as stack:
        for module in (app, figures, firefly, goals, invest, reviews, transactions, trip, ttlcache):
            if hasattr(module, "dt"):
                stack.enter_context(mock.patch.object(module, "dt", FAKE_DT))
        yield


def router(routes):
    """A fake api_all: routes maps a path to a list, or to a function (path, params) -> list."""
    def fake(path, params=None):
        value = routes[path]
        return value(path, params) if callable(value) else value
    return fake


def account(id, name, balance, role=None, kind="asset", active=True, include=True):
    return {"id": id, "attributes": {"name": name, "current_balance": str(balance), "type": kind, "active": active,
                                     "include_net_worth": include, "account_role": role}}


class Helpers(unittest.TestCase):
    def test_host_name(self):
        for raw, want in [("localhost:8787", "localhost"), ("LocalHost", "localhost"), ("cairn.test:8787", "cairn.test"),
                          ("[::1]:8787", "[::1]"), ("[::1]", "[::1]"), ("", ""), (None, "")]:
            self.assertEqual(app.host_name(raw), want, raw)

    def test_month_bounds(self):
        self.assertEqual(firefly.month_bounds(2026, 2), ("2026-02-01", "2026-02-28"))
        self.assertEqual(firefly.month_bounds(2028, 2), ("2028-02-01", "2028-02-29"))
        self.assertEqual(firefly.month_bounds(2026, 12), ("2026-12-01", "2026-12-31"))

    def test_months_back_crosses_the_year_and_ends_now(self):
        with fake_dt():
            result = firefly.months_back(14)
        self.assertEqual(len(result), 14)
        self.assertEqual(result[-1], (2026, 11))
        self.assertEqual(result[0], (2025, 10))
        self.assertEqual(result[2], (2025, 12)); self.assertEqual(result[3], (2026, 1))

    def test_money_and_clean_date(self):
        self.assertEqual(firefly.money("12.5"), 12.5)
        self.assertEqual(firefly.money("3.14159"), 3.14)
        self.assertEqual(firefly.money(None), 0)
        self.assertIsNone(goals.clean_date(""))
        self.assertEqual(goals.clean_date("2027-01-31"), "2027-01-31")
        with self.assertRaises(ValueError):
            goals.clean_date("31/01/2027")

    def test_read_positions(self):
        with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, encoding="utf-8") as f:
            f.write("# symbol quantity label\nCW8.PA 2 ETF Monde\n\nespeces 3.2\nbad line\nXYZ notanumber\nESE.PA 5 pru=41,5 BNP S&P 500\n")
        try:
            with mock.patch.object(invest, "PEA_POSITIONS", f.name):
                self.assertEqual(invest.read_positions(), [
                    {"symbol": "CW8.PA", "quantity": 2.0, "label": "ETF Monde", "pru": None},
                    {"symbol": "especes", "quantity": 3.2, "label": "", "pru": None},
                    {"symbol": "ESE.PA", "quantity": 5.0, "label": "BNP S&P 500", "pru": 41.5}])
        finally:
            os.unlink(f.name)
        with mock.patch.object(invest, "PEA_POSITIONS", "/nonexistent/pea.txt"):
            self.assertIsNone(invest.read_positions())


class BreakdownTests(unittest.TestCase):
    def read(self, text):
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as f:
            f.write(text)
        try:
            with mock.patch.object(invest, "PEA_BREAKDOWN", f.name):
                return invest.read_breakdown()
        finally:
            os.unlink(f.name)

    def test_split_label_takes_the_pru_word_out_of_the_comment(self):
        self.assertEqual(invest.split_label("pru=412.5 Amundi MSCI World"), ("Amundi MSCI World", 412.5))
        self.assertEqual(invest.split_label("MSCI pru=3,2"), ("MSCI", 3.2))
        self.assertEqual(invest.split_label("sans pru"), ("sans pru", None))
        self.assertEqual(invest.split_label("pru=abc"), ("pru=abc", None))

    def test_a_good_file_is_read_and_bad_parts_are_dropped(self):
        got = self.read('{"_note": "x", "CW8.PA": {"classe": "Actions", "zones": {"US": 70, "EU": "x", "JP": -1, "ok": true}, "secteurs": 3}, "BAD": 5}')
        self.assertEqual(got, {"CW8.PA": {"classe": "Actions", "zones": {"US": 70.0}, "secteurs": {}}})

    def test_no_file_or_unusable_file_gives_none(self):
        self.assertIsNone(self.read("not json")); self.assertIsNone(self.read("[1]")); self.assertIsNone(self.read("{}"))
        with mock.patch.object(invest, "PEA_BREAKDOWN", "/nonexistent/x.json"):
            self.assertIsNone(invest.read_breakdown())


class LineHistoryTests(unittest.TestCase):
    LINES = [{"symbol": "CW8.PA", "quantity": 2.0, "label": "", "pru": None}, {"symbol": "especes", "quantity": 5.0, "label": "", "pru": None}]

    def test_only_symbols_of_the_file_are_served(self):
        with mock.patch.object(invest, "read_positions", return_value=self.LINES), mock.patch.object(invest, "yahoo_history") as history:
            for symbol, span in (("AAPL", "1y"), ("especes", "1y"), ("CW8.PA", "10y")):
                with self.assertRaises(ValueError, msg=symbol + span):
                    invest.line_history(symbol, span)
            history.assert_not_called()
        with mock.patch.object(invest, "read_positions", return_value=None), self.assertRaises(ValueError):
            invest.line_history("CW8.PA", "1y")

    def test_prices_are_cut_to_the_period(self):
        today = datetime.date.today()
        old, recent = (today - datetime.timedelta(days=60)).isoformat(), (today - datetime.timedelta(days=5)).isoformat()
        with mock.patch.object(invest, "read_positions", return_value=self.LINES), mock.patch.object(invest, "yahoo_history", return_value=[[old, 1.0], [recent, 2.0]]):
            self.assertEqual(invest.line_history("CW8.PA", "1m")["prices"], [[recent, 2.0]])
        with mock.patch.object(invest, "read_positions", return_value=self.LINES), mock.patch.object(invest, "yahoo_history", return_value=None), self.assertRaises(ValueError):
            invest.line_history("CW8.PA", "1m")


class ApiLayerTests(unittest.TestCase):
    def test_api_all_follows_every_page(self):
        pages = {1: {"data": [1, 2], "meta": {"pagination": {"total_pages": 3}}}, 2: {"data": [3], "meta": {"pagination": {"total_pages": 3}}},
                 3: {"data": [4], "meta": {"pagination": {"total_pages": 3}}}}
        with mock.patch.object(firefly, "api", lambda path, params=None: pages[params["page"]]):
            self.assertEqual(firefly.api_all("/things"), [1, 2, 3, 4])

    def test_searches_read_every_page(self):
        def tx(id):
            return {"transaction_journal_id": id, "date": "2026-10-05T00:00:00+01:00", "type": "withdrawal", "description": "d", "amount": "1",
                    "category_name": None, "budget_name": None, "source_id": "1", "source_name": "s", "destination_id": "9", "destination_name": "d", "notes": None, "bill_name": None}
        pages = {1: {"data": [{"id": "g", "attributes": {"transactions": [tx(1)]}}], "meta": {"pagination": {"total_pages": 2}}},
                 2: {"data": [{"id": "g", "attributes": {"transactions": [tx(2)]}}], "meta": {"pagination": {"total_pages": 2}}}}
        with mock.patch.object(firefly, "api", lambda path, params=None: pages[params["page"]]), \
             mock.patch.object(firefly, "api_all", router({"/accounts": [account("1", "Compte", 0)]})):
            self.assertEqual([t["id"] for t in transactions.month_transactions("2026-10")], [2, 1])
            self.assertEqual(figures.expense_tree("2026-10"), {"Sans budget": {firefly.UNCATEGORISED: 2.0}})

    def fail_with(self, code, payload):
        error = urllib.error.HTTPError("http://x", code, "err", {}, None)
        error.read = lambda: payload
        return mock.patch.object(urllib.request, "urlopen", mock.Mock(side_effect=error))

    def test_api_write_turns_firefly_validation_errors_into_messages(self):
        body = json.dumps({"message": "The given data was invalid.", "errors": {"name": ["Name is taken."], "amount": ["Too big.", "Too odd."]}}).encode()
        with self.fail_with(422, body), self.assertRaises(ValueError) as ctx:
            firefly.api_write("POST", "/piggy-banks", {})
        self.assertEqual(str(ctx.exception), "Name is taken. Too big. Too odd.")
        with self.fail_with(400, json.dumps({"message": "Nope"}).encode()), self.assertRaises(ValueError) as ctx:
            firefly.api_write("PUT", "/piggy-banks/1", {})
        self.assertEqual(str(ctx.exception), "Nope")
        with self.fail_with(500, b"<html>oops</html>"), self.assertRaises(ValueError) as ctx:
            firefly.api_write("DELETE", "/piggy-banks/1")
        self.assertEqual(str(ctx.exception), "Firefly III answered 500")

    def test_api_write_returns_the_json_answer_or_none(self):
        class Reply:
            def __init__(self, data): self.data = data
            def read(self): return self.data
            def __enter__(self): return self
            def __exit__(self, *a): return False
        with mock.patch.object(urllib.request, "urlopen", return_value=Reply(b'{"a": 1}')):
            self.assertEqual(firefly.api_write("POST", "/x", {}), {"a": 1})
        with mock.patch.object(urllib.request, "urlopen", return_value=Reply(b"")):
            self.assertIsNone(firefly.api_write("DELETE", "/x"))


class CacheTests(unittest.TestCase):
    def test_hit_within_ttl_then_remake(self):
        cache, calls = ttlcache.Cache(60), []
        make = lambda: calls.append(1) or len(calls)
        self.assertEqual(cache.get("k", make), 1)
        self.assertEqual(cache.get("k", make), 1)
        cache.ttl = 0
        self.assertEqual(cache.get("k", make), 2)

    def test_concurrent_loads_share_one_call(self):
        cache, calls, release = ttlcache.Cache(60), [], threading.Event()

        def slow():
            calls.append(1); release.wait(2); return "v"
        results = []
        threads = [threading.Thread(target=lambda: results.append(cache.get("k", slow))) for _ in range(5)]
        for t in threads: t.start()
        time.sleep(0.2); release.set()
        for t in threads: t.join(3)
        self.assertEqual(results, ["v"] * 5)
        self.assertEqual(len(calls), 1)

    def test_a_slow_key_does_not_block_another_key(self):
        cache, release = ttlcache.Cache(60), threading.Event()
        threading.Thread(target=lambda: cache.get("slow", lambda: release.wait(3)), daemon=True).start()
        time.sleep(0.1)
        start = time.time()
        self.assertEqual(cache.get("fast", lambda: "ok"), "ok")
        self.assertLess(time.time() - start, 1)
        release.set()

    def test_stale_value_is_served_when_the_refresh_fails(self):
        cache = ttlcache.Cache(0)
        cache.get("k", lambda: "old")
        def boom(): raise urllib.error.URLError("down")
        self.assertEqual(cache.get("k", boom), "old")

    def test_failure_without_a_stale_value_propagates_and_is_not_cached(self):
        cache = ttlcache.Cache(60)
        with self.assertRaises(ValueError):
            cache.get("k", lambda: (_ for _ in ()).throw(ValueError("x")))
        self.assertEqual(cache.get("k", lambda: "now"), "now")

    def test_expire_all_keeps_a_fallback_and_drop_removes(self):
        cache, calls = ttlcache.Cache(60), []
        cache.get("a", lambda: calls.append(1) or "one")
        cache.expire_all()
        self.assertEqual(cache.get("a", lambda: "two"), "two")        # stale: rebuilt
        cache.expire_all()
        def boom(): raise RuntimeError
        self.assertEqual(cache.get("a", boom), "two")                 # but kept as fallback
        cache.drop("a")
        with self.assertRaises(RuntimeError):
            cache.get("a", boom)


class FigureTests(unittest.TestCase):
    def test_net_worth_groups_accounts(self):
        assets = [account("1", "Compte courant", 100, "defaultAsset"), account("2", "Livret A", 4000, "savingAsset"),
                  account("3", "PEA Bourse", 500.5, "defaultAsset"), account("4", "Dette papa", -300, "defaultAsset"),
                  account("5", "Fermé", 999, active=False), account("6", "Hors total", 999, include=False)]
        debts = [account("7", "Prêt", -50, kind="liabilities")]
        with mock.patch.object(firefly, "api_all", lambda path, params=None: debts if params["type"] == "liabilities" else assets):
            nw = figures.net_worth_at("2026-10-31")
        self.assertEqual((nw["courant"], nw["epargne"], nw["investissements"], nw["dettes"]), (100, 4000, 500.5, -350))
        self.assertEqual(nw["total"], 4250.5)
        self.assertEqual(sorted(a["name"] for a in nw["accounts"]), ["Compte courant", "Dette papa", "Livret A", "PEA Bourse", "Prêt"])

    def test_by_category_uses_positive_amounts_and_the_uncategorised_rest(self):
        rows = {"expense/category": [{"name": "Courses", "difference": "-120.5"}, {"name": "Zero", "difference": "0"}],
                "expense/no-category": [{"difference": "-30"}]}
        with mock.patch.object(figures, "insight", lambda path, start, end, ids: rows[path]):
            got = figures.by_category("expense", "2026-10-01", "2026-10-31", ["1"])
        self.assertEqual(got, {"Courses": 120.5, firefly.UNCATEGORISED: 30.0})

    def test_bills_data(self):
        bills = [{"attributes": {"name": "Claude", "active": True, "amount_min": "20", "amount_max": "25", "repeat_freq": "monthly",
                                 "pay_dates": ["2026-11-21T00:00:00+01:00", "2026-12-21T00:00:00+01:00", "2025-01-01T00:00:00+01:00"]}},
                 {"attributes": {"name": "Old", "active": False, "amount_min": "1", "amount_max": "1", "repeat_freq": "monthly", "pay_dates": []}}]
        piggies = [{"attributes": {"name": "Voyage", "active": True, "current_amount": "10", "target_amount": "100", "target_date": "2027-01-31T00:00:00+01:00"}},
                   {"attributes": {"name": "Off", "active": False, "current_amount": "0", "target_amount": "1", "target_date": None}}]
        with fake_dt(), mock.patch.object(firefly, "api_all", router({"/bills": bills, "/piggy-banks": piggies})):
            got = figures.bills_data()
        self.assertEqual([b["name"] for b in got["bills"]], ["Claude"])
        self.assertEqual(got["bills"][0]["amount"], 22.5)
        self.assertEqual([(u["date"], u["amount"]) for u in got["upcoming"]], [("2026-11-21", 22.5), ("2026-12-21", 22.5)])
        self.assertEqual(got["piggies"], [{"name": "Voyage", "current": 10.0, "target": 100.0, "date": "2027-01-31"}])

    def test_month_transactions_filters_and_sorts(self):
        def t(id, date, kind, src, dst, cat="Courses", amount="10"):
            return {"transaction_journal_id": id, "date": date + "T10:00:00+01:00", "type": kind, "description": f"t{id}", "amount": amount,
                    "category_name": cat, "budget_name": None, "source_id": src, "source_name": "s", "destination_id": dst, "destination_name": "d", "notes": None, "bill_name": None}
        found = [t(1, "2026-10-05", "withdrawal", "1", "99"), t(2, "2026-10-09", "deposit", "99", "1"),
                 t(3, "2026-10-07", "withdrawal", "5", "99"),                  # from the PEA: not everyday
                 t(4, "2026-10-08", "withdrawal", "1", "99", cat="Valorisation"),
                 t(5, "2026-09-30", "withdrawal", "1", "99"),                  # outside the month
                 t(6, "2026-10-31", "transfer", "99", "1")]
        body = {"data": [{"id": "77", "attributes": {"transactions": found}}], "meta": {"pagination": {"total_pages": 1}}}
        with mock.patch.object(firefly, "api", lambda path, params=None: body), \
             mock.patch.object(firefly, "api_all", router({"/accounts": [account("1", "Compte", 0), account("5", "PEA Bourse", 0)]})):
            got = transactions.month_transactions("2026-10")
        self.assertEqual([x["id"] for x in got], [6, 2, 1])
        self.assertEqual(got[0]["date"], "2026-10-31")

    def test_range_transactions_covers_several_months_and_rejects_bad_spans(self):
        def t(id, date):
            return {"transaction_journal_id": id, "date": date + "T10:00:00+01:00", "type": "withdrawal", "description": "d", "amount": "1",
                    "category_name": None, "budget_name": None, "source_id": "1", "source_name": "s", "destination_id": "9", "destination_name": "d",
                    "notes": None, "bill_name": None}
        body = {"data": [{"id": "g", "attributes": {"transactions": [t(1, "2026-08-31"), t(2, "2026-09-15"), t(3, "2026-11-17"), t(4, "2026-11-18")]}}],
                "meta": {"pagination": {"total_pages": 1}}}
        with mock.patch.object(firefly, "api", lambda path, params=None: body), \
             mock.patch.object(firefly, "api_all", router({"/accounts": [account("1", "Compte", 0)]})):
            got = transactions.range_transactions("2026-09-01", "2026-11-17")
            for start, end in (("2026-11-17", "2026-09-01"), ("2020-01-01", "2026-11-17")):
                with self.assertRaises(ValueError):
                    transactions.range_transactions(start, end)
        self.assertEqual([x["id"] for x in got], [3, 2])

    def test_expense_tree_groups_by_budget_then_category(self):
        def t(cat, budget, amount, src="1"):
            return {"date": "2026-10-10T00:00:00+01:00", "source_id": src, "category_name": cat, "budget_name": budget, "amount": amount}
        body = {"data": [{"attributes": {"transactions": [t("Courses", "Vie courante", "10"), t("Courses", "Vie courante", "5.5"),
                                                          t("Cinéma", "Loisirs", "8"), t(None, None, "3"), t("Valorisation", None, "99"), t("X", "Y", "50", src="5")]}}],
                "meta": {"pagination": {"total_pages": 1}}}
        with mock.patch.object(firefly, "api", lambda path, params=None: body), \
             mock.patch.object(firefly, "api_all", router({"/accounts": [account("1", "Compte", 0), account("5", "PEA Bourse", 0)]})):
            tree = figures.expense_tree("2026-10")
        self.assertEqual(tree, {"Vie courante": {"Courses": 15.5}, "Loisirs": {"Cinéma": 8.0}, "Sans budget": {firefly.UNCATEGORISED: 3.0}})

    def test_pea_data_contributions_and_positions(self):
        pea = account("5", "PEA Bourse", 1000)
        def tx(date, src, dst, amount, cat=None):
            return {"attributes": {"transactions": [{"date": date + "T00:00:00+01:00", "source_id": src, "destination_id": dst, "amount": amount, "category_name": cat}]}}
        history = [tx("2026-08-10", "1", "5", "300"), tx("2026-08-20", "1", "5", "100"), tx("2026-09-05", "5", "1", "50"),
                   tx("2026-09-30", "9", "5", "40", cat="Valorisation"), tx("2026-10-02", "7", "8", "999")]
        quotes = {"CW8.PA": {"price": 100.0, "previous": 98.0}}
        positions = [{"symbol": "CW8.PA", "quantity": 2.0, "label": "ETF", "pru": 90.0}, {"symbol": "especes", "quantity": 3.2, "label": ""},
                     {"symbol": "NOPE.PA", "quantity": 1.0, "label": ""}]
        with mock.patch.object(firefly, "api_all", router({"/accounts": [pea, account("1", "Compte", 0)], "/accounts/5/transactions": history})), \
             mock.patch.object(invest, "read_positions", lambda: positions), mock.patch.object(invest, "yahoo_quote", lambda s: quotes.get(s)):
            d = invest.pea_data()
        self.assertEqual(d["contributions"], {"2026-08": 400.0, "2026-09": -50.0})
        self.assertEqual(d["invested"], 350.0)
        self.assertEqual(d["cash"], 3.2)
        cw8 = d["positions"][0]
        self.assertEqual((cw8["value"], cw8["day"]), (200.0, 2.04))
        self.assertEqual((cw8["pru"], cw8["cost"]), (90.0, 180.0))
        self.assertIsNone(d["positions"][1]["price"]); self.assertIsNone(d["positions"][1]["value"])

    def test_pea_data_without_a_positions_file_counts_the_balance_as_cash(self):
        with mock.patch.object(firefly, "api_all", router({"/accounts": [account("5", "PEA Bourse", 123.4)], "/accounts/5/transactions": []})), \
             mock.patch.object(invest, "read_positions", lambda: None):
            d = invest.pea_data()
        self.assertFalse(d["has_file"]); self.assertEqual(d["cash"], 123.4)


class GoalsTests(unittest.TestCase):
    def piggy(self, id, name, current, target, deadline=None, account="Livret A"):
        return {"id": id, "attributes": {"name": name, "active": True, "current_amount": str(current), "target_amount": str(target),
                                         "target_date": deadline, "accounts": [{"name": account, "current_amount": str(current)}]}}

    def run_goals(self, piggies, events, file_goals=(), now_balance=2000, before_balance=1000):
        def accounts(path, params):
            return [account("1", "Livret A", before_balance if params and params.get("date") else now_balance)]
        routes = {"/accounts": accounts, "/piggy-banks": piggies}
        routes.update({f"/piggy-banks/{p['id']}/events": events.get(p["id"], []) for p in piggies})
        with fake_dt(), mock.patch.object(firefly, "api_all", router(routes)), \
             mock.patch.object(goals, "read_goal_file", lambda: list(file_goals)):
            return goals.goals_data()

    def by_name(self, data):
        return {g["name"]: g for g in data["goals"]}

    def test_statuses_pace_eta_and_needed_monthly(self):
        recent = [{"attributes": {"amount": "300", "created_at": "2026-10-01T00:00:00+01:00"}}]
        old = [{"attributes": {"amount": "5000", "created_at": "2026-01-01T00:00:00+01:00"}}]   # before the window: no pace
        piggies = [self.piggy("1", "Fini", 100, 100), self.piggy("2", "Bien parti", 400, 1000, "2027-12-31"),
                   self.piggy("3", "En retard", 400, 1000, "2027-01-31"), self.piggy("4", "Immobile", 50, 500, "2027-06-30")]
        goals = self.by_name(self.run_goals(piggies, {"2": recent, "3": recent, "4": old}))
        self.assertEqual(goals["Fini"]["status"], "reached"); self.assertEqual(goals["Fini"]["remaining"], 0)
        self.assertEqual(goals["Bien parti"]["status"], "on_track"); self.assertTrue(goals["Bien parti"]["eta"].startswith("2027-04"))
        self.assertGreater(goals["Bien parti"]["pace"], 100)
        self.assertEqual(goals["En retard"]["status"], "late")
        self.assertAlmostEqual(goals["En retard"]["needed_monthly"], 600 / (((datetime.date(2027, 1, 31) - TODAY).days) / 30.44), places=1)
        self.assertEqual(goals["Immobile"]["status"], "stalled"); self.assertNotIn("eta", goals["Immobile"])

    def test_free_money_excludes_what_other_piggy_banks_hold(self):
        data = self.run_goals([self.piggy("1", "A", 300, 1000), self.piggy("2", "B", 200, 1000)], {})
        self.assertEqual({a["name"]: a["free"] for a in data["accounts"]}, {"Livret A": 1500.0})
        self.assertEqual(self.by_name(data)["A"]["free"], 1500.0)

    def test_goals_file_adds_account_goals_but_never_piggy_ones_twice(self):
        file_goals = [{"name": "Apport", "account": "Livret A", "target": 5000, "date": "2027-11-17"},
                      {"name": "Fantôme", "account": "Inconnu", "target": 1},
                      {"name": "A", "piggy": "A", "target": 777}]
        data = self.run_goals([self.piggy("1", "A", 100, 1000)], {}, file_goals)
        goals = self.by_name(data)
        self.assertEqual(sorted(goals), ["A", "Apport"])
        self.assertEqual(goals["A"]["target"], 777.0, "a goal naming a piggy bank overrides its target")
        apport = goals["Apport"]
        self.assertFalse(apport["editable"]); self.assertEqual(apport["balance"], 2000.0)
        self.assertGreater(apport["pace"], 0)                    # balance grew 1000 over the window


class TripTests(unittest.TestCase):
    CFG = {"name": "Japon", "start": datetime.date(2027, 1, 29), "end": datetime.date(2027, 2, 19), "budget": 2200.0, "tag": "japon", "piggy": ""}

    def row(self, id, date, amount, type="withdrawal", bill=None, category="Voyage"):
        return {"id": id, "date": date, "type": type, "amount": amount, "bill": bill, "category": category, "description": f"t{id}"}

    def test_counts_trip_withdrawals_and_tagged_bookings_but_not_bills_or_untagged_deposits(self):
        flights = self.row(1, "2026-12-01", 800)
        refund = self.row(2, "2026-12-20", 100, "deposit")
        in_trip = [self.row(3, "2027-02-01", 60), self.row(4, "2027-02-02", 40, bill="Netflix"),
                   self.row(5, "2027-02-02", 500, "deposit", category="Salaire"), self.row(6, "2027-02-03", 20, "transfer"),
                   flights, self.row(7, "2027-02-10", 30, "withdrawal", bill="Gym")]
        rows = trip.count_rows(self.CFG, in_trip, [flights, refund])
        self.assertEqual({r["id"]: r["amount"] for r in rows}, {1: 800.0, 2: -100.0, 3: 60.0})
        self.assertEqual({r["id"] for r in rows if r["booked"]}, {1, 2})

    def test_figures_before_during_after(self):
        rows = trip.count_rows(self.CFG, [self.row(3, "2027-02-01", 150), self.row(4, "2027-02-02", 50)], [self.row(1, "2026-12-01", 1000)])
        before = trip.figures(self.CFG, rows, datetime.date(2027, 1, 1))
        self.assertEqual((before["status"], before["days_to_go"], before["booked"], before["remaining"]), ("before", 28, 1000.0, 1000.0))
        self.assertEqual(before["daily_budget"], round(1200 / 22, 2))
        during = trip.figures(self.CFG, rows, datetime.date(2027, 2, 2))
        self.assertEqual((during["status"], during["day"], during["onsite"], during["today_spent"]), ("during", 5, 200.0, 50.0))
        self.assertEqual(during["today_allowance"], round((2200 - 1150) / 18, 2))
        self.assertEqual(during["ahead"], round(200 - 1200 / 22 * 5, 2))  # under the planned pace
        self.assertEqual(during["projected"], round(1000 + 200 / 5 * 22, 2))
        self.assertEqual([s["spent"] for s in during["series"][:6]], [0.0, 0.0, 0.0, 150.0, 200.0, None])
        self.assertEqual(during["series"][-1]["target"], 1200.0)
        self.assertEqual(during["categories"], [["Voyage", 1200.0]])
        after = trip.figures(self.CFG, rows, datetime.date(2027, 3, 1))
        self.assertEqual((after["status"], after["day"], after["spent"]), ("after", 22, 1200.0))

    def test_read_trip_validates_the_file(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "voyage.json")
            with mock.patch.object(trip, "TRIP_FILE", path):
                self.assertIsNone(trip.read_trip())
                with open(path, "w") as f:
                    json.dump({"start": "2027-01-29", "end": "2027-02-19", "budget": 3000, "tag": "japon"}, f)
                cfg = trip.read_trip()
                self.assertEqual((cfg["name"], cfg["budget"], cfg["start"]), ("Voyage", 3000.0, datetime.date(2027, 1, 29)))
                for bad in ({"start": "2027-02-19", "end": "2027-01-29", "budget": 1}, {"start": "x", "end": "y", "budget": 1}, {"start": "2027-01-29", "end": "2027-02-19", "budget": 0}):
                    with open(path, "w") as f:
                        json.dump(bad, f)
                    with self.assertRaises(ValueError):
                        trip.read_trip()


class PiggyValidation(unittest.TestCase):
    ACCOUNTS = [account("1", "Livret A", 1000)]

    def patched(self, piggies=(), write=None):
        routes = {"/accounts": self.ACCOUNTS, "/piggy-banks": list(piggies)}
        return mock.patch.object(firefly, "api_all", router(routes)), mock.patch.object(firefly, "api_write", write or mock.Mock())

    def test_create_rejects_bad_input(self):
        good = {"name": "Voyage", "target": 500, "account": "Livret A"}
        for patch, message in [({"name": " "}, "Nom"), ({"name": "x" * 61}, "Nom"), ({"target": 0}, "Nom ou montant"),
                               ({"target": 10_000_000}, "Nom ou montant"), ({"account": "Inconnu"}, "Compte inconnu")]:
            a, w = self.patched()
            with a, w as write, self.assertRaises(ValueError, msg=str(patch)) as ctx:
                goals.create_piggy({**good, **patch})
            self.assertIn(message, str(ctx.exception)); write.assert_not_called()
        a, w = self.patched([{"id": "9", "attributes": {"name": "Voyage"}}])
        with a, w, self.assertRaises(ValueError) as ctx:
            goals.create_piggy(good)
        self.assertIn("déjà", str(ctx.exception))

    def test_create_sends_the_right_payload(self):
        a, w = self.patched()
        with a, w as write, fake_dt():
            goals.create_piggy({"name": "Voyage", "target": "500", "account": "Livret A", "date": "2027-01-31"})
        method, path, payload = write.call_args.args
        self.assertEqual((method, path), ("POST", "/piggy-banks"))
        self.assertEqual(payload["target_amount"], "500.00"); self.assertEqual(payload["target_date"], "2027-01-31")
        self.assertEqual(payload["accounts"], [{"account_id": "1", "current_amount": "0"}]); self.assertEqual(payload["start_date"], "2026-11-17")

    def test_update_needs_something_to_change_and_a_known_piggy(self):
        piggy = {"id": "9", "attributes": {"name": "Voyage"}}
        a, w = self.patched([piggy])
        with a, w, self.assertRaises(ValueError) as ctx:
            goals.update_piggy({"name": "Voyage"})
        self.assertIn("Rien", str(ctx.exception))
        with a, w, self.assertRaises(ValueError) as ctx:
            goals.update_piggy({"name": "Inconnue", "target": 5})
        self.assertIn("Aucune tirelire", str(ctx.exception))
        with a, w, self.assertRaises(ValueError):
            goals.update_piggy({"name": "Voyage", "target": -1})

    def test_move_money(self):
        piggy = {"id": "9", "attributes": {"name": "Voyage", "accounts": [{"account_id": "1", "name": "Livret A", "current_amount": "50"}]}}
        a, w = self.patched([piggy])
        with a, w as write:
            goals.move_piggy({"name": "Voyage", "amount": 25})
            self.assertEqual(write.call_args.args[2]["accounts"], [{"account_id": "1", "current_amount": "75.00"}])
            for bad in (0, -60, 20_000_000):
                with self.assertRaises(ValueError, msg=str(bad)):
                    goals.move_piggy({"name": "Voyage", "amount": bad})
            self.assertEqual(write.call_count, 1)

    def test_move_translates_firefly_s_not_enough_money_error(self):
        piggy = {"id": "9", "attributes": {"name": "Voyage", "accounts": [{"account_id": "1", "name": "Livret A", "current_amount": "0"}]}}
        a, w = self.patched([piggy], write=mock.Mock(side_effect=ValueError("amount cannot be added")))
        with a, w, self.assertRaises(ValueError) as ctx:
            goals.move_piggy({"name": "Voyage", "amount": 10})
        self.assertIn("Pas assez d'argent libre", str(ctx.exception))


class CategorizeTests(unittest.TestCase):
    TAX = {"categories": ["Courses", "Transport"], "budgets": ["Vie courante"]}

    def test_past_transactions_without_a_category_get_filed_too(self):
        def hit(i, cat=None):
            return {"transaction_journal_id": i, "date": "2026-10-05T10:00:00+01:00", "type": "withdrawal", "description": f"Carrefour {i}", "amount": "10",
                    "category_name": cat, "budget_name": None, "source_id": "1", "source_name": "s", "destination_id": "99", "destination_name": "d",
                    "notes": None, "bill_name": None}
        body = {"data": [{"id": f"g{i}", "attributes": {"transactions": [hit(i)]}} for i in (7, 8, 9)]}
        lists = {"/accounts": [account("1", "Compte", 0)]}
        with mock.patch.object(firefly, "api", mock.Mock(return_value=body)) as api, \
             mock.patch.object(firefly, "api_all", router(lists)), fake_dt():
            rows = transactions.past_matches("  Carrefour ", "withdrawal")
            self.assertEqual([r["id"] for r in rows], [9, 8, 7])
            self.assertIn('description_contains:"Carrefour" has_no_category:true type:withdrawal date_after:2025-11-17', api.call_args.args[1]["query"])
            self.assertEqual(transactions.past_matches("ab", "withdrawal"), []); self.assertEqual(transactions.past_matches("Carrefour", "transfer"), [])

    def test_applying_a_rule_to_the_past_skips_the_edited_transaction(self):
        rows = [{"id": 7, "group": "g7"}, {"id": 8, "group": "g8"}]
        with mock.patch.object(transactions, "past_matches", return_value=rows):
            write = self.run_categorize({"category": "Courses", "budget": "Vie courante", "rule": "Carrefour", "past": True})
        puts = [c.args for c in write.call_args_list if c.args[0] == "PUT" and c.args[1].startswith("/transactions/")]
        self.assertEqual([p[1] for p in puts], ["/transactions/3", "/transactions/g8"])
        self.assertEqual(puts[1][2]["transactions"][0], {"transaction_journal_id": "8", "category_name": "Courses", "budget_name": "Vie courante"})

    def test_without_the_flag_the_past_is_left_alone(self):
        with mock.patch.object(transactions, "past_matches") as past:
            self.run_categorize({"category": "Courses", "rule": "Carrefour"})
        past.assert_not_called()

    def run_categorize(self, body, current=None, rules=()):
        current = {"transaction_journal_id": "7", "category_name": None, "type": "withdrawal", **(current or {})}
        reads = {"/transactions/3": {"data": {"attributes": {"transactions": [current]}}}}
        lists = {"/rules": [{"id": "5", "attributes": {"title": t}} for t in rules],
                 "/rule-groups": [{"id": "1", "attributes": {"title": transactions.RULE_GROUP}}]}
        with mock.patch.object(transactions, "taxonomy", return_value=self.TAX), \
                mock.patch.object(firefly, "api", side_effect=lambda path, *a, **k: reads[path]), \
                mock.patch.object(firefly, "api_all", side_effect=lambda path, *a, **k: lists[path]), \
                mock.patch.object(firefly, "api_write") as write:
            transactions.categorize({"id": 7, "group": 3, **body})
        return write

    def test_sets_category_and_budget_without_firing_rules(self):
        write = self.run_categorize({"category": "Courses", "budget": "Vie courante"})
        (method, path, payload), = [c.args for c in write.call_args_list]
        self.assertEqual((method, path), ("PUT", "/transactions/3"))
        self.assertEqual(payload["transactions"], [{"transaction_journal_id": "7", "category_name": "Courses", "budget_name": "Vie courante"}])
        self.assertFalse(payload["apply_rules"])

    def test_unknown_names_and_valuations_are_refused(self):
        for patch, message in (({"category": "Inventée"}, "Catégorie"), ({"category": "Courses", "budget": "Zzz"}, "Budget")):
            with self.assertRaises(ValueError) as ctx:
                self.run_categorize(patch)
            self.assertIn(message, str(ctx.exception))
        with self.assertRaises(ValueError) as ctx:
            self.run_categorize({"category": "Courses"}, {"category_name": "Valorisation"})
        self.assertIn("PEA", str(ctx.exception))

    def test_only_spending_has_a_budget(self):
        write = self.run_categorize({"category": "Courses", "budget": "Vie courante"}, {"type": "deposit"})
        self.assertEqual(write.call_args.args[2]["transactions"][0]["budget_name"], "")

    def test_a_rule_is_created_or_replaced(self):
        write = self.run_categorize({"category": "Courses", "budget": "Vie courante", "rule": "Carrefour"})
        method, path, rule = write.call_args.args
        self.assertEqual((method, path, rule["title"]), ("POST", "/rules", "Carrefour → Courses"))
        self.assertEqual([a["type"] for a in rule["actions"]], ["set_category", "set_budget"])
        self.assertEqual(rule["triggers"][0], {**rule["triggers"][0], "type": "description_contains", "value": "Carrefour"})
        again = self.run_categorize({"category": "Courses", "rule": "Carrefour"}, rules=["Carrefour → Courses"])
        self.assertEqual(again.call_args.args[:2], ("PUT", "/rules/5"))
        with self.assertRaises(ValueError):
            self.run_categorize({"category": "Courses", "rule": "ab"})


class AlertsTests(unittest.TestCase):
    TODAY = datetime.date(2026, 11, 17)

    @staticmethod
    def tx(i, date, amount, cat="Courses", bill=None, kind="withdrawal"):
        return {"id": i, "date": date, "type": kind, "amount": amount, "category": cat, "bill": bill, "description": f"t{i}"}

    def history(self, current):
        tx = self.tx
        return {"2026-09": [tx(1, "2026-09-03", 20), tx(2, "2026-09-10", 25), tx(3, "2026-09-12", 22, bill="Netflix")],
                "2026-10": [tx(4, "2026-10-03", 18), tx(5, "2026-10-12", 22, bill="Netflix")], "2026-11": current}

    def test_an_expense_far_above_the_usual_is_flagged_only_when_recent(self):
        tx = self.tx
        got = transactions.alerts_from(self.history([tx(6, "2026-11-10", 120), tx(7, "2026-11-01", 900), tx(8, "2026-11-12", 40)]), self.TODAY)
        self.assertEqual([(u["description"], u["usual"]) for u in got["unusual"]], [("t6", 22.0)])

    def test_few_samples_or_small_amounts_are_not_unusual(self):
        tx = self.tx
        self.assertEqual(transactions.alerts_from({"2026-11": [tx(1, "2026-11-10", 400)]}, self.TODAY)["unusual"], [])
        self.assertEqual(transactions.alerts_from(self.history([tx(6, "2026-11-10", 49)]), self.TODAY)["unusual"], [])

    def test_a_subscription_price_change_shows_for_a_while(self):
        got = transactions.alerts_from(self.history([self.tx(8, "2026-11-14", 30, bill="Netflix")]), self.TODAY)
        self.assertEqual(got["price_changes"], [{"name": "Netflix", "before": 22, "now": 30, "date": "2026-11-14"}])
        same = transactions.alerts_from(self.history([self.tx(8, "2026-11-14", 22.1, bill="Netflix")]), self.TODAY)
        self.assertEqual(same["price_changes"], [])
        old = transactions.alerts_from(self.history([]), self.TODAY)  # the change of October is over by now
        self.assertEqual(old["price_changes"], [])

    def test_uncategorised_counts_spending_and_income_but_not_transfers(self):
        tx = self.tx
        got = transactions.alerts_from(self.history([tx(7, "2026-11-12", 14, cat=None), tx(8, "2026-11-13", 6.5, cat=None, kind="deposit"),
                                             tx(9, "2026-11-15", 500, cat=None, kind="transfer")]), self.TODAY)
        self.assertEqual(got["uncategorised"], {"count": 2, "amount": 20.5, "month": "2026-11"})
        self.assertEqual(transactions.alerts_from(self.history([]), self.TODAY)["uncategorised"], {"count": 0, "amount": 0.0, "month": None})


class SearchTests(unittest.TestCase):
    @staticmethod
    def hit(i, src, dst, kind="withdrawal", cat="Courses", date="2026-10-05"):
        return {"transaction_journal_id": i, "date": date + "T10:00:00+01:00", "type": kind, "description": f"Carrefour {i}", "amount": "10",
                "category_name": cat, "budget_name": None, "source_id": src, "source_name": "s", "destination_id": dst,
                "destination_name": "d", "notes": None, "bill_name": None}

    def search(self, text, hits):
        body = {"data": [{"id": "g", "attributes": {"transactions": hits}}]}
        with mock.patch.object(firefly, "api", mock.Mock(return_value=body)) as api, \
             mock.patch.object(firefly, "api_all", router({"/accounts": [account("1", "Compte", 0), account("5", "PEA Bourse", 0)]})):
            return transactions.search_transactions(text), api

    def test_short_text_asks_nothing(self):
        got, api = self.search("a", [])
        self.assertEqual(got, []); api.assert_not_called()

    def test_keeps_everyday_hits_newest_first_and_drops_the_pea_and_valuations(self):
        hits = [self.hit(1, "1", "99"), self.hit(2, "5", "99"), self.hit(3, "1", "99", cat="Valorisation"),
                self.hit(4, "99", "1", kind="deposit", date="2026-11-02")]
        got, _ = self.search("carrefour", hits)
        self.assertEqual([t["id"] for t in got], [4, 1])

    def test_quotes_cannot_break_out_of_the_query(self):
        _, api = self.search('a" type:transfer "b', [])
        self.assertEqual(api.call_args.args[1]["query"], 'description_contains:"a type:transfer b"')


class BenchmarkTests(unittest.TestCase):
    def setUp(self):
        invest._last_good.clear()

    def history(self, payload):
        response = mock.MagicMock()
        response.__enter__.return_value = io.BytesIO(json.dumps(payload).encode())
        with mock.patch.object(urllib.request, "urlopen", return_value=response):
            return invest.yahoo_history("CW8.PA", "2026-09-10")

    def chart(self, currency="EUR"):
        return {"chart": {"result": [{"meta": {"currency": currency}, "timestamp": [1788000000, 1788086400, 1788172800],
                                      "indicators": {"quote": [{"close": [100.123456, None, 101.5]}]}}]}}

    def test_keeps_dated_closes_and_skips_missing_ones(self):
        got = self.history(self.chart())
        self.assertEqual([c for _, c in got], [100.1235, 101.5])
        self.assertRegex(got[0][0], r"^\d{4}-\d{2}-\d{2}$")

    def test_other_currencies_and_bad_answers_give_none(self):
        self.assertIsNone(self.history(self.chart("USD")))
        self.assertIsNone(self.history({"chart": {"result": None}}))

    def test_no_deposit_means_no_benchmark_and_no_call(self):
        with mock.patch.object(invest, "yahoo_history") as call:
            self.assertIsNone(invest.benchmark_data([]))
            call.assert_not_called()
            call.return_value = [["2026-09-10", 1.0]]
            got = invest.benchmark_data([{"date": "2026-09-28", "amount": 10.0}])
        self.assertEqual((got["symbol"], got["prices"]), (invest.BENCHMARK, [["2026-09-10", 1.0]]))
        self.assertEqual(call.call_args.args[1], "2026-09-28")


class ReviewTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        patcher = mock.patch.object(reviews, "BILANS_DIR", self.dir.name)
        patcher.start(); self.addCleanup(patcher.stop); self.addCleanup(self.dir.cleanup)

    def write(self, name, content):
        with open(os.path.join(self.dir.name, name), "w", encoding="utf-8") as f:
            f.write(content if isinstance(content, str) else json.dumps(content))

    def review(self, month, headline="Bon mois", **facts):
        self.write(f"{month}.facts.json", {"month": month, "earned": 100, "saved": 40, "transactions": [{"id": "secret"}],
                                           "largest": [{"type": "deposit"}, {"type": "withdrawal", "id": "1"}], **facts})
        self.write(f"{month}.comments.json", {"headline": headline, "highlights": []})

    def test_lists_months_newest_first_and_ignores_incomplete_or_broken_ones(self):
        self.review("2026-09", "Septembre"); self.review("2026-10", "Octobre")
        self.write("2026-08.comments.json", {"headline": "sans chiffres"})   # no facts file
        self.write("2026-07.comments.json", "not json"); self.write("2026-07.facts.json", "{}")
        self.assertEqual([r["month"] for r in reviews.reviews_list()], ["2026-10", "2026-09"])
        self.assertEqual(reviews.reviews_list()[0]["headline"], "Octobre")

    def test_no_folder_means_no_reviews(self):
        with mock.patch.object(reviews, "BILANS_DIR", os.path.join(self.dir.name, "absent")):
            self.assertEqual(reviews.reviews_list(), [])

    def test_a_review_keeps_the_figures_but_not_every_transaction(self):
        self.review("2026-10"); self.write("2026-10.html", "<p>x</p>")
        got = reviews.review_data("2026-10")
        self.assertNotIn("transactions", got["facts"]); self.assertEqual(got["facts"]["earned"], 100)
        self.assertEqual(got["facts"]["largest"], [{"type": "withdrawal", "id": "1"}]); self.assertTrue(got["has_html"])
        with self.assertRaises(KeyError):
            reviews.review_data("2026-01")

    def test_the_month_cannot_climb_out_of_the_folder(self):
        for bad in ("../etc/passwd", "2026-13", "2026-1", "2026-10/../x"):
            with self.assertRaises(ValueError, msg=bad):
                reviews.read_review_file(bad, "html")


class PeaKindTests(unittest.TestCase):
    def test_categories_decide_what_a_pea_transaction_is(self):
        for category, kind in (("Dividendes", "dividend"), ("dividende ETF", "dividend"), ("Frais de courtage", "fee"),
                               ("Commissions", "fee"), ("Valo", "flow"), (None, "flow"), ("Virements émis", "flow")):
            self.assertEqual(invest.pea_kind(category), kind, category)

    def test_dividends_and_fees_stay_out_of_the_deposits(self):
        pea = account("5", "PEA Bourse", 1000)
        def tx(date, src, dst, amount, cat=None):
            return {"attributes": {"transactions": [{"date": date + "T00:00:00+01:00", "source_id": src, "destination_id": dst, "amount": amount, "category_name": cat}]}}
        history = [tx("2026-08-10", "1", "5", "300"), tx("2026-09-01", "9", "5", "4.5", cat="Dividendes"), tx("2026-09-02", "5", "8", "1.2", cat="Frais de courtage")]
        with mock.patch.object(firefly, "api_all", router({"/accounts": [pea], "/accounts/5/transactions": history})), \
             mock.patch.object(invest, "read_positions", return_value=None), mock.patch.object(invest, "benchmark_data", return_value=None):
            got = invest.pea_data()
        self.assertEqual(got["invested"], 300.0); self.assertEqual([f["amount"] for f in got["flows"]], [300.0])
        self.assertEqual(got["dividends"], [{"date": "2026-09-01", "amount": 4.5}])
        self.assertEqual(got["fees"], [{"date": "2026-09-02", "amount": 1.2}])


class CreateTransactionTests(unittest.TestCase):
    TAX = {"categories": ["Courses"], "budgets": ["Vie courante"], "accounts": ["Compte de dépot"]}
    GOOD = {"kind": "expense", "amount": "12,50", "description": " Boulangerie  ", "date": "2026-11-16", "account": "Compte de dépot",
            "category": "Courses", "budget": "Vie courante"}

    def create(self, **patch):
        body = {**self.GOOD, **patch}
        with mock.patch.object(transactions, "taxonomy", return_value=self.TAX), mock.patch.object(firefly, "api_write") as write, \
             fake_dt():
            transactions.create_transaction(body)
        return write

    def test_an_expense_is_posted_from_the_account_and_rules_still_run(self):
        method, path, payload = self.create().call_args.args
        self.assertEqual((method, path, payload["apply_rules"]), ("POST", "/transactions", True))
        self.assertEqual(payload["transactions"], [{"type": "withdrawal", "date": "2026-11-16", "amount": "12.50", "description": "Boulangerie",
            "source_name": "Compte de dépot", "destination_name": "Boulangerie", "category_name": "Courses", "budget_name": "Vie courante"}])

    def test_an_income_goes_to_the_account_and_has_no_budget(self):
        entry = self.create(kind="income", category="").call_args.args[2]["transactions"][0]
        self.assertEqual((entry["type"], entry["source_name"], entry["destination_name"]), ("deposit", "Boulangerie", "Compte de dépot"))
        self.assertNotIn("budget_name", entry); self.assertNotIn("category_name", entry)

    def test_bad_input_is_refused_before_anything_is_written(self):
        for patch, message in (({"kind": "transfer"}, "Type"), ({"amount": "0"}, "Montant"), ({"amount": "abc"}, "Montant"), ({"amount": "-5"}, "Montant"),
                               ({"description": "  "}, "libellé"), ({"description": "x" * 121}, "libellé"), ({"date": "demain"}, "Date"),
                               ({"date": "2026-11-18"}, "futur"), ({"account": "PEA Bourse"}, "Compte"), ({"category": "Valorisation"}, "Catégorie"),
                               ({"budget": "Zzz"}, "Budget")):
            with mock.patch.object(firefly, "api_write") as write, self.assertRaises(ValueError, msg=str(patch)) as ctx:
                with mock.patch.object(transactions, "taxonomy", return_value=self.TAX), fake_dt():
                    transactions.create_transaction({**self.GOOD, **patch})
            self.assertIn(message, str(ctx.exception)); write.assert_not_called()


class SuggestionTests(unittest.TestCase):
    TAX = {"categories": ["Aide familiale"], "budgets": [], "accounts": []}

    def apply(self, current_category=None, **body):
        journal = {"data": {"id": "30", "attributes": {"transactions": [{"transaction_journal_id": "492", "category_name": current_category}]}}}
        with mock.patch.object(transactions, "taxonomy", return_value=self.TAX), mock.patch.object(firefly, "api", return_value=journal) as read, \
             mock.patch.object(firefly, "api_write") as write:
            transactions.apply_suggestion({"id": 492, "category": "Aide familiale", **body})
        return read, write

    def test_only_the_category_is_set_and_the_group_is_found_from_the_journal(self):
        read, write = self.apply()
        self.assertEqual(read.call_args.args[0], "/transaction-journals/492")
        method, path, payload = write.call_args.args
        self.assertEqual((method, path), ("PUT", "/transactions/30"))
        self.assertEqual(payload["transactions"], [{"transaction_journal_id": "492", "category_name": "Aide familiale"}])

    def test_it_never_replaces_a_category_nor_accepts_an_unknown_one(self):
        with self.assertRaises(ValueError) as ctx:
            self.apply(current_category="Courses")
        self.assertIn("déjà", str(ctx.exception))
        for category in ("", "Inventée"):
            with self.assertRaises(ValueError):
                self.apply(category=category)

    def test_the_review_drops_what_was_filed_since_and_survives_a_failure(self):
        rows = [{"id": "539"}, {"id": "492"}]
        body = {"data": [{"attributes": {"transactions": [{"transaction_journal_id": "492"}]}}]}
        with mock.patch.object(firefly, "api", return_value=body):
            self.assertEqual(reviews.still_uncategorised(rows, "2026-10-01", "2026-10-31"), [{"id": "492"}])
        with mock.patch.object(firefly, "api", side_effect=urllib.error.URLError("down")):
            self.assertEqual(reviews.still_uncategorised(rows, "2026-10-01", "2026-10-31"), rows)
        self.assertEqual(reviews.still_uncategorised([], "2026-10-01", "2026-10-31"), [])


class YahooFallbackTests(unittest.TestCase):
    def setUp(self):
        invest._last_good.clear()

    @staticmethod
    def answer(price, currency="EUR"):
        response = mock.MagicMock()
        payload = {"chart": {"result": [{"meta": {"currency": currency, "regularMarketPrice": price, "chartPreviousClose": price - 1}}]}}
        response.__enter__.return_value = io.BytesIO(json.dumps(payload).encode())
        return response

    def test_the_second_host_is_tried_when_the_first_fails(self):
        calls = []
        def fake(request, timeout):
            calls.append(request.full_url)
            if "query1" in request.full_url:
                raise urllib.error.URLError("down")
            return self.answer(100.0)
        with mock.patch.object(urllib.request, "urlopen", fake):
            self.assertEqual(invest.yahoo_quote("CW8.PA"), {"price": 100.0, "previous": 99.0})
        self.assertEqual(len(calls), 2); self.assertIn("query2", calls[1])

    def test_when_yahoo_is_down_the_last_price_comes_back_marked_with_its_day(self):
        with mock.patch.object(urllib.request, "urlopen", return_value=self.answer(100.0)):
            invest.yahoo_quote("CW8.PA")
        with mock.patch.object(urllib.request, "urlopen", side_effect=urllib.error.URLError("down")):
            got = invest.yahoo_quote("CW8.PA")
            self.assertEqual((got["price"], got["as_of"]), (100.0, datetime.date.today().isoformat()))
            self.assertIsNone(invest.yahoo_quote("OTHER.PA"), "nothing known about a symbol never seen")

    def test_a_fresh_answer_has_no_as_of_and_a_non_euro_one_is_refused(self):
        with mock.patch.object(urllib.request, "urlopen", return_value=self.answer(100.0)):
            self.assertNotIn("as_of", invest.yahoo_quote("CW8.PA"))
        with mock.patch.object(urllib.request, "urlopen", return_value=self.answer(100.0, "USD")):
            self.assertIsNone(invest.yahoo_quote("SPY"))


class HttpTests(unittest.TestCase):
    """The real Handler on a local port, the data layer faked."""

    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
        cls.port = cls.server.server_address[1]
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown(); cls.server.server_close()

    def setUp(self):
        patcher = mock.patch.object(ttlcache, "cache", ttlcache.Cache(300))
        patcher.start(); self.addCleanup(patcher.stop)

    def request(self, method, path, headers=None, body=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        conn.request(method, path, body=body, headers=headers or {})
        r = conn.getresponse(); data = r.read(); conn.close()
        return r, data

    def test_health_and_unknown_paths(self):
        r, body = self.request("GET", "/healthz"); self.assertEqual((r.status, body), (200, b"ok"))
        self.assertEqual(self.request("GET", "/nope")[0].status, 404)

    def test_host_header_is_checked_against_dns_rebinding(self):
        self.assertEqual(self.request("GET", "/healthz", {"Host": "evil.example"})[0].status, 403)
        self.assertEqual(self.request("GET", "/healthz", {"Host": "cairn.test:8787"})[0].status, 200)
        self.assertEqual(self.request("GET", "/healthz", {"Host": "localhost"})[0].status, 200)

    def test_security_headers_on_every_answer(self):
        r, _ = self.request("GET", "/healthz")
        self.assertEqual(r.getheader("X-Content-Type-Options"), "nosniff")
        self.assertEqual(r.getheader("X-Frame-Options"), "DENY")
        self.assertEqual(r.getheader("Referrer-Policy"), "no-referrer")

    def test_page_is_gzipped_with_an_etag_and_revalidates(self):
        r, raw = self.request("GET", "/", {"Accept-Encoding": "gzip"})
        self.assertEqual(r.status, 200); self.assertEqual(r.getheader("Content-Encoding"), "gzip")
        self.assertIn(b"<title>Cairn</title>", gzip.decompress(raw))
        etag = r.getheader("ETag"); self.assertTrue(etag)
        self.assertEqual(r.getheader("Cache-Control"), "no-cache")
        r2, body2 = self.request("GET", "/", {"If-None-Match": etag})
        self.assertEqual((r2.status, body2), (304, b""))
        r3, plain = self.request("GET", "/")
        self.assertIsNone(r3.getheader("Content-Encoding")); self.assertIn(b"<title>Cairn</title>", plain)

    def test_modules_are_served_but_nothing_else_under_js(self):
        r, body = self.request("GET", "/js/main.js")
        self.assertEqual(r.status, 200); self.assertIn("javascript", r.getheader("Content-Type")); self.assertIn(b"import", body)
        for path in ("/js/package.json", "/js/missing.js", "/js/../app.py", "/js/%2e%2e/app.py", "/js/Main.js", "/js/", "/static/js/main.js", "/app.js"):
            self.assertEqual(self.request("GET", path)[0].status, 404, path)

    def test_every_module_imported_by_the_page_exists(self):
        import re
        base = os.path.join(app.HERE, "static", "js")
        for name in os.listdir(base):
            if not name.endswith(".js"): continue
            with open(os.path.join(base, name), encoding="utf-8") as f:
                imported = re.findall(r"from '\./([\w-]+\.js)'", f.read())
            for target in imported:
                self.assertTrue(os.path.isfile(os.path.join(base, target)), f"{name} imports missing {target}")

    def test_service_worker_precaches_exactly_the_modules(self):
        import re
        with open(os.path.join(app.HERE, "static", "sw.js"), encoding="utf-8") as f:
            listed = set(re.search(r"const MODULES = \[(.*?)\]", f.read()).group(1).replace("'", "").replace(" ", "").split(","))
        on_disk = {n[:-3] for n in os.listdir(os.path.join(app.HERE, "static", "js")) if n.endswith(".js")}
        self.assertEqual(listed, on_disk, "update MODULES in static/sw.js when a module is added or removed")

    def test_head_has_no_body(self):
        r, body = self.request("HEAD", "/healthz"); self.assertEqual((r.status, body), (200, b""))

    def test_api_data_is_cached_and_refresh_rebuilds(self):
        with mock.patch.object(figures, "build", mock.Mock(side_effect=lambda m: {"months": m, "n": time.time()})) as build:
            a = json.loads(self.request("GET", "/api/data?months=24")[1]); b = json.loads(self.request("GET", "/api/data?months=24")[1])
            self.assertEqual(a, b); self.assertEqual(build.call_count, 1)
            self.request("GET", "/api/data?months=24&refresh=1")
            self.assertEqual(build.call_count, 2)
            self.assertEqual(json.loads(self.request("GET", "/api/data?months=999")[1])["months"], app.MAX_MONTHS, "months is clamped")
            self.assertEqual(json.loads(self.request("GET", "/api/data?months=0")[1])["months"], 1)

    def test_refresh_serves_the_last_figures_if_firefly_is_down(self):
        with mock.patch.object(figures, "build", mock.Mock(return_value={"ok": 1})):
            self.request("GET", "/api/data?months=24")
        with mock.patch.object(figures, "build", mock.Mock(side_effect=urllib.error.URLError("down"))):
            r, body = self.request("GET", "/api/data?months=24&refresh=1")
        self.assertEqual((r.status, json.loads(body)), (200, {"ok": 1}))

    def test_errors_become_json_without_leaking_internals(self):
        with mock.patch.object(figures, "bills_data", mock.Mock(side_effect=urllib.error.URLError("refused"))):
            r, body = self.request("GET", "/api/bills")
        self.assertEqual(r.status, 502); self.assertIn("error", json.loads(body))
        ttlcache.cache = ttlcache.Cache(300)
        with mock.patch.object(figures, "bills_data", mock.Mock(side_effect=RuntimeError("secret token abc"))), mock.patch("builtins.print"):
            r, body = self.request("GET", "/api/bills")
        self.assertEqual(r.status, 500); self.assertNotIn(b"secret", body); self.assertEqual(json.loads(body), {"error": "Erreur interne"})

    def test_bad_month_is_a_502_not_a_crash(self):
        for path in ("/api/flow?month=zz", "/api/transactions?month=", "/api/budgets?month=2026-13"):
            self.assertEqual(self.request("GET", path)[0].status, 502, path)

    POST_HEADERS = {"Content-Type": "application/json", "X-Requested-With": "dashboard"}

    def post(self, body, headers=None, path="/api/piggy"):
        return self.request("POST", path, {**self.POST_HEADERS, **(headers or {})}, body if isinstance(body, (bytes, str)) else json.dumps(body))

    def test_post_needs_the_custom_header_json_and_a_same_site_origin(self):
        with mock.patch.object(goals, "create_piggy") as create:
            self.assertEqual(self.post({"action": "create"}, {"X-Requested-With": "other"})[0].status, 400)
            self.assertEqual(self.post({"action": "create"}, {"Content-Type": "text/plain"})[0].status, 400)
            self.assertEqual(self.post({"action": "create"}, {"Origin": "https://evil.example"})[0].status, 403)
            self.assertEqual(self.post({"action": "create"}, {"Host": "evil.example"})[0].status, 403)
            create.assert_not_called()
            self.assertEqual(self.post({"action": "create"}, {"Origin": "http://cairn.test:8787"})[0].status, 200)
            create.assert_called_once()

    def test_post_validates_the_body(self):
        self.assertEqual(self.post(b"not json")[0].status, 400)
        self.assertEqual(self.post({"action": "drop-everything"})[0].status, 400)
        self.assertEqual(self.post(json.dumps({"action": "create", "pad": "x" * 5000}))[0].status, 400, "body size is capped")
        self.assertEqual(self.post({"action": "create"}, path="/api/other")[0].status, 404)

    def test_post_returns_the_validation_message_and_refreshes_goals(self):
        with mock.patch.object(goals, "goals_data", mock.Mock(side_effect=lambda: {"n": time.time()})) as goals_mock:
            self.request("GET", "/api/goals"); self.request("GET", "/api/goals"); self.assertEqual(goals_mock.call_count, 1)
            with mock.patch.object(goals, "move_piggy", mock.Mock(side_effect=ValueError("Montant invalide"))):
                r, body = self.post({"action": "move"})
            self.assertEqual((r.status, json.loads(body)), (400, {"error": "Montant invalide"}))
            self.assertEqual(goals_mock.call_count, 1, "a failed write keeps the cache")
            with mock.patch.object(goals, "move_piggy"):
                self.assertEqual(self.post({"action": "move"})[0].status, 200)
            self.request("GET", "/api/goals"); self.assertEqual(goals_mock.call_count, 2, "a successful write drops the goals cache")

    def test_categorize_route_expires_every_cache(self):
        with mock.patch.object(transactions, "categorize") as cat, mock.patch.object(figures, "bills_data", mock.Mock(side_effect=lambda: {"n": time.time()})) as bills:
            self.request("GET", "/api/bills")
            self.assertEqual(self.post({"action": "categorize"}, path="/api/transaction")[0].status, 200)
            cat.assert_called_once()
            self.request("GET", "/api/bills"); self.assertEqual(bills.call_count, 2)
        self.assertEqual(self.post({"action": "create"}, path="/api/transaction")[0].status, 400)

    def test_post_unexpected_error_is_a_500(self):
        with mock.patch.object(goals, "delete_piggy", mock.Mock(side_effect=RuntimeError("boom"))), mock.patch("builtins.print"):
            r, body = self.post({"action": "delete"})
        self.assertEqual(r.status, 500); self.assertNotIn(b"boom", body)


if __name__ == "__main__":
    unittest.main()
