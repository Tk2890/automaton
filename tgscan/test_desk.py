import unittest

import desk
import tgscan as tg

PUMP = "CFNunHXyEyAMn5VBHfgh4iUuePCdeuCc2rTG8Ppopump"
ETCH = "CiYjMv6g6QvsAExDtdpcHPraCcZPRNu28Fad4ekEETCH"
GOOD_SIM = {"history": {"n": 50, "avg_ret": 0.2, "target": 20, "stop": 10, "open": 20},
            "mc": {"paths": 5000, "avg_ret": 0.15, "target": 1, "stop": 1, "open": 1, "median_ret": 0.1}}
COIN_SIM = {"history": {"n": 50, "avg_ret": 0.0}, "mc": {"paths": 5000, "avg_ret": 0.02}}
BAD_SIM = {"history": {"n": 50, "avg_ret": -0.3}, "mc": {"paths": 5000, "avg_ret": -0.2}}


def coin(mint=PUMP, flags=(), risk=0, **kw):
    t = {"mint": mint, "symbol": "GOOD", "age_h": 15, "mcap": 120_000, "liq": 30_000, "price": 0.00012,
         "ch1h": 5, "ch6h": 20, "ch24": 60, "buys1h": 120, "sells1h": 90, "vol1h": 20_000, "socials": 2,
         "flags": list(flags), "risk": risk, "url": "u", "pairs": ["POOL"], "holders": 400,
         "top10_pct": 20, "clusters": [], "sim": GOOD_SIM}
    t.update(kw)
    return t


def book():
    return desk.Book(None, money=1000, price_of=lambda m: 100.0)


def seen(groups=3, people=5):
    s = tg.Seen(first_ts=1000, first_chat="A", last_ts=1000 + 3600)
    s.chats = {i: f"G{i}" for i in range(groups)}
    s.senders = set(range(people))
    s.mentions = 8
    return s


class SizeTests(unittest.TestCase):
    def test_money_rule(self):
        p = desk.plan(coin())
        # 0.5 % of 1000 $ = 5 $ max loss; a stop costs 30 % + 2x2 % fees = 34 %
        self.assertAlmostEqual(desk.size(1000, p), 14.71, places=2)
        self.assertAlmostEqual(p["rr"], 0.96 / 0.34, places=3)

    def test_cap_10_pct(self):
        rules = dict(desk.RULES, stop=1, fee_pct=0)
        self.assertEqual(desk.size(1000, desk.plan(coin(), rules), rules), 100.0)


class MeetingTests(unittest.TestCase):
    def test_buy_only_when_everything_passes(self):
        b = book()
        m = desk.meeting(coin(), b, seen(), (300, 400, 2.0))
        self.assertEqual(m["decision"], "BUY", m["text"])
        for role in ("Scout", "Infos", "Stimmung", "Charts", "Risiko", "Skeptiker", "Chef", "Kein Finanzrat"):
            self.assertIn(role, m["text"])
        self.assertEqual(b.held(), {PUMP})
        self.assertAlmostEqual(b.trades[0]["amount"], 14.71, places=2)
        self.assertEqual(b.data["sol_start"], 100.0)

    def test_hard_flag_fails_risk(self):
        m = desk.meeting(coin(flags=["CLUSTER"], risk=25), book(), seen())
        self.assertEqual(m["decision"], "SKIP")
        self.assertIn("FAIL", m["text"])

    def test_low_liquidity_fails(self):
        self.assertEqual(desk.meeting(coin(liq=5000), book(), seen())["decision"], "SKIP")

    def test_skeptic_strong_objection(self):
        m = desk.meeting(coin(flags=["LATE"], risk=15, ch24=400), book(), seen())
        self.assertEqual(m["decision"], "SKIP")
        self.assertIn("Pump ist schon gelaufen", m["text"])
        self.assertEqual(desk.meeting(coin(sim=BAD_SIM), book(), seen())["decision"], "SKIP")
        self.assertEqual(desk.meeting(coin(), book(), seen(), (400, 300, 2.0))["decision"], "SKIP")

    def test_default_wait(self):
        # coin flip + bot volume = two weak objections -> WAIT
        m = desk.meeting(coin(sim=COIN_SIM, flags=["BOT_TX"], risk=10), book(), seen())
        self.assertEqual(m["decision"], "WAIT", m["text"])
        self.assertEqual(desk.meeting(coin(sim=COIN_SIM), book(), seen())["decision"], "BUY")

    def test_no_double_position_and_max_open(self):
        b = book()
        desk.meeting(coin(), b, seen())
        m = desk.meeting(coin(), b, seen())
        self.assertEqual(m["decision"], "SKIP")
        self.assertIn("schon im", m["text"])
        self.assertEqual(len(b.trades), 1)
        b2 = book()
        for i in range(5):
            desk.meeting(coin(mint=f"M{i}"), b2, seen())
        self.assertEqual(desk.meeting(coin(mint="M9"), b2, seen())["decision"], "SKIP")


