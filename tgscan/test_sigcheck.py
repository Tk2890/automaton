import lzma
import struct
import time
import unittest
from datetime import datetime, timezone

import sigcheck as sc

T0 = 1765100000  # some minute


def sig(side="SELL", sym="XAUUSD", said=3783, sl=3848, tp=3629, ts=T0):
    return {"side": side, "symbol": sym, "said": said, "sl": sl, "tps": [tp], "ts": ts}


def bars(*rows, start=T0):
    """rows of (open, high, low, close), one per minute."""
    return [(start + 60 * i, *r) for i, r in enumerate(rows)]


class ParseTests(unittest.TestCase):
    def test_channel_format(self):
        p = sc.parse_signal("Sell NOW XAUUSD @ 3783\nSL @ 3848\nTP @ 3629")
        self.assertEqual(p, {"side": "SELL", "kind": "NOW", "symbol": "XAUUSD", "said": 3783.0,
                             "sl": 3848.0, "tps": [3629.0]})
        p = sc.parse_signal("Sell NOW AUDUSD @ 0.66013\nSL @ 0.66441\nTP @ 0.65062")
        self.assertEqual((p["symbol"], p["said"], p["sl"]), ("AUDUSD", 0.66013, 0.66441))
        p = sc.parse_signal("Buy NOW BTCUSD @ 47760\nSL @ 44210\nTP @ 54330")
        self.assertEqual((p["side"], p["tps"]), ("BUY", [54330.0]))

    def test_variants(self):
        p = sc.parse_signal("XAUUSD BUY @ 2350\nSL: 2340\nTP1: 2360\nTP2: 2375")
        self.assertIsNone(p)  # symbol before side: not this channel's format
        p = sc.parse_signal("BUY LIMIT EURUSD @ 1,0850 SL @ 1,0820 TP1 @ 1,0880 TP2 @ 1,0910")
        self.assertEqual((p["kind"], p["said"], p["tps"]), ("LIMIT", 1.085, [1.088, 1.091]))

    def test_not_signals(self):
        for t in ["NEW BTC SELL TRADE IS COMING.", "BTCUSD > I DOUBLED MY LOT SIZE.",
                  "XAUUSD 1D ANALYSIS\nSo right now, I'm looking for potential SELL entries.",
                  "Sell NOW XAUUSD @ 3783 SL @ 3700 TP @ 3629"]:  # SL on the wrong side
            self.assertIsNone(sc.parse_signal(t), t)

    def test_followups(self):
        self.assertEqual(sc.classify("BTCUSD > LAST TRADE HIT SL. I WILL RE-ENTER NOW."), ["sl_hit", "reenter"])
        self.assertEqual(sc.classify("XAUUSD > I DOUBLED MY LOT SIZE!"), ["double"])
        self.assertEqual(sc.classify("Move SL to entry, risk free now"), ["breakeven"])
        self.assertEqual(sc.classify("TP HIT ✅"), ["tp_hit"])
        self.assertEqual(sc.classify("XAUUSD > STILL HOLDING STRONG."), [])


