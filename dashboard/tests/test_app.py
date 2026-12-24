"""Tests of dashboard/app.py. Standard library only: python3 -m unittest discover -s dashboard/tests

Firefly III is never contacted: `api`, `api_all` and `api_write` are replaced by fakes, and the HTTP
tests run the real Handler on a local port.
"""
import base64
import contextlib
import datetime
import gzip
import hashlib
import http.client
import io
import json
import os
import re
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
import accounts, bank, figures, firefly, goals, invest, manage, owntransfers, plan, reviews, summary, transactions, trip, ttlcache  # noqa: E402

TODAY = datetime.date(2026, 11, 17)


class _SerialPool:
    def __init__(self, **_): pass
    def __enter__(self): return self
    def __exit__(self, *_): pass
    def map(self, f, xs): return list(map(f, xs))


class FakeDate(datetime.date):
    @classmethod
    def today(cls):
        return cls(TODAY.year, TODAY.month, TODAY.day)


FAKE_DT = types.SimpleNamespace(date=FakeDate, datetime=datetime.datetime, timedelta=datetime.timedelta)


@contextlib.contextmanager
def fake_dt():
    """Every module reads the date through its own `dt`: today is TODAY in all of them."""
    with contextlib.ExitStack() as stack:
        for module in (accounts, app, figures, firefly, goals, invest, plan, reviews, transactions, trip, ttlcache):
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


class OwnTransferTests(unittest.TestCase):
    ASSETS = {"1": "Compte de dépot", "2": "Livret A", "16": "Compte de dépot - Boursobank"}

    def tx(self, j, kind, amount, desc, src="99", dst="98", date="2026-12-07"):
        return {"group": str(j), "journal": str(j), "type": kind, "date": date, "amount": float(amount), "description": desc,
                "source_id": src, "source": self.ASSETS.get(src, "x"), "destination_id": dst, "destination": self.ASSETS.get(dst, "x")}

    def test_moves_with_the_unsynced_savings_account_become_transfers(self):
        rows = [self.tx(1, "deposit", 130, "VIREMENT EN VOTRE FAVEUR Ultra Trail Oisan M.       JOUBE Ultra Trail Oisan", dst="1"),
                self.tx(2, "deposit", 100, "VIREMENT EN VOTRE FAVEUR Week end Paris Axelle M.       J Week end Paris Axelle", dst="1"),
                self.tx(3, "deposit", 660, "VIREMENT EN VOTRE FAVEUR Billets d'avion, Japon M. Billets d'avion, Japon", dst="1"),
                self.tx(4, "withdrawal", 500, "VIREMENT EMIS WEB M. JOUBERT DE LA MOT Epargne Epargne Japon", src="1"),
                self.tx(5, "withdrawal", 100, "VIREMENT EMIS WEB M. JOUBERT DE LA MOTTE M", src="1"),
                # left alone: a parent's transfer, a friend paying back, a payout, a friend's name after M.
                self.tx(6, "deposit", 327, "VIREMENT EN VOTRE FAVEUR DE M.       JOUBERT DE LA MOTTE", dst="1"),
                self.tx(7, "deposit", 35, "VIREMENT EN VOTRE FAVEUR VIR INST de MLE AXELLE PATHIOT HotelParis HotelParis", dst="1"),
                self.tx(8, "deposit", 23, "VIREMENT EN VOTRE FAVEUR PayPal (Europe) Sarl et CIE SCA BlaBlaCar 1194455669", dst="1"),
                self.tx(9, "deposit", 40, "VIREMENT EN VOTRE FAVEUR Resto M.       DUPONT Resto", dst="1")]
        steps = owntransfers.plan(rows, self.ASSETS)
        self.assertEqual([(s["journal"], s["action"], s["source_id"], s["destination_id"]) for s in steps],
                         [("1", "convert", "2", "1"), ("2", "convert", "2", "1"), ("3", "convert", "2", "1"),
                          ("4", "convert", "1", "2"), ("5", "convert", "1", "2")])

    def test_a_move_between_two_synced_banks_is_kept_once(self):
        out = self.tx(10, "withdrawal", 100, "VIREMENT EMIS VIR INST vers Martin Joubert de", src="1", date="2026-12-07")
        back = self.tx(11, "deposit", 100, "VIR INST M. JOUBERT DE LA MOTTE M", dst="16", date="2026-12-08")
        other = self.tx(12, "withdrawal", 100, "VIREMENT EMIS VIR INST vers Eloise Defaye Cinema", src="1")
        steps = owntransfers.plan([out, back, other], self.ASSETS)
        self.assertEqual([(s["journal"], s["action"]) for s in steps], [("10", "convert"), ("11", "delete")])
        self.assertEqual((steps[0]["source_id"], steps[0]["destination_id"]), ("1", "16"))
        # one half already made a transfer by hand: the other one is a duplicate
        move = self.tx(13, "transfer", 100, "VIR INST M. JOUBERT DE LA MOTTE M", src="1", dst="16", date="2026-12-07")
        late = self.tx(14, "withdrawal", 100, "VIREMENT EMIS VIR INST vers Martin Joubert de", src="1", date="2026-12-07")
        far = self.tx(15, "withdrawal", 100, "VIREMENT EMIS VIR INST vers Martin Joubert de", src="1", date="2026-12-20")
        self.assertEqual([(s["journal"], s["action"]) for s in owntransfers.plan([move, late, far], self.ASSETS)], [("14", "delete")])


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

    def test_least_recently_used_keys_are_forgotten_past_the_cap(self):
        cache = ttlcache.Cache(60, max_keys=3)
        for k in "abc":
            cache.get(k, lambda k=k: k)
        cache.get("a", lambda: "remade")                                # a is used again: b is now the oldest
        cache.get("d", lambda: "d")
        self.assertEqual(len(cache), 3)
        self.assertEqual(cache.get("a", lambda: "remade"), "a", "a was kept")
        self.assertEqual(cache.get("b", lambda: "new b"), "new b", "b was forgotten")
        self.assertLessEqual(len(cache._locks), 4)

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


    def test_aged_value_is_served_at_once_and_rebuilt_in_the_background(self):
        cache, release, calls = ttlcache.Cache(60, stale=3600), threading.Event(), []
        cache.get("k", lambda: "old")
        cache._items["k"] = (time.time() - 120, "old")                # aged past the TTL
        def slow():
            calls.append(1); release.wait(3); return "new"
        start = time.time()
        self.assertEqual(cache.get("k", slow), "old")
        self.assertEqual(cache.get("k", slow), "old")                 # one rebuild at a time
        self.assertLess(time.time() - start, 1)
        release.set()
        for _ in range(50):
            if cache.get("k", slow) == "new": break
            time.sleep(0.02)
        self.assertEqual(cache.get("k", slow), "new")
        self.assertEqual(len(calls), 1)

    def test_expired_on_purpose_or_too_old_is_rebuilt_before_answering(self):
        cache = ttlcache.Cache(60, stale=3600)
        cache.get("k", lambda: "old")
        cache.expire_all()
        self.assertEqual(cache.get("k", lambda: "fresh"), "fresh")
        cache._items["k"] = (time.time() - 60 - 3601, "fresh")
        self.assertEqual(cache.get("k", lambda: "newer"), "newer")

    def test_background_rebuild_started_before_a_write_is_discarded(self):
        cache, release = ttlcache.Cache(60, stale=3600), threading.Event()
        cache.get("k", lambda: "old")
        cache._items["k"] = (time.time() - 120, "old")
        cache.get("k", lambda: release.wait(3) and "before write")
        cache.expire_all()
        release.set()
        time.sleep(0.2)
        self.assertEqual(cache.get("k", lambda: "after write"), "after write")


    def test_warm_up_fills_the_data_and_the_trip(self):
        with mock.patch.object(ttlcache, "cache", ttlcache.Cache(300)), \
             mock.patch.object(figures, "build", return_value={"d": 1}) as build, \
             mock.patch.object(trip, "trip_data", return_value={"t": 1}) as trip_data:
            app.warm_up()
            self.assertEqual(ttlcache.cache.get("trip", lambda: "rebuilt"), {"t": 1})
        build.assert_called_once_with(24)
        trip_data.assert_called_once()