class SettleTests(unittest.TestCase):
    def setUp(self):
        self.b = book()
        self.b.add(coin(price=1.0), "BUY", desk.plan(coin(price=1.0)), 10.0, now=1000)
        self.x = self.b.trades[0]

    def test_target(self):
        bars = [(900, 1, 3, 0.5, 1), (1300, 1, 1.2, 0.9, 1.1), (1600, 1.1, 2.1, 1.0, 2.0)]
        closed = self.b.update(now=2000, bars_of=lambda p: bars, pause=0)
        self.assertEqual(closed, [self.x])
        self.assertEqual(self.x["status"], "target")
        self.assertAlmostEqual(self.x["ret"], 2.0 * 0.98 / 1.02 - 1)
        self.assertGreater(self.b.equity(), 1000)

    def test_gap_down_fills_at_open(self):
        bars = [(1300, 0.5, 0.6, 0.4, 0.45)]
        self.b.update(now=2000, bars_of=lambda p: bars, pause=0)
        self.assertEqual((self.x["status"], self.x["exit_px"]), ("stop", 0.5))
        self.assertLess(self.b.equity(), 1000)

    def test_open_then_timeout(self):
        bars = [(1300, 1, 1.2, 0.9, 1.1)]
        self.assertEqual(self.b.update(now=2000, bars_of=lambda p: bars, pause=0), [])
        self.assertEqual(self.x["status"], "open")
        self.b.update(now=1000 + 25 * 3600, bars_of=lambda p: bars, pause=0)
        self.assertEqual((self.x["status"], self.x["exit_px"]), ("timeout", 1.1))


class ReportTests(unittest.TestCase):
    def test_stats_and_report(self):
        b = book()
        for i, (d, st, r) in enumerate([("BUY", "target", 0.9), ("BUY", "stop", -0.34), ("BUY", "stop", -0.34),
                                        ("SKIP", "stop", -0.34), ("WAIT", "target", 0.9)]):
            b.trades.append({"mint": f"M{i}", "symbol": "X", "decision": d, "status": st, "ret": r,
                             "amount": 10.0, "pnl": round(10 * r, 2) if d == "BUY" else 0.0})
        s = desk.stats([x for x in b.trades if x["decision"] == "BUY"])
        self.assertEqual((s["n"], s["worst_streak"]), (3, 2))
        self.assertAlmostEqual(s["expectancy"], (0.9 - 0.68) / 3)
        text = desk.report(b, 0.05)
        self.assertIn("Treffer 33%", text)
        self.assertIn("SKIP (1", text)
        self.assertIn("der Desk lag richtig", text)
        self.assertIn("da wäre was drin gewesen", text)
        self.assertIn("50 Trades (jetzt 3)", text)
        self.assertIn("Kein Finanzrat", text)

    def test_fmt_px(self):
        self.assertEqual(desk.fmt_px(0.000012345), "0.00001234")
        self.assertEqual(desk.fmt_px(1.5), "1.5000")


class DashboardTests(unittest.TestCase):
    def test_empty_book(self):
        import dashboard
        page = dashboard.build(book())
        self.assertIn("<!DOCTYPE html>", page)
        self.assertIn("Das Logbuch ist noch leer", page)
        self.assertIn("Kein Finanzrat", page)

    def test_with_trades(self):
        import dashboard
        b = book()
        b.add(coin(price=1.0), "BUY", desk.plan(coin(price=1.0)), 10.0, now=1000)
        b.update(now=2000, bars_of=lambda p: [(1300, 1, 2.1, 0.9, 2.0)], pause=0)
        b.add(coin(mint=ETCH, symbol="<x>", price=1.0), "SKIP", desk.plan(coin(price=1.0)), 0.0, now=1500)
        page = dashboard.build(b, -0.05)
        self.assertIn("&lt;x&gt;", page)  # coin names are escaped
        self.assertNotIn("<x>", page)
        pts = dashboard.equity_points(b)
        self.assertEqual(len(pts), 2)
        self.assertGreater(pts[-1]["eq"], 1000)
        self.assertEqual(dashboard.max_drawdown([{"eq": 100}, {"eq": 120}, {"eq": 90}]), 90 / 120 - 1)
        self.assertEqual([h["n"] for h in dashboard.histogram([-0.34, 0.92, 5])][0], 1)


class SummaryTests(unittest.TestCase):
    def test_summary_shows_chief(self):
        tr = tg.Tracker()
        r = coin(desk="WAIT")
        r.pop("sim")
        self.assertIn("Chef: WAIT", tg.summary_text([r], tr))


if __name__ == "__main__":
    unittest.main()