class SimTests(unittest.TestCase):
    def test_sell_target(self):
        b = bars((3780, 3790, 3770, 3775), (3775, 3776, 3700, 3710), (3710, 3712, 3620, 3625))
        r = sc.simulate(sig(said=3780, sl=3845, tp=3629), b, spread=0.5)
        self.assertEqual(r["status"], "target")
        self.assertAlmostEqual(r["entry"], 3780)
        self.assertAlmostEqual(r["r"], (3780 - 3629) / 65)
        self.assertAlmostEqual(r["mae"], -(3790.5 - 3780) / 65)

    def test_sell_stop_with_spread_and_same_candle(self):
        # candle touches both: the stop counts
        b = bars((3780, 3850, 3600, 3700))
        self.assertEqual(sc.simulate(sig(said=3780, sl=3845), b, spread=0.5)["status"], "stop")
        # only the ask touches the stop
        b = bars((3780, 3844.8, 3770, 3800))
        r = sc.simulate(sig(said=3780, sl=3845), b, spread=0.5)
        self.assertEqual((r["status"], round(r["r"], 2)), ("stop", -1.0))

    def test_buy_gap_and_pips(self):
        b = bars((1.0000, 1.0010, 0.9990, 1.0005), (0.9950, 0.9960, 0.9940, 0.9945))
        r = sc.simulate(sig("BUY", "EURUSD", 1.0, 0.9970, 1.0100), b, spread=0.0001)
        self.assertEqual(r["status"], "stop")
        self.assertAlmostEqual(r["exit"], 0.9950)  # gap below the stop fills at the open
        self.assertAlmostEqual(r["pips"], (0.9950 - 1.0001) / 0.0001)

    def test_open_and_breakeven_and_close(self):
        b = bars((100, 101, 99, 100), (100, 103, 99.5, 102), (102, 102, 99, 99.5))
        s = sig("BUY", "BTCUSD", 100, 95, 120)
        r = sc.simulate(s, b, spread=0, now=T0 + 600)
        self.assertEqual(r["status"], "open")
        self.assertAlmostEqual(r["r"], -0.1)
        r = sc.simulate(s, b, [[T0 + 60, "breakeven"]], spread=0)
        self.assertEqual(r["status"], "breakeven")
        r = sc.simulate(s, b, [[T0 + 70, "close"]], spread=0)
        self.assertEqual((r["status"], r["exit"]), ("closed", 102))

    def test_timeout_and_nodata(self):
        b = bars((100, 101, 99, 100))
        s = sig("BUY", "BTCUSD", 100, 50, 200)
        self.assertEqual(sc.simulate(s, b, now=T0 + 40 * 86400, spread=0)["status"], "timeout")
        self.assertEqual(sc.simulate(s, [], spread=0)["status"], "nodata")


class StateTests(unittest.TestCase):
    def test_feed_and_summary(self):
        st = sc.State(sc.Path("/nonexistent/x.json"))
        st.data["channel"] = "TEST"
        st.feed(10, T0, "Sell NOW XAUUSD @ 3783\nSL @ 3848\nTP @ 3629", None)
        st.feed(11, T0 + 60, "XAUUSD > I DOUBLED MY LOT SIZE!", 10)
        st.feed(12, T0 + 120, "Buy NOW BTCUSD @ 47760\nSL @ 44000\nTP @ 54330", None)
        st.feed(13, T0 + 180, "XAUUSD > LAST TRADE HIT SL.", None)  # no reply: newest XAUUSD signal
        st.feed(14, T0 + 240, "GOLD IS RUNNING AT +240PIPS. KEEP HOLDING.", 10)
        s = st.data["signals"]
        self.assertEqual(sorted(s), ["10", "12"])
        self.assertEqual(s["10"]["doubles"], 1)
        self.assertEqual(s["10"]["claims"], ["sl_hit", "+240pips"])
        self.assertEqual(st.data["last_id"], 14)
        s["10"]["res"] = {"status": "stop", "r": -1.0, "mfe": 0.5, "mae": -1.0, "exit_ts": T0 + 999, "pips": -650}
        s["12"]["res"] = {"status": "target", "r": 1.7, "mfe": 1.7, "mae": -0.2, "exit_ts": T0 + 5000, "pips": 6570}
        text = sc.summary(st.data)
        self.assertIn("Trefferquote 50%", text)
        self.assertIn("Summe +0.7 R", text)
        self.assertIn("1 von 1 Stops zugegeben", text)
        self.assertIn("Lot verdoppelt", text)
        self.assertIn("1'000 $ → 1'007 $", text)
        self.assertIn("Kein Finanzrat", text)