def plan_months(earned, spent, accounts=None):
    """24 months of /api/data rows (the last one is the current, incomplete month)."""
    accounts = accounts or [{"name": "Compte courant", "group": "courant", "balance": 300},
                            {"name": "Livret A", "group": "epargne", "balance": 3000},
                            {"name": "Livret Jeune", "group": "epargne", "balance": 1600},
                            {"name": "PEA - Bourse", "group": "investissements", "balance": 500}]
    nw = {"courant": 300, "epargne": 4600, "investissements": 500, "dettes": 0, "total": 5400, "accounts": accounts}
    rows = []
    for i in range(24):
        y, m = divmod(2024 * 12 + 11 + i, 12)
        rows.append({"month": f"{y}-{m + 1:02d}", "earned": earned[i % len(earned)], "spent": spent[i % len(spent)],
                     "expenses": {}, "net_worth": nw})
    return rows


def plan_params(**over):
    st = plan.stats(plan_months([1500], [1000]))
    profile = {**plan.DEFAULTS, "horizon": 10, **over}
    env = plan.accounts(plan_months([1500], [1000])[-1]["net_worth"])
    return plan.build_params(profile, st, env, [], {"courant": 300, "dettes": 0}, datetime.date(2026, 12, 3))


class PlanTests(unittest.TestCase):
    def test_stats_use_the_last_twelve_complete_months(self):
        st = plan.stats(plan_months([1000, 2000], [900, 1500]))
        self.assertEqual(st["months"], 12)
        self.assertEqual(st["income_median"], 1500)
        self.assertEqual(st["negative_months"], 0)
        self.assertAlmostEqual(st["savings_rate"], 600 / 3000, 3)
        self.assertAlmostEqual(st["income_cv"], 0.33, 2)

    def test_accounts_are_sorted_into_envelopes(self):
        env = plan.accounts(plan_months([1], [1])[-1]["net_worth"])
        self.assertEqual((env["livret_a"], env["livret_jeune"], env["pea"]), (3000, 1600, 500))

    def test_reserve_months_depend_on_the_situation_and_income(self):
        st = {"income_cv": 0.1}
        self.assertEqual(plan.reserve_months({**plan.DEFAULTS, "situation": "cdi"}, st), 3)
        self.assertEqual(plan.reserve_months({**plan.DEFAULTS, "situation": "stage"}, {"income_cv": 0.5}), 5)
        self.assertEqual(plan.reserve_months({**plan.DEFAULTS, "emergency_months": 2}, st), 2)

    def test_split_feeds_dated_projects_then_reserve_then_home_then_long_term(self):
        p = plan_params(home_price=200000, home_year=2033)
        p["projects"] = [{"name": "Japon", "target": 1000, "balance": 0, "month": 4}]
        s = plan.start_state(p)
        s["reserve"] = 0
        f = plan.allocate(p, s, 1, 500)
        self.assertEqual(f["projects"]["Japon"], 250)                      # 1000 over 4 months
        self.assertEqual(f["reserve"], 250)                                # the reserve is under one month: all the rest
        self.assertEqual((f["home"], f["long_term"]), (0, 0))
        s["reserve"] = 10 ** 6                                             # reserve full: home, then the long term
        f = plan.allocate(p, s, 1, 5000)
        self.assertGreater(f["home"], 0)
        self.assertGreater(f["long_term"], 0)
        self.assertAlmostEqual(sum(f["projects"].values()) + f["reserve"] + f["home"] + f["long_term"], 5000)

    def test_dynamic_profile_starts_the_pea_while_the_reserve_fills(self):
        p = plan_params(risk="dynamique")
        s = plan.start_state(p)
        s["reserve"] = 1500                                                # more than a month, less than the target
        f = plan.allocate(p, s, 1, 100)
        self.assertAlmostEqual(f["reserve"], 70)
        self.assertAlmostEqual(f["long_term"], 30)
        f = plan.allocate(plan_params(risk="prudent"), s, 1, 100)
        self.assertEqual(f["long_term"], 0)

    def test_home_money_moves_out_of_equities_as_the_date_nears(self):
        p = plan_params(home_price=200000, home_year=2036)
        self.assertEqual(plan.home_equity_share(p, 1), 1.0)
        self.assertEqual(plan.home_equity_share(p, p["home"]["month"] - 12), 0.0)

    def test_simulation_is_reproducible_and_bands_are_ordered(self):
        p = plan_params()
        a, b = plan.monte_carlo(p, runs=40), plan.monte_carlo(p, runs=40)
        self.assertEqual(a, b)
        for y in a["band"]:
            self.assertLessEqual(y["p10"], y["p50"])
            self.assertLessEqual(y["p50"], y["p90"])
        self.assertEqual(len(a["band"]), 11)

    def test_more_savings_never_lowers_the_median_path(self):
        p = plan_params()
        low, high = plan.simulate(p), plan.simulate({**p, "cap_now": p["cap_now"] + 100})
        self.assertGreater(high["nw"][-1], low["nw"][-1])

    def test_a_job_raises_savings_from_its_start(self):
        p = plan_params(job_start="2027-06", job_net=2500, spend_after=1500)
        self.assertEqual(p["job_at"], 6)
        self.assertEqual(plan.capacity(p, 5), p["cap_now"] * (1.02) ** (4 / 12))
        self.assertAlmostEqual(plan.capacity(p, 6), 1000 * 1.02 ** (5 / 12))

    def test_profile_is_checked_and_saved(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(plan, "DATA_FILE", os.path.join(d, "avenir.json")):
            with self.assertRaises(ValueError):
                plan.save_profile({"profile": {"risk": "yolo"}})
            with self.assertRaises(ValueError):
                plan.save_profile({"profile": {"job_start": "juin"}})
            with self.assertRaises(ValueError):
                plan.save_profile({"profile": {"home_price": "nan"}})
            plan.save_profile({"profile": {"birth_year": "2003", "home_price": "250000", "home_year": "2032", "monthly": ""}})
            p = plan.read_profile()
            self.assertEqual((p["birth_year"], p["home_price"], p["monthly"], p["risk"]), (2003, 250000, None, "dynamique"))

    def test_plan_data_end_to_end(self):
        months = plan_months([1800, 900, 2100], [1100, 1300, 1000])
        piggies = {"goals": [{"name": "Japon", "kind": "piggy", "deadline": "2027-02-01", "status": "late", "target": 3000, "balance": 1000},
                             {"name": "Matelas", "kind": "piggy", "deadline": None, "status": "on_track", "target": 3000, "balance": 900}], "accounts": []}
        with tempfile.TemporaryDirectory() as d, mock.patch.object(plan, "DATA_FILE", os.path.join(d, "avenir.json")), \
             mock.patch.object(ttlcache, "cache", ttlcache.Cache(300)), \
             mock.patch.object(figures, "build", return_value={"months": months}), \
             mock.patch.object(goals, "goals_data", return_value=piggies), \
             mock.patch.object(invest, "pea_data", return_value={"contributions": {"2026-09": 10}, "positions": []}), \
             mock.patch.object(plan, "RUNS", 30):
            plan.save_profile({"profile": {"birth_year": 2003, "home_price": 200000, "home_year": 2033, "job_start": "2027-03", "job_net": 2200}})
            d = plan.plan_data(datetime.date(2026, 12, 3))
        self.assertEqual([s["key"] for s in d["steps"]], ["project", "reserve", "home", "fi"])
        self.assertEqual(d["steps"][0]["date"], "2027-02")
        self.assertGreater(d["split_now"]["projects"]["Japon"], 0)
        self.assertIsNotNone(d["split_after"])
        self.assertTrue(0 <= d["diagnosis"]["score"] <= 100)
        keys = [r["key"] for r in d["recommendations"]]
        self.assertIn("pea5", keys)
        self.assertIn("lj", keys)
        self.assertEqual(d["recommendations"][0]["level"], "now")
        self.assertEqual([t["key"] for t in d["stress"]], ["base", "crash", "late_job", "spend", "plus100"])
        json.dumps(d)  # the page and the assistant get it as JSON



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

    def test_refunds_come_off_spending_not_income(self):
        income = {"Salaire": 1300.0, "Voyages": 43.0, "Voiture": 150.0, "Remboursements": 35.0, firefly.UNCATEGORISED: 10.0}
        expenses = {"Voyages": 200.0, "Voiture": 100.0, "Courses": 80.0}
        inc, exp, refunds, other = figures.split_refunds(income, expenses)
        self.assertEqual(inc, {"Salaire": 1300.0, firefly.UNCATEGORISED: 10.0})
        self.assertEqual(exp, {"Voyages": 157.0, "Courses": 80.0}, "a category fully paid back disappears")
        self.assertEqual(refunds, {"Voyages": 43.0, "Voiture": 150.0, "Remboursements": 35.0})
        self.assertEqual(other, 85.0, "50 € more than the Voiture spending, plus the generic refunds")

    def test_month_figures_spent_is_net_of_every_refund(self):
        rows = {"expense/category": [{"name": "Voyages", "difference": "-200"}], "expense/no-category": [],
                "income/category": [{"name": "Salaire", "difference": "1000"}, {"name": "Voyages", "difference": "40"},
                                    {"name": "Remboursements", "difference": "25"}], "income/no-category": [],
                "income/total": [], "expense/total": []}
        nw = {"courant": 0, "epargne": 0, "investissements": 0, "dettes": 0, "total": 0, "accounts": []}
        with mock.patch.object(figures, "insight", lambda path, start, end, ids: rows[path]), \
             mock.patch.object(figures, "net_worth_at", lambda date: nw):
            m = figures.month_figures(2026, 11, ["1"], [])
        self.assertEqual((m["earned"], m["spent"], m["expenses"], m["refunds_other"]), (1000.0, 135.0, {"Voyages": 160.0}, 25.0))

    def test_expense_tree_takes_refunds_off_their_category(self):
        def tx(kind, amount, cat, src="1", dst="9"):
            return {"transaction_journal_id": amount, "date": "2026-11-05T00:00:00+01:00", "type": kind, "amount": str(amount),
                    "category_name": cat, "budget_name": "Loisirs" if kind == "withdrawal" else None, "source_id": src, "destination_id": dst}
        page = {"data": [{"id": "g", "attributes": {"transactions": [
            tx("withdrawal", 120, "Voyages"), tx("withdrawal", 30, "Sorties"), tx("deposit", 50, "Voyages", "8", "1"),
            tx("deposit", 30, "Sorties", "8", "1"), tx("deposit", 999, "Salaire", "8", "1"), tx("transfer", 70, None, "1", "2")]}}],
            "meta": {"pagination": {"total_pages": 1}}}
        with mock.patch.object(firefly, "api", lambda path, params=None: page), \
             mock.patch.object(firefly, "api_all", router({"/accounts": [account("1", "Compte", 0), account("2", "Livret A", 0)]})):
            self.assertEqual(figures.expense_tree("2026-11"), {"Loisirs": {"Voyages": 70.0}})

    def test_month_spending_says_what_was_given_back_per_budget(self):
        def tx(kind, amount, cat, src="1", dst="9"):
            return {"transaction_journal_id": amount, "date": "2026-11-05T00:00:00+01:00", "type": kind, "amount": str(amount),
                    "category_name": cat, "budget_name": "Loisirs" if kind == "withdrawal" else None, "source_id": src, "destination_id": dst}
        page = {"data": [{"id": "g", "attributes": {"transactions": [
            tx("withdrawal", 120, "Voyages"), tx("withdrawal", 30, "Sorties"), tx("deposit", 50, "Voyages", "8", "1"),
            tx("deposit", 30, "Sorties", "8", "1"), tx("deposit", 999, "Salaire", "8", "1"), tx("transfer", 70, None, "1", "2")]}}],
            "meta": {"pagination": {"total_pages": 1}}}
        with mock.patch.object(firefly, "api", lambda path, params=None: page), \
             mock.patch.object(firefly, "api_all", router({"/accounts": [account("1", "Compte", 0), account("2", "Livret A", 0)]})):
            self.assertEqual(figures.month_spending("2026-11")[1], {"Loisirs": 80.0})

    def test_build_gives_the_net_worth_before_the_first_month(self):
        totals = iter([100, 150, 175])  # end of the extra month, then of each shown month
        nw = lambda date: {"courant": 0, "epargne": 0, "investissements": 0, "dettes": 0, "total": next(totals), "accounts": []}
        with mock.patch.object(firefly, "api_all", lambda *a, **k: []), \
             mock.patch.object(figures, "net_worth_at", nw), \
             mock.patch.object(figures, "concurrent", types.SimpleNamespace(futures=types.SimpleNamespace(ThreadPoolExecutor=_SerialPool))):
            out = figures.build(2)
        self.assertEqual(out["start"]["total"], 100)
        self.assertEqual([m["change"] for m in out["months"]], [50, 25])

    def test_overbooked_lists_accounts_whose_piggy_banks_exceed_the_balance(self):
        piggy = lambda acc, amount, active=True: {"attributes": {"active": active, "accounts": [{"name": acc, "current_amount": str(amount)}]}}
        account = lambda name, balance: {"attributes": {"name": name, "current_balance": str(balance)}}
        data = {"/piggy-banks": [piggy("Livret A", 900), piggy("Livret A", 1481), piggy("Courant", 50), piggy("Livret A", 999, False)],
                "/accounts": [account("Livret A", 1621), account("Courant", 166), account("Autre", 5)]}
        with mock.patch.object(firefly, "api_all", lambda path, params=None: data[path]):
            self.assertEqual(goals.overbooked(), [{"account": "Livret A", "missing": 760.0}])
        with mock.patch.object(firefly, "api_all", lambda path, params=None: [] if path == "/piggy-banks" else 1 / 0):
            self.assertEqual(goals.overbooked(), [], "no piggy bank, no account call")

    def test_month_budgets_keeps_the_order_and_skips_inactive_ones(self):
        budgets = [{"id": str(i), "attributes": {"name": n, "active": n != "Ancien"}} for i, n in enumerate(["Vie", "Ancien", "Loisirs"])]
        def api(path, params=None):
            if path.endswith("/limits"):
                return {"data": [{"attributes": {"amount": "300"}}] if path == "/budgets/0/limits" else []}
            return {"data": {"attributes": {"spent": [{"sum": "-120.5"}]}}}
        with mock.patch.object(firefly, "api_all", router({"/budgets": budgets})), mock.patch.object(firefly, "api", api), \
             mock.patch.object(figures, "month_spending", lambda month: ({}, {"Loisirs": 20.5})):
            out = figures.month_budgets("2026-11")
        self.assertEqual(out, [{"name": "Vie", "limit": 300.0, "spent": 120.5, "refunded": 0, "default": None},
                               {"name": "Loisirs", "limit": None, "spent": 100.0, "refunded": 20.5, "default": None}])

    def test_bills_data(self):
        bills = [{"id": "3", "attributes": {"name": "Claude", "date": "2026-01-21T00:00:00+01:00", "active": True, "amount_min": "20", "amount_max": "25", "repeat_freq": "monthly",
                                 "pay_dates": ["2026-11-21T00:00:00+01:00", "2026-12-21T00:00:00+01:00", "2025-01-01T00:00:00+01:00"]}},
                 {"id": "4", "attributes": {"name": "Old", "date": "2026-01-01T00:00:00+01:00", "active": False, "amount_min": "1", "amount_max": "1", "repeat_freq": "monthly", "pay_dates": []}}]
        piggies = [{"attributes": {"name": "Voyage", "active": True, "current_amount": "10", "target_amount": "100", "target_date": "2027-01-31T00:00:00+01:00"}},
                   {"attributes": {"name": "Off", "active": False, "current_amount": "0", "target_amount": "1", "target_date": None}}]
        with fake_dt(), mock.patch.object(firefly, "api_all", router({"/bills": bills, "/piggy-banks": piggies})):
            got = figures.bills_data()
        self.assertEqual([b["name"] for b in got["bills"]], ["Claude"])
        self.assertEqual(got["bills"][0]["amount"], 22.5)
        self.assertEqual((got["bills"][0]["id"], got["bills"][0]["date"]), ("3", "2026-01-21"))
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
            return {"date": "2026-10-10T00:00:00+01:00", "type": "withdrawal", "source_id": src, "category_name": cat, "budget_name": budget, "amount": amount}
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
    def test_money_split_cuts_accounts_into_piggy_banks_and_free_money(self):
        acc = lambda name, bal, role="defaultAsset": {"attributes": {"name": name, "current_balance": str(bal), "account_role": role, "active": True}}
        piggy = lambda name, on, amount: {"attributes": {"name": name, "accounts": [{"name": on, "current_amount": str(amount)}]}}
        got = goals.money_split([acc("Courant", 100), acc("Livret A", 500, "savingAsset"), acc("Dette papa", -20), acc("Vide", 0)],
                                [piggy("Japon", "Livret A", 300), piggy("Urgence", "Livret A", 250)])
        self.assertEqual([(a["name"], a["free"]) for a in got], [("Livret A", -50.0), ("Courant", 100.0)])
        self.assertEqual([p["name"] for p in got[0]["piggies"]], ["Japon", "Urgence"])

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


class BankTests(unittest.TestCase):
    def test_only_errors_written_during_the_run_count(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(bank, "LOG_DIR", d):
            path = os.path.join(d, "a.log")
            with open(path, "w") as f:
                f.write("x production.ERROR: old\n")
            before = bank.mark()
            with open(path, "a") as f:
                f.write("x production.ERROR: Zero transactions\nx production.ERROR: {\"tag\":[\"This name is already in use.\"]}\nx production.INFO: ok\nx production.ERROR: cURL error 28: timed out\n")
            errors = bank.errors_since(before)
        self.assertEqual(len(errors), 1)
        self.assertIn("n'a pas répondu", bank.explain(errors))

    def test_a_second_request_waits(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(bank, "STATE_FILE", os.path.join(d, "bank.json")), \
             mock.patch.object(bank, "SECRET", "s"), mock.patch.object(bank, "LOG_DIR", d):
            bank.write_state({"ok": True, "ended": time.time()})
            with self.assertRaisesRegex(ValueError, "réessaie dans"):
                bank.start()
        with mock.patch.object(bank, "SECRET", ""), self.assertRaisesRegex(ValueError, "configurée"):
            bank.start()


class TripTests(unittest.TestCase):
    CFG = {"name": "Japon", "start": datetime.date(2027, 1, 29), "end": datetime.date(2027, 2, 19), "budget": 2200.0, "tag": "japon", "piggy": "", "envelopes": []}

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

    def test_envelopes_sort_expenses_by_tag_then_category(self):
        cfg = {**self.CFG, "envelopes": [{"name": "Hôtels", "budget": 800.0, "tags": ["h"], "categories": []},
                                         {"name": "Repas", "budget": 500.0, "tags": [], "categories": ["Resto"]}]}
        hotel = {**self.row(1, "2026-12-01", 300), "tags": ["japon", "h"]}
        meal = self.row(2, "2027-02-01", 40, category="Resto")
        odd = self.row(3, "2027-02-02", 25, category="Cadeau")
        data = trip.figures(cfg, trip.count_rows(cfg, [meal, odd], [hotel]), datetime.date(2027, 2, 3))
        by = {e["name"]: e for e in data["envelopes"]}
        self.assertEqual((by["Hôtels"]["spent"], by["Hôtels"]["left"]), (300.0, 500.0))
        self.assertEqual((by["Repas"]["spent"], by[trip.UNSORTED]["spent"]), (40.0, 25.0))
        self.assertEqual(by["Repas"]["per_day"], round(500 / 22, 2))
        self.assertEqual(data["unplanned"], 900.0)

    def test_envelopes_split_bookings_and_project_during_the_trip(self):
        cfg = {**self.CFG, "envelopes": [{"name": "Repas", "budget": 220.0, "tags": ["r"], "categories": ["Resto"]}]}
        dinner = {**self.row(1, "2026-12-01", 40, category="Resto"), "tags": ["japon"]}
        meals = [self.row(2, "2027-01-30", 50, category="Resto"), self.row(3, "2027-01-31", 50, category="Resto")]
        data = trip.figures(cfg, trip.count_rows(cfg, meals, [dinner]), datetime.date(2027, 1, 31))
        e = data["envelopes"][0]
        self.assertEqual((e["booked"], e["onsite"], e["per_day"]), (40.0, 100.0, round(180 / 22, 2)))
        self.assertEqual(e["projected"], round(40 + 100 / 3 * 22, 2))
        self.assertEqual([s["projected"] for s in data["series"][:4]], [None, None, 100.0, round(100 + 100 / 3, 2)])
        self.assertEqual(trip.figures(cfg, [], datetime.date(2027, 1, 1))["envelopes"][0].get("projected"), None)

    def test_funding_counts_what_is_already_paid(self):
        # 800 of flights paid from the current account, 600 in the piggy bank: 800 left to find, not 1600
        out = {"budget": 2200.0, "spent": 800.0}
        piggy = {"name": "p", "saved": 600.0, "target": 2200.0}
        f = trip.funding(out, piggy, self.CFG, datetime.date(2026, 11, 22))
        self.assertEqual((f["to_pay"], f["missing"], f["months"], f["per_month"]), (1400.0, 800.0, 2, 400.0))
        self.assertEqual(trip.funding(out, {**piggy, "saved": 1500.0}, self.CFG, datetime.date(2026, 11, 22))["per_month"], None)
        self.assertIsNone(trip.funding(out, piggy, self.CFG, datetime.date(2027, 2, 1))["per_month"], "not once the trip has started")
        self.assertIsNone(trip.funding(out, None, self.CFG, datetime.date(2026, 11, 22))["missing"], "no piggy bank, nothing to compare")

    def test_with_envelopes_the_daily_allowance_leaves_bookings_out(self):
        cfg = {**self.CFG, "budget": 2000.0, "envelopes": [
            {"name": "Vols", "budget": 800.0, "tags": ["v"], "categories": []},
            {"name": "Hôtels", "budget": 500.0, "tags": ["h"], "categories": []},
            {"name": "Repas", "budget": 440.0, "tags": [], "categories": ["Resto"]}]}   # 260 in no envelope
        flight = {**self.row(1, "2026-12-01", 750), "tags": ["v"]}
        hotel_on_site = {**self.row(2, "2027-01-29", 120), "tags": ["h"]}
        meal = self.row(3, "2027-01-29", 30, category="Resto")
        before = trip.figures(cfg, trip.count_rows(cfg, [], [flight]), datetime.date(2027, 1, 1))
        self.assertEqual(before["to_book"], 500.0, "the hotels not yet paid; the flights are paid, their 50 € of margin are not expected")
        self.assertEqual(before["still"], 500.0 + 440 + 260)
        self.assertEqual(before["daily_pool"], 700.0)                                  # meals 440 + 260 in no envelope
        self.assertEqual(before["daily_budget"], round(700 / 22, 2))
        by = {e["name"]: e for e in before["envelopes"]}
        self.assertEqual((by["Vols"]["kind"], by["Repas"]["kind"]), ("booking", "onsite"))
        self.assertNotIn("per_day", by["Vols"], "a flight has no daily share")
        during = trip.figures(cfg, trip.count_rows(cfg, [hotel_on_site, meal], [flight, hotel_on_site]), datetime.date(2027, 1, 29))
        self.assertEqual((during["daily_spent"], during["today_spent"]), (30.0, 30.0), "the hotel paid on the spot is not daily spending")
        self.assertEqual(during["to_book"], 380.0)
        self.assertEqual(during["projected"], round(900 + 30 * 21 + 380, 2))
        self.assertEqual(during["series"][0]["day"], 30.0)

    LODGE = {**CFG, "budget": 2000.0, "envelopes": [
        {"name": "Vols", "budget": 800.0, "tags": ["v"], "categories": []},
        {"name": "Hébergement", "budget": 600.0, "tags": ["h"], "categories": []},
        {"name": "Repas", "budget": 600.0, "tags": [], "categories": ["Resto"]}]}

    def stay(self, id, place, checkin, checkout, price, payments=()):
        return {"id": id, "place": place, "checkin": checkin, "checkout": checkout, "price": price, "on_site": False, "payments": list(payments)}

    def test_stays_count_nights_paid_gaps_and_doubles(self):
        hotel = {**self.row(10, "2026-12-01", 250), "tags": ["h"]}
        deposit = {**self.row(11, "2026-12-02", 50), "tags": ["h"]}
        rows = trip.count_rows(self.LODGE, [], [hotel, deposit])
        plan = {"stays": [self.stay("a", "Tokyo", "2027-01-29", "2027-02-03", 250, [10]),        # 5 nights, paid
                          self.stay("b", "Kyoto", "2027-02-02", "2027-02-06", 300, [11])],       # 4 nights, 50 paid, overlaps one night
                "open": []}
        view = trip.figures(self.LODGE, rows, datetime.date(2027, 1, 1), plan)["lodging"]
        self.assertEqual((view["total"], view["covered"], view["paid"]), (21, 8, 5))
        self.assertEqual(view["doubles"], ["2027-02-02"])
        self.assertEqual(view["gaps"], [["2027-02-06", "2027-02-18"]])
        by = {s["id"]: s for s in view["stays"]}
        self.assertEqual((by["a"]["status"], by["a"]["nights"], by["a"]["per_night"]), ("paid", 5, 50.0))
        self.assertEqual((by["b"]["status"], by["b"]["paid"], by["b"]["due"]), ("partial", 50.0, 250.0))
        self.assertEqual(view["envelope"], "Hébergement")

    def test_settled_bookings_and_stays_make_the_forecast(self):
        flight = {**self.row(1, "2026-12-01", 750), "tags": ["v"]}
        hotel = {**self.row(10, "2026-12-01", 250), "tags": ["h"]}
        rows = trip.count_rows(self.LODGE, [], [flight, hotel])
        no_stays = trip.figures(self.LODGE, [dict(r) for r in rows], datetime.date(2027, 1, 1))
        self.assertEqual(no_stays["still"], 0 + (600 - 250) + 600, "flights settled, hotels still up to their budget")
        plan = {"stays": [self.stay("a", "Tokyo", "2027-01-29", "2027-02-03", 250, [10]),
                          self.stay("b", "Kyoto", "2027-02-03", "2027-02-19", 400)], "open": []}  # every night covered
        full = trip.figures(self.LODGE, [dict(r) for r in rows], datetime.date(2027, 1, 1), plan)
        self.assertEqual(full["still"], 400 + 600, "the unpaid stay, not the rest of the hotel budget")
        self.assertEqual(full["forecast"], 1000 + 1000)
        by = {e["name"]: e for e in full["envelopes"]}
        self.assertEqual((by["Vols"]["state"], by["Hébergement"]["state"], by["Hébergement"]["expected"]), ("settled", "stays", 400.0))
        kept_open = trip.figures(self.LODGE, [dict(r) for r in rows], datetime.date(2027, 1, 1), {**plan, "open": ["Vols"]})
        self.assertEqual(kept_open["still"], 50 + 400 + 600, "an open envelope still expects the rest of its budget")
        self.assertEqual({r["id"]: r["stay"] for r in full["rows"]}, {1: None, 10: "Tokyo"})

    def test_funding_uses_what_is_still_expected(self):
        f = trip.funding({"budget": 3000.0, "spent": 840.0, "still": 2100.0}, {"name": "p", "saved": 1481.0, "target": 3000.0},
                         {**self.CFG, "start": datetime.date(2027, 1, 29)}, datetime.date(2026, 11, 26))
        self.assertEqual((f["to_pay"], f["missing"], f["per_month"]), (2100.0, 619.0, 309.5))

    def test_saving_stays_validates_and_writes_the_plan(self):
        flight = {**self.row(1, "2026-12-01", 750), "tags": ["v"]}
        hotel = {**self.row(10, "2026-12-01", 250), "tags": ["h"]}
        with tempfile.TemporaryDirectory() as d, \
             mock.patch.object(trip, "DATA_FILE", os.path.join(d, "sub", "voyage.json")), \
             mock.patch.object(trip, "TRIP_FILE", os.path.join(d, "none.json")), \
             mock.patch.object(trip, "read_trip", lambda: self.LODGE), \
             mock.patch.object(trip, "trip_rows", lambda cfg: trip.count_rows(cfg, [], [flight, hotel])):
            sid = trip.save_stay({"place": " Tokyo ", "checkin": "2027-01-29", "checkout": "2027-02-03", "price": "250,00", "payments": [10]})["id"]
            plan = trip.read_plan(self.LODGE)
            self.assertEqual([(s["place"], s["price"], s["payments"]) for s in plan["stays"]], [("Tokyo", 250.0, [10])])
            for bad, why in [({"checkin": "2027-02-03", "checkout": "2027-02-01"}, "après l'arrivée"), ({"price": "abc"}, "Prix"),
                             ({"place": ""}, "lieu"), ({"payments": [99]}, "ne fait pas partie"), ({"checkin": "2026-01-01"}, "en dehors"),
                             ({"price": "NaN"}, "Prix")]:
                with self.assertRaisesRegex(ValueError, why):
                    trip.save_stay({"place": "Kyoto", "checkin": "2027-02-03", "checkout": "2027-02-06", "price": 100, **bad})
            with self.assertRaisesRegex(ValueError, "déjà lié"):
                trip.save_stay({"place": "Kyoto", "checkin": "2027-02-03", "checkout": "2027-02-06", "price": 100, "payments": [10]})
            trip.save_stay({"id": sid, "place": "Tokyo", "checkin": "2027-01-29", "checkout": "2027-02-04", "price": 300, "payments": [10]})
            self.assertEqual([s["checkout"] for s in trip.read_plan(self.LODGE)["stays"]], ["2027-02-04"], "same id: replaced, not added")
            trip.set_envelope({"name": "Vols", "open": True}); self.assertEqual(trip.read_plan(self.LODGE)["open"], ["Vols"])
            trip.set_envelope({"name": "Vols", "open": False}); self.assertEqual(trip.read_plan(self.LODGE)["open"], [])
            with self.assertRaises(ValueError):
                trip.set_envelope({"name": "Inconnue"})
            trip.delete_stay({"id": sid}); self.assertEqual(trip.read_plan(self.LODGE)["stays"], [])
            with self.assertRaises(ValueError):
                trip.delete_stay({"id": sid})
            # a broken file reads as an empty plan
            with open(trip.DATA_FILE, "w") as f:
                f.write("{broken")
            self.assertEqual(trip.read_plan(self.LODGE)["stays"], [])

    def test_money_room_serves_earlier_trips_first_and_keeps_the_reserve(self):
        base = dict(liquid=5000, reserve=3000, reserved=200, saved=800, spent=1000, coming=600, months=2)
        r = trip.money_room(committed=0, **base)
        self.assertEqual((r["free"], r["easy"], r["most"]), (1000.0, 2400.0, 3400.0))
        r = trip.money_room(committed=900, **base)  # 600 out of the coming savings, 300 out of the free ones
        self.assertEqual((r["free"], r["easy"], r["most"]), (700.0, 1800.0, 2500.0))
        self.assertEqual(trip.money_room(committed=0, **{**base, "liquid": 1000})["free"], 0.0, "never below zero")

    def test_programme_items_are_added_changed_and_removed(self):
        with tempfile.TemporaryDirectory() as d:
            a, b, c = self.trip_files(d, self.SEED)
            with a, b, c:
                first = trip.save_item({"date": "2027-02-01", "title": " Fushimi  Inari ", "price": "12,50"})["item"]
                trip.save_item({"id": first, "date": "2027-02-02", "title": "Inari"})
                trip.set_envelope({"name": "Vols", "open": True})
                self.assertEqual([(i["title"], i["date"], i["price"]) for i in trip.read_plan(trip.read_trip())["program"]],
                                 [("Inari", "2027-02-02", 0.0)], "kept by the other writes")
                for bad, why in [({"date": "2027-03-01", "title": "x"}, "dehors"), ({"date": "2027-02-01", "title": ""}, "intitulé"),
                                 ({"id": "nope", "date": "2027-02-01", "title": "x"}, "introuvable")]:
                    with self.assertRaisesRegex(ValueError, why):
                        trip.save_item(bad)
                trip.delete_item({"id": first})
                self.assertEqual(trip.read_plan(trip.read_trip())["program"], [])

    def test_a_past_trip_needs_no_budget_and_takes_a_payment_made_before(self):
        past = {"name": "Vosges", "start": "2020-05-01", "end": "2020-05-03"}
        self.assertEqual(trip.clean_trip(past)["budget"], 0)
        with self.assertRaisesRegex(ValueError, "Budget"):
            trip.clean_trip({**past, "start": "2999-05-01", "end": "2999-05-03"})
        write = mock.Mock()
        found = {"data": {"attributes": {"transactions": [{"transaction_journal_id": "5", "type": "withdrawal", "tags": ["x"]}]}}}
        with tempfile.TemporaryDirectory() as d, mock.patch.object(firefly, "api_write", write), \
             mock.patch.object(firefly, "api", lambda path, params=None: found):
            a, b, c = self.trip_files(d, {**past, "tag": "vosges"})
            with a, b, c:
                trip.attach({"id": 5, "group": "4"})
                self.assertEqual(write.call_args[0][2]["transactions"][0]["tags"], ["x", "vosges"])
                with self.assertRaisesRegex(ValueError, "introuvable"):
                    trip.attach({"id": 9, "group": "4"})

    def trip_files(self, d, seed=None, plan=None):
        """The trip's files in `d`: the read-only seed, an older plan file, and where the page writes."""
        for name, content in (("seed.json", seed), ("plan.json", plan)):
            if content is not None:
                with open(os.path.join(d, name), "w") as f:
                    json.dump(content, f)
        return (mock.patch.object(trip, "TRIP_FILE", os.path.join(d, "seed.json")),
                mock.patch.object(trip, "PLAN_FILE", os.path.join(d, "plan.json")),
                mock.patch.object(trip, "DATA_FILE", os.path.join(d, "data", "voyage.json")))

    SEED = {"name": "Japon", "start": "2027-01-29", "end": "2027-02-19", "budget": 3000, "tag": "japon",
            "enveloppes": [{"name": "Vols", "budget": 900, "tags": ["japon-vol"]},
                           {"name": "Hébergement", "budget": 750, "tags": ["japon-hotel"]},
                           {"name": "Repas", "budget": 600, "categories": ["Resto", "Courses"]}]}

    def test_the_seed_and_an_older_plan_are_read_until_the_page_saves(self):
        old = {"trip": "Japon|2027-01-29", "stays": [self.stay("a", "Tokyo", "2027-01-29", "2027-02-03", 250)], "open": ["Vols"]}
        with tempfile.TemporaryDirectory() as d:
            a, b, c = self.trip_files(d, self.SEED, old)
            with a, b, c:
                cfg = trip.read_trip()
                self.assertEqual([e["name"] for e in cfg["envelopes"]], ["Vols", "Hébergement", "Repas"])
                plan = trip.read_plan(cfg)
                self.assertEqual(([s["place"] for s in plan["stays"]], plan["open"]), (["Tokyo"], ["Vols"]))
                trip.set_envelope({"name": "Vols", "open": False})
                self.assertTrue(os.path.exists(trip.DATA_FILE))
                os.remove(os.path.join(d, "seed.json"))  # from now on the page's own file is the trip
                self.assertEqual(trip.read_trip()["budget"], 3000.0)
                self.assertEqual([s["place"] for s in trip.read_plan(cfg)["stays"]], ["Tokyo"])

    def test_save_trip_creates_edits_and_renames_the_tag(self):
        write = mock.Mock()
        tags = [{"id": "7", "attributes": {"tag": "japon"}}]
        with tempfile.TemporaryDirectory() as d, mock.patch.object(firefly, "api_write", write), \
             mock.patch.object(firefly, "api_all", router({"/tags": tags, "/piggy-banks": [{"attributes": {"name": "Projet japon"}}]})):
            a, b, c = self.trip_files(d)
            with a, b, c:
                self.assertIsNone(trip.read_trip())
                with self.assertRaisesRegex(ValueError, "après le départ"):
                    trip.save_trip({"name": "Japon", "start": "2027-02-19", "end": "2027-01-29", "budget": 3000})
                with self.assertRaisesRegex(ValueError, "Budget"):
                    trip.save_trip({"name": "Japon", "start": "2027-01-29", "end": "2027-02-19", "budget": "beaucoup"})
                with self.assertRaisesRegex(ValueError, "tirelire"):
                    trip.save_trip({"name": "Japon", "start": "2027-01-29", "end": "2027-02-19", "budget": 3000, "piggy": "Inconnue"})
                self.assertEqual(trip.save_trip({"name": "Été à Séoul", "start": "2027-01-29", "end": "2027-02-19", "budget": "3 000,50"})["tag"], "ete-a-seoul")
                write.assert_not_called()
                trip.save_envelope({"name": "Vols", "budget": 900, "tags": "japon-vol"})
                sid = trip.save_stay({"place": "Tokyo", "checkin": "2027-01-29", "checkout": "2027-02-01", "price": 100})["id"]
                trip.save_trip({"name": "Japon", "start": "2027-01-30", "end": "2027-02-19", "budget": 3200, "tag": "japon", "piggy": "Projet japon"})
                cfg = trip.read_trip()
                self.assertEqual((cfg["name"], cfg["budget"], cfg["tag"], cfg["piggy"], [e["name"] for e in cfg["envelopes"]]),
                                 ("Japon", 3200.0, "japon", "Projet japon", ["Vols"]), "envelopes kept")
                self.assertEqual([s["id"] for s in trip.read_plan(cfg)["stays"]], [sid], "a stay is kept when the dates move")
                write.assert_not_called()  # ete-a-seoul was never used in Firefly III: nothing to rename
                trip.save_trip({"name": "Japon", "start": "2027-01-30", "end": "2027-02-19", "budget": 3200, "tag": "tokyo", "piggy": "Projet japon"})
                write.assert_called_once_with("PUT", "/tags/7", {"tag": "tokyo"})
                iceland = {"name": "Islande", "start": "2027-07-01", "end": "2027-07-10", "budget": 2000, "reset": True}
                for bad, why in [({"start": "2027-02-10"}, "chevauchent"), ({"tag": "tokyo"}, "sert déjà"), ({"piggy": "Projet japon"}, "tirelire")]:
                    with self.assertRaisesRegex(ValueError, why):
                        trip.save_trip({**iceland, "end": "2027-07-10", **bad})
                new = trip.save_trip(iceland)["id"]
                self.assertEqual([x["name"] for x in trip.load_all()], ["Japon", "Islande"], "the first trip stays")
                self.assertEqual(trip.read_trip()["name"], "Japon", "the next to leave is the default")
                token = trip.SELECTED.set(new)
                try:
                    self.assertEqual((trip.read_trip()["name"], trip.read_plan(trip.read_trip())["stays"]), ("Islande", []))
                    self.assertEqual(trip.read_trip()["envelopes"], [], "another trip's envelopes and tags are not copied")
                finally:
                    trip.SELECTED.reset(token)
                trip.run("save_envelope", {"trip": new, "name": "Voiture", "budget": 400, "tags": "islande-voiture"})
                self.assertEqual([e["name"] for e in trip.read_trip()["envelopes"]], ["Vols"], "written on the named trip only")
                with self.assertRaisesRegex(ValueError, "introuvable"):
                    trip.run("delete_trip", {"trip": "nope"})
                trip.run("delete_trip", {"trip": new})
                self.assertEqual([x["name"] for x in trip.load_all()], ["Japon"])
                trip.delete_trip({}); self.assertIsNone(trip.read_trip())

    def test_envelopes_are_added_renamed_moved_and_deleted(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(transactions, "taxonomy", lambda: {"categories": ["Resto", "Courses"]}), \
             mock.patch.object(firefly, "api_all", router({"/tags": []})):
            a, b, c = self.trip_files(d, self.SEED)
            with a, b, c:
                trip.set_envelope({"name": "Vols", "open": True})
                trip.save_envelope({"original": "Vols", "name": "Avion", "budget": "950", "tags": ["japon-vol"]})
                cfg = trip.read_trip()
                self.assertEqual((cfg["envelopes"][0]["name"], cfg["envelopes"][0]["budget"]), ("Avion", 950.0))
                self.assertEqual(trip.read_plan(cfg)["open"], ["Avion"], "an open envelope stays open when renamed")
                self.assertEqual(trip.save_envelope({"name": "Activités", "budget": 300}), {"name": "Activités"})
                self.assertEqual(trip.read_trip()["envelopes"][-1]["tags"], ["japon-activites"], "an envelope with no rule gets a tag")
                self.assertEqual(trip.envelope_kind(trip.read_trip()["envelopes"][-1]), "booking", "tags only: a booking, unless told")
                trip.save_envelope({"original": "Activités", "name": "Activités", "budget": 300, "tags": ["japon-activites"], "kind": "onsite"})
                self.assertEqual(trip.envelope_kind(trip.read_trip()["envelopes"][-1]), "onsite")
                for bad, why in [({"name": "avion"}, "déjà"), ({"name": ""}, "nom"), ({"name": "X", "budget": -1}, "Budget"),
                                 ({"name": "X", "categories": ["Inconnue"]}, "Catégorie inconnue"), ({"name": "Non classé"}, "nom"),
                                 ({"original": "Nope", "name": "X"}, "introuvable"), ({"name": "X", "tags": ['a"b']}, "guillemet")]:
                    with self.assertRaisesRegex(ValueError, why):
                        trip.save_envelope({"budget": 10, **bad})
                trip.save_envelope({"original": "Repas", "name": "Repas", "budget": 600, "categories": ["Resto"], "nights": True})
                trip.save_envelope({"original": "Hébergement", "name": "Hébergement", "budget": 750, "tags": ["japon-hotel"], "nights": True})
                self.assertEqual([e["name"] for e in trip.read_trip()["envelopes"] if e["nights"]], ["Hébergement"], "one envelope holds the nights")
                trip.move_envelope({"name": "Activités", "step": -1})
                trip.move_envelope({"name": "Avion", "step": -1})  # already first: nothing moves
                self.assertEqual([e["name"] for e in trip.read_trip()["envelopes"]], ["Avion", "Hébergement", "Activités", "Repas"])
                trip.delete_envelope({"name": "Avion"})
                self.assertEqual(trip.read_plan(trip.read_trip())["open"], [])
                with self.assertRaises(ValueError):
                    trip.delete_envelope({"name": "Avion"})

    def test_expenses_are_moved_left_out_and_added(self):
        cfg = trip.clean_trip(self.SEED)
        meal = {**self.row(5, "2027-02-01", 30, category="Resto"), "tags": ["japon", "japon-vol"], "group": "50"}
        shop = {**self.row(6, "2027-02-02", 20, category="Shopping"), "tags": [], "group": "60"}
        write = mock.Mock()
        with tempfile.TemporaryDirectory() as d, mock.patch.object(firefly, "api_write", write), \
             mock.patch.object(trip, "trip_rows", lambda cfg: trip.count_rows(cfg, [meal, shop], [meal])):
            a, b, c = self.trip_files(d, self.SEED)
            with a, b, c:
                trip.assign({"id": 5, "envelope": "Hébergement"})
                write.assert_called_with("PUT", "/transactions/50", {"apply_rules": False, "fire_webhooks": False,
                                         "transactions": [{"transaction_journal_id": "5", "tags": ["japon", "japon-hotel"]}]})
                trip.assign({"id": 6, "envelope": "Repas"})
                self.assertEqual(write.call_args[0][2]["transactions"], [{"transaction_journal_id": "6", "tags": ["japon"], "category_name": "Resto"}])
                with self.assertRaisesRegex(ValueError, "ne fait pas partie"):
                    trip.assign({"id": 99, "envelope": "Repas"})
                trip.exclude({"id": 6})
                plan = trip.read_plan(cfg)
                self.assertEqual(plan["excluded"], [6])
                out = trip.figures(cfg, trip.count_rows(cfg, [meal, shop], [meal]), datetime.date(2027, 2, 3), plan)
                self.assertEqual(([r["id"] for r in out["rows"]], [r["id"] for r in out["excluded"]], out["spent"]), ([5], [6], 30.0))
                trip.exclude({"id": 6, "excluded": False}); self.assertEqual(trip.read_plan(cfg)["excluded"], [])
                with mock.patch.object(transactions, "create_transaction") as create:
                    trip.add_expense({"amount": "12", "description": "Ramen", "date": "2026-11-20", "account": "Courant", "envelope": "Repas"})
                    create.assert_called_once()
                    self.assertEqual((create.call_args[0][0]["category"], create.call_args[1]["tags"]), ("Resto", ["japon"]))
                    trip.add_expense({"amount": "80", "description": "Ryokan", "date": "2026-11-20", "account": "Courant", "envelope": "Hébergement"})
                    self.assertEqual(create.call_args[1]["tags"], ["japon", "japon-hotel"])

    def test_create_transaction_sends_the_tags(self):
        write = mock.Mock()
        with mock.patch.object(transactions, "taxonomy", lambda: {"categories": [], "budgets": [], "accounts": ["Courant"]}), \
             mock.patch.object(firefly, "api_write", write):
            transactions.create_transaction({"kind": "expense", "amount": "12", "description": "Ramen", "date": "2026-11-20", "account": "Courant"}, tags=["japon"])
        self.assertEqual(write.call_args[0][2]["transactions"][0]["tags"], ["japon"])

    def test_read_trip_validates_the_file(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "voyage.json")
            with mock.patch.object(trip, "TRIP_FILE", path), mock.patch.object(trip, "DATA_FILE", os.path.join(d, "data.json")), \
                 mock.patch.object(trip, "PLAN_FILE", os.path.join(d, "plan.json")):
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

    def test_page_has_a_csp_that_allows_its_one_inline_script_by_hash(self):
        r, body = self.request("GET", "/")
        csp = r.getheader("Content-Security-Policy")
        self.assertIn("script-src 'self' 'sha256-", csp)
        inline = re.search(rb"<script>(.*?)</script>", body, re.S).group(1)
        digest = base64.b64encode(hashlib.sha256(inline).digest()).decode()
        self.assertIn(f"'sha256-{digest}'", csp)
        self.assertIsNone(self.request("GET", "/healthz")[0].getheader("Content-Security-Policy"))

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

    def test_index_points_at_the_hashed_bundle_when_there_is_one(self):
        files = {"/a/app.abc.js": ("dist/app.js", "application/javascript"), "/a/app.abc.css": ("dist/app.css", "text/css"),
                 "/a/chart.abc.js": ("static/chart.umd.js", "application/javascript")}
        with mock.patch.object(app, "_bundle", files):
            html = app.index_html().decode()
        self.assertIn('src="/a/app.abc.js"', html); self.assertIn('href="/a/app.abc.css"', html)
        self.assertIn('defer src="/a/chart.abc.js"', html); self.assertNotIn("/js/main.js", html)
        with mock.patch.object(app, "_bundle", {}):
            self.assertIn("/js/main.js", app.index_html().decode())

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

    def test_bad_parameters_are_a_400_with_a_message(self):
        for path in ("/api/flow?month=zz", "/api/transactions?month=", "/api/budgets?month=2026-13", "/api/bilan?month=../x",
                     "/api/data?months=abc", "/api/transactions?start=2026-01-01&end=nope",
                     "/api/transactions?start=2026-02-01&end=2026-01-01", "/api/transactions?start=2020-01-01&end=2026-01-01",
                     "/api/history?symbol=CW8.PA&span=10y"):
            r, body = self.request("GET", path)
            self.assertEqual(r.status, 400, path); self.assertTrue(json.loads(body)["error"], path)

    def test_a_good_range_reaches_the_data_layer(self):
        with mock.patch.object(transactions, "range_transactions", mock.Mock(return_value=[])) as rng:
            self.assertEqual(self.request("GET", "/api/transactions?start=2026-01-01&end=2026-03-31")[0].status, 200)
        rng.assert_called_once_with("2026-01-01", "2026-03-31")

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
        self.assertEqual(self.post(b"[1, 2]")[0].status, 400, "a body that is not an object")
        with mock.patch.object(goals, "move_piggy") as move:
            for constant in (b"NaN", b"Infinity", b"-Infinity"):
                r, body = self.post(b'{"action": "move", "name": "A", "amount": ' + constant + b'}')
                self.assertEqual(r.status, 400, constant)
            move.assert_not_called()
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

    def test_trip_writes_drop_the_trip_cache(self):
        with mock.patch.object(trip, "trip_data", mock.Mock(side_effect=lambda: {"n": time.time()})) as data, \
             mock.patch.object(trip, "save_stay", mock.Mock(return_value={"id": "x"})) as save:
            self.request("GET", "/api/trip"); self.request("GET", "/api/trip"); self.assertEqual(data.call_count, 1)
            r, body = self.post({"action": "save_stay", "place": "Tokyo"}, path="/api/trip")
            self.assertEqual((r.status, json.loads(body)), (200, {"id": "x"})); save.assert_called_once()
            self.request("GET", "/api/trip"); self.assertEqual(data.call_count, 2)
        self.assertEqual(self.post({"action": "drop"}, path="/api/trip")[0].status, 400)

    def test_post_unexpected_error_is_a_500(self):
        with mock.patch.object(goals, "delete_piggy", mock.Mock(side_effect=RuntimeError("boom"))), mock.patch("builtins.print"):
            r, body = self.post({"action": "delete"})
        self.assertEqual(r.status, 500); self.assertNotIn(b"boom", body)



class SummaryTests(unittest.TestCase):
    """The text to paste into an AI (summary.py)."""

    def test_bank_labels_are_only_given_when_asked_for(self):
        self.assertNotIn("operations", summary.DEFAULT)
        fakes = {k: (lambda today, k=k: [f"contenu {k}"]) for k in summary.BUILDERS}
        with mock.patch.dict(summary.BUILDERS, fakes):
            text = summary.build(summary.DEFAULT)["text"]
            self.assertIn("contenu comptes", text)
            self.assertNotIn("contenu operations", text)
            self.assertNotIn("contenu flux", summary.build(["comptes", "inconnu"])["text"])

    def test_a_part_that_fails_does_not_lose_the_others(self):
        def broken(today):
            raise ValueError("Firefly III ne répond pas")
        fakes = {"comptes": broken, "flux": lambda today: ["les flux"]}
        with mock.patch.dict(summary.BUILDERS, fakes), contextlib.redirect_stdout(io.StringIO()):
            text = summary.build(["comptes", "flux"])["text"]
        self.assertIn("Indisponible", text)
        self.assertIn("les flux", text)

    def test_operations_are_signed_and_a_pipe_cannot_break_the_table(self):
        rows = [{"date": "2026-11-02", "description": "CAFE | GARE", "category": None, "amount": 3.5, "type": "withdrawal"},
                {"date": "2026-11-01", "description": "Salaire", "category": "Salaire", "amount": 1200.0, "type": "deposit"}]
        ttlcache.cache.expire_all()
        with mock.patch.object(ttlcache, "cached", lambda key, make: rows):
            lines = summary.operations_part(TODAY)
        self.assertIn("| 2026-11-02 | CAFE / GARE |  | -3,50 € |", lines)
        self.assertIn("| 2026-11-01 | Salaire | Salaire | 1 200 € |", lines)


class ManageTests(unittest.TestCase):
    """Transactions edited in full, budgets and their limits, bills (manage.py)."""

    def setUp(self):
        self.writes = []
        patch = mock.patch.object(firefly, "api_write", lambda method, path, body=None: self.writes.append((method, path, body)) or {"data": {"id": "9"}})
        patch.start()
        self.addCleanup(patch.stop)
        tax = mock.patch.object(transactions, "taxonomy", lambda: {"categories": ["Courses", "Sorties"], "budgets": ["Vie"], "accounts": []})
        tax.start()
        self.addCleanup(tax.stop)

    def journal(self, splits=1, category="Courses", kind="withdrawal"):
        rows = [{"transaction_journal_id": str(40 + i), "category_name": category, "type": kind} for i in range(splits)]
        return lambda path, params=None: {"data": {"id": "7", "attributes": {"transactions": rows}}}

    def test_update_sends_only_the_fields_given_and_checks_them(self):
        with fake_dt(), mock.patch.object(firefly, "api", self.journal()):
            manage.update_transaction({"id": 40, "description": "  Pain   frais ", "amount": "12,5", "date": "2026-11-20", "category": "Sorties", "budget": ""})
            change = self.writes[-1][2]["transactions"][0]
            self.assertEqual(self.writes[-1][:2], ("PUT", "/transactions/7"))
            self.assertEqual(change, {"transaction_journal_id": "40", "description": "Pain frais", "amount": "12.50",
                                      "date": "2026-11-20", "category_name": "Sorties", "budget_name": ""})
            for bad, message in [({"amount": "-3"}, "Montant"), ({"date": "2030-01-01"}, "futur"), ({"category": "Nope"}, "Catégorie"),
                                 ({"description": " "}, "libellé"), ({}, "Rien")]:
                with self.assertRaisesRegex(ValueError, message):
                    manage.update_transaction({"id": 40, **bad})
        with mock.patch.object(firefly, "api", self.journal(category="Valorisation")), self.assertRaisesRegex(ValueError, "valorisations"):
            manage.update_transaction({"id": 40, "notes": "x"})
        with mock.patch.object(firefly, "api", self.journal(kind="deposit")):
            manage.update_transaction({"id": 40, "budget": "Vie", "notes": "salaire"})
        self.assertNotIn("budget_name", self.writes[-1][2]["transactions"][0])  # income has no budget

    def test_delete_removes_the_group_or_only_its_split(self):
        with mock.patch.object(firefly, "api", self.journal()):
            manage.delete_transaction({"id": 40})
        with mock.patch.object(firefly, "api", self.journal(splits=2)):
            manage.delete_transaction({"id": 41})
        self.assertEqual([w[:2] for w in self.writes], [("DELETE", "/transactions/7"), ("DELETE", "/transaction-journals/41")])

    def test_budget_create_rename_and_limits(self):
        budgets = [{"id": "1", "attributes": {"name": "Vie"}}, {"id": "2", "attributes": {"name": "Loisirs"}}]
        limits = {"/budgets/1/limits": [{"id": "11"}]}
        with mock.patch.object(firefly, "api_all", router({"/budgets": budgets})), \
             mock.patch.object(firefly, "api", lambda path, params=None: {"data": limits.get(path, [])}):
            manage.save_budget({"name": "Courses", "default": "200", "month": "2026-11", "limit": "200"})
            self.assertEqual(self.writes[0], ("POST", "/budgets", {"name": "Courses", "auto_budget_type": "reset", "auto_budget_amount": "200.00",
                                                                     "auto_budget_period": "monthly", "auto_budget_currency_code": "EUR", "active": True}))
            self.assertEqual(self.writes[1], ("POST", "/budgets/9/limits", {"start": "2026-11-01", "end": "2026-11-30", "amount": "200.00", "currency_code": "EUR"}))
            self.writes.clear()
            manage.save_budget({"original": "Vie", "name": "Vie quotidienne", "default": "", "month": "2026-11", "limit": "80"})
            self.assertEqual(self.writes, [("PUT", "/budgets/1", {"name": "Vie quotidienne", "auto_budget_type": "none"}),
                                           ("PUT", "/budgets/1/limits/11", {"amount": "80.00"})])
            self.writes.clear()
            manage.save_budget({"original": "Vie", "name": "Vie", "month": "2026-11", "limit": ""})
            self.assertEqual(self.writes[-1], ("DELETE", "/budgets/1/limits/11", None))
            with self.assertRaisesRegex(ValueError, "déjà"):
                manage.save_budget({"original": "Vie", "name": "Loisirs"})
            with self.assertRaisesRegex(ValueError, "inconnu"):
                manage.archive_budget({"name": "Nope"})
            manage.archive_budget({"name": "Loisirs"})
            self.assertEqual(self.writes[-1], ("PUT", "/budgets/2", {"name": "Loisirs", "active": False}))

    def test_bills_are_created_changed_and_deleted(self):
        bills = [{"id": "3", "attributes": {"name": "Claude"}}]
        with mock.patch.object(firefly, "api_all", router({"/bills": bills})), \
             mock.patch.object(firefly, "api", lambda path, params=None: {"data": {"id": path.rsplit("/", 1)[1]}}):
            manage.save_bill({"name": "Netflix", "min": "13,49", "max": "", "frequency": "monthly", "date": "2026-12-03"})
            self.assertEqual(self.writes[-1], ("POST", "/bills", {"name": "Netflix", "amount_min": "13.49", "amount_max": "13.49", "date": "2026-12-03",
                                                                    "repeat_freq": "monthly", "skip": 0, "currency_code": "EUR", "active": True}))
            manage.save_bill({"id": "3", "name": "Claude", "min": "20", "max": "25", "frequency": "monthly", "date": "2026-12-21"})
            self.assertEqual(self.writes[-1][:2], ("PUT", "/bills/3"))
            for bad, message in [({"name": "Claude"}, "déjà"), ({"min": "5", "max": "2"}, "maximum"), ({"frequency": "daily"}, "Fréquence"), ({"min": "x"}, "Montant")]:
                with self.assertRaisesRegex(ValueError, message):
                    manage.save_bill({"name": "Spotify", "min": "10", "frequency": "monthly", "date": "2026-12-01", **bad})
            manage.delete_bill({"id": "3"})
            self.assertEqual(self.writes[-1], ("DELETE", "/bills/3", None))

    def test_every_action_table_is_known(self):
        self.assertEqual(set(manage.ACTIONS), {"/api/value", "/api/transaction", "/api/budget", "/api/bill"})

if __name__ == "__main__":
    unittest.main()


class AccountTests(unittest.TestCase):
    def split(self, journal, date, kind, amount, src, dst, src_name="A", dst_name="B"):
        return {"transaction_journal_id": journal, "date": date + "T00:00:00+01:00", "type": kind, "amount": str(amount),
                "source_id": src, "destination_id": dst, "source_name": src_name, "destination_name": dst_name,
                "description": "x", "source_type": "Asset account", "destination_type": "Expense account", "category_name": None,
                "budget_name": None, "notes": None, "bill_name": None, "tags": []}

    def test_balance_is_walked_back_from_the_current_one(self):
        attrs = {"name": "Compte", "type": "asset", "account_role": "defaultAsset", "current_balance": "100",
                 "opening_balance_date": "2026-01-01T00:00:00+01:00", "opening_balance": "0"}
        groups = [{"id": "g1", "attributes": {"transactions": [self.split("2", str(TODAY), "withdrawal", 30, "1", "9")]}},
                  {"id": "g2", "attributes": {"transactions": [self.split("1", str(TODAY - datetime.timedelta(days=2)), "deposit", 50, "8", "1")]}}]

        def api(path, params=None):
            if path == "/accounts/1":
                return {"data": {"attributes": attrs}}
            return {"data": groups, "meta": {"pagination": {"total_pages": 1}}}
        with fake_dt(), mock.patch.object(firefly, "api", api):
            d = accounts.account_data("1")
        self.assertEqual([t["signed"] for t in d["transactions"]], [-30, 50])
        self.assertEqual([t["balance"] for t in d["transactions"]], [100, 130])
        self.assertEqual(d["daily"][-1], [str(TODAY), 100])
        self.assertEqual(d["daily"][-2][1], 130)
        self.assertEqual(d["daily"][-4][1], 80)  # before the deposit
        self.assertEqual(d["start"], "2026-01-01")

    def test_rejects_an_id_that_is_not_a_number(self):
        with self.assertRaises(ValueError):
            accounts.account_data("1/../2")