class EvaluateTests(unittest.TestCase):
    def test_stops_loading_when_decided(self):
        st = sc.State(sc.Path("/nonexistent/x.json"))
        st.save = lambda: None
        st.feed(1, T0, "Buy NOW BTCUSD @ 100\nSL @ 95\nTP @ 120", None)
        st.feed(2, time.time() - 3600, "Buy NOW BTCUSD @ 100\nSL @ 50\nTP @ 200", None)
        calls = []

        class FakePrices:
            def bars(self, sym, start, end, ref):
                calls.append((start, end))
                return [(int(start) // 60 * 60, 100, 125, 99, 121)], "test"

            def hours(self, sym, start, end, ref):
                return [], start

        closed = st.evaluate(FakePrices(), log=lambda m: None, workers=2)
        self.assertEqual([s["id"] for s in closed], [1])
        self.assertEqual(sum(1 for c in calls if c[0] == T0), 1)  # decided in the first window
        self.assertEqual(st.data["signals"]["2"]["res"]["status"], "open")  # TP 200 not reached


def candle_file(rows):
    raw = b"".join(struct.pack(">5if", *r, 1.0) for r in rows)
    return lzma.compress(raw, format=lzma.FORMAT_ALONE)


class PriceTests(unittest.TestCase):
    def test_decode_and_scale(self):
        day = int(datetime(2026, 12, 7, tzinfo=timezone.utc).timestamp())
        # file order: seconds, open, close, low, high
        rows = [(0, 3783000, 3785000, 3780000, 3790000), (60, 3785000, 3772000, 3770000, 3786000)]
        b = sc.decode_candles(candle_file(rows), day)
        self.assertEqual(b[1], [day + 60, 3785000, 3786000, 3770000, 3772000])  # ts, open, high, low, close
        self.assertEqual(sc.Prices.scale(b, 3783), 1000.0)

    def test_prices_month_is_zero_based_and_cached(self):
        calls = []
        rows = [(0, 3783000, 3772000, 3770000, 3790000)]

        def fetch(url):
            calls.append(url)
            return candle_file(rows) if url.endswith("BID_candles_min_1.bi5") else None

        pr = sc.Prices(None, fetch=fetch, log=lambda m: None)
        day = datetime(2026, 12, 7, tzinfo=timezone.utc).timestamp()
        out, src = pr.bars("XAUUSD", day, day + 3600, 3783)
        self.assertIn("/XAUUSD/2026/11/07/", calls[0])
        self.assertEqual(out[0][1:], (3783.0, 3790.0, 3770.0, 3772.0))
        self.assertTrue(src.startswith("Dukascopy"))

    def test_stops_at_a_missing_day(self):
        rows = [(0, 100000, 100000, 100000, 100000)]

        def fetch(url):
            if "/2026/11/08/" in url:
                raise TimeoutError
            return candle_file(rows) if url.endswith("BID_candles_min_1.bi5") else None

        pr = sc.Prices(None, fetch=fetch, log=lambda m: None)
        pr.yahoo = lambda *a: []
        day = datetime(2026, 12, 7, tzinfo=timezone.utc).timestamp()
        out, _ = pr.bars("EURUSD", day, day + 3 * 86400, 1.0)
        self.assertEqual([b[0] for b in out], [int(day)])  # nothing from the 9th, after the hole

    def test_crypto_from_binance(self):
        import json as _j
        calls = []
        day = int(datetime(2026, 1, 8, tzinfo=timezone.utc).timestamp())

        def fetch(url):
            calls.append(url)
            start = int(url.split("startTime=")[1].split("&")[0]) // 1000
            n = min(1000, (day + 86400 - start) // 60)
            return _j.dumps([[(start + 60 * i) * 1000, "47760.0", "47800.5", "47700.0", "47750.0", "1"]
                             for i in range(n)]).encode()

        pr = sc.Prices(None, fetch=fetch, log=lambda m: None)
        out, src = pr.bars("BTCUSD", day, day + 86400 - 60, 47760)
        self.assertEqual(len(out), 1440)
        self.assertEqual(len(calls), 2)  # 1000 + 440 minutes
        self.assertIn("symbol=BTCUSDT", calls[0])
        self.assertEqual(out[0][1:], (47760.0, 47800.5, 47700.0, 47750.0))

    def test_503_is_not_a_global_block(self):
        import urllib.error
        tries = []

        def boom(req, timeout):
            tries.append(1)
            raise urllib.error.HTTPError(req.full_url, 503, "x", {}, None)

        old, sc.urllib.request.urlopen = sc.urllib.request.urlopen, boom
        old_sleep, sc.time.sleep = sc.time.sleep, lambda s: None
        try:
            with self.assertRaises(sc.FetchError):
                sc.http("https://example.invalid/x")
        finally:
            sc.urllib.request.urlopen, sc.time.sleep = old, old_sleep
        self.assertEqual(len(tries), 5)
        self.assertLess(sc.THROTTLE.next.get("example.invalid", 0), time.time() + 5)

    def test_account_exit_in_entry_minute(self):
        sigs = [{"ts": T0 + 30, "res": {"status": "stop", "r": -1.0, "exit_ts": T0}},
                {"ts": T0 + 90, "res": {"status": "target", "r": 2.0, "exit_ts": T0 + 600}}]
        acc = sc.account(sigs, 1000, 1)
        self.assertAlmostEqual(acc["end"], 1000 - 10 + 990 * 0.02, places=6)

    def test_failed_day_not_asked_again_and_gives_up(self):
        calls = []

        def fetch(url):
            calls.append(url)
            raise sc.FetchError("HTTP 503")

        pr = sc.Prices(None, fetch=fetch, log=lambda m: None)
        day = datetime(2026, 12, 4, tzinfo=timezone.utc)
        now = day.timestamp() + 20 * 86400
        self.assertIsNone(pr._day("CHFJPY", day, now))
        self.assertIsNone(pr._day("CHFJPY", day, now))
        self.assertEqual(len(calls), 1)
        for d in range(5, 15):
            pr._day("EURGBP", day.replace(day=d), now)
        self.assertTrue(pr.offline)
        self.assertEqual(len(calls), 6)

    def test_hanging_download_does_not_block(self):
        import threading
        st = sc.State(sc.Path("/nonexistent/x.json"))
        st.save = lambda: None
        st.feed(1, T0, "Buy NOW BTCUSD @ 100\nSL @ 95\nTP @ 120", None)
        st.feed(2, T0 + 60, "Buy NOW EURUSD @ 1.1\nSL @ 1.09\nTP @ 1.12", None)
        gate = threading.Event()

        class P:
            def hours(self, sym, start, end, ref):
                return [], start

            def bars(self, sym, start, end, ref):
                if sym == "EURUSD":
                    gate.wait(5)  # hangs
                return [(int(start) // 60 * 60, 100, 125, 99, 121)], "test"

        t = time.time()
        closed = st.evaluate(P(), log=lambda m: None, workers=2, stall=0.5)
        gate.set()
        self.assertLess(time.time() - t, 3)
        self.assertEqual([s["id"] for s in closed], [1])

    def test_mixed_bars_minutes_only_where_needed(self):
        sig = {"symbol": "XAUUSD", "side": "BUY", "said": 2000.0, "sl": 1990.0, "tps": [2020.0],
               "ts": T0 + 600}
        h0 = T0 // 3600 * 3600
        hb = [(h0, 1999, 2003, 1998, 2001),            # signal hour: no level touched
              (h0 + 3600, 2001, 2005, 1995, 2004),     # nothing
              (h0 + 7200, 2004, 2025, 1985, 2010)]     # both SL and TP -> minutes decide
        asked = []

        def minutes(a, b):
            asked.append(a)
            return [(a, 2004, 2004, 1985, 1986)]  # SL first

        bars = mixed_bars = sc.mixed_bars(sig, hb, minutes, [])
        self.assertEqual(asked, [h0 + 7200])
        self.assertEqual(bars[0][1], 2000.0)
        res = sc.simulate(sig, bars, [], now=h0 + 4 * 3600, spread=0)
        self.assertEqual(res["status"], "stop")

    def test_ticks_to_minutes(self):
        raw = b"".join(struct.pack(">3i2f", ms, 0, bid, 1.0, 1.0)
                       for ms, bid in [(0, 100), (30000, 105), (59000, 99), (61000, 101)])
        b = sc.decode_ticks(lzma.compress(raw, format=lzma.FORMAT_ALONE), 3600)
        self.assertEqual(b, [[3600, 100, 105, 99, 99], [3660, 101, 101, 101, 101]])


if __name__ == "__main__":
    unittest.main()
