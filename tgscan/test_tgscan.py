import time
import unittest
import tgscan as tg

PUMP = "CFNunHXyEyAMn5VBHfgh4iUuePCdeuCc2rTG8Ppopump"
ETCH = "CiYjMv6g6QvsAExDtdpcHPraCcZPRNu28Fad4ekEETCH"


def row(mint=PUMP, flags=(), risk=0):
    return {"mint": mint, "symbol": "POLYBEAR", "age_h": 15.2, "mcap": 72000, "liq": 24000,
            "ch1h": 23, "ch6h": 179, "ch24": 20, "buys1h": 49, "sells1h": 38, "vol1h": 3000,
            "flags": list(flags), "risk": risk, "url": "https://dexscreener.com/solana/x"}


class ExtractTests(unittest.TestCase):
    def test_plain_and_links(self):
        text = (f"🚀 new gem {PUMP} aped!\nhttps://dexscreener.com/solana/{ETCH}\n"
                f"https://pump.fun/coin/{PUMP}")
        self.assertEqual(tg.extract_mints(text), [PUMP, ETCH])

    def test_ignores_noise_and_stables(self):
        text = ("So11111111111111111111111111111111111111112 "
                "0x1234567890abcdef1234567890abcdef12345678 "
                "hello lllllllllllllllllllllllllllllllllll "  # 'l' is not base58
                "1111111111111111111111111111111111111111111111111")  # too long
        self.assertEqual(tg.extract_mints(text), [])

    def test_b58_len(self):
        self.assertEqual(tg.b58_len(PUMP), 32)
        self.assertEqual(tg.b58_len("0OIl"), -1)


class TrackerTests(unittest.TestCase):
    def test_reports_once_at_threshold(self):
        tr = tg.Tracker(window_h=6, min_groups=2)
        self.assertFalse(tr.add(PUMP, 1, "Alpha", 1000, 11))
        self.assertFalse(tr.add(PUMP, 1, "Alpha", 1010, 12))  # same group again
        self.assertTrue(tr.add(PUMP, 2, "Beta", 1020, 11))
        self.assertFalse(tr.add(PUMP, 3, "Gamma", 1030, 13))  # already reported
        s = tr.seen[PUMP]
        self.assertEqual((len(s.chats), len(s.senders), s.mentions), (3, 3, 4))
        self.assertEqual(s.first_chat, "Alpha")

    def test_window_resets(self):
        tr = tg.Tracker(window_h=1, min_groups=2)
        tr.add(PUMP, 1, "Alpha", 0)
        self.assertFalse(tr.add(PUMP, 2, "Beta", 7200))  # 2h later: old mention expired

    def test_history_out_of_order(self):
        tr = tg.Tracker(window_h=6, min_groups=2)
        tr.add(PUMP, 1, "Alpha", 5000)
        tr.add(PUMP, 2, "Beta", 1000)  # history is read newest first
        self.assertEqual(tr.seen[PUMP].first_ts, 1000)

    def test_ranking(self):
        tr = tg.Tracker(window_h=6, min_groups=2)
        tr.add(ETCH, 1, "A", 100)
        for c in (1, 2, 3):
            tr.add(PUMP, c, str(c), 100)
        self.assertEqual([m for m, _ in tr.ranking(now=200)], [PUMP, ETCH])
        self.assertEqual(tr.ranking(now=100 + 7 * 3600), [])


class ReportTests(unittest.TestCase):
    def test_is_good(self):
        self.assertTrue(tg.is_good(row(flags=["LATE"], risk=15), 30))
        self.assertFalse(tg.is_good(row(flags=["BUNDLED"], risk=25), 30))
        self.assertFalse(tg.is_good(row(risk=30), 30))

    def test_report_text(self):
        tr = tg.Tracker()
        tr.add(PUMP, 1, "Alpha Calls", 1000, 7)
        tr.add(PUMP, 2, "Degen Club", 1100, 8)
        txt = tg.report(row(), tr.seen[PUMP])
        self.assertIn("POLYBEAR – in 2 Gruppen, 2 Erwähnungen von 2 Leuten", txt)
        self.assertIn("Alpha Calls, Degen Club", txt)
        self.assertIn(PUMP, txt)
        self.assertIn("Kein Finanzrat", txt)

    def test_group_filter(self):
        cfg = {"only_groups": ["calls"], "ignore_groups": ["spam"]}
        self.assertTrue(tg.chat_allowed("Alpha CALLS", cfg))
        self.assertFalse(tg.chat_allowed("Spam Calls", cfg))
        self.assertFalse(tg.chat_allowed("Chat", cfg))
        self.assertTrue(tg.chat_allowed("anything", {}))

    def test_print_ranking_picks_good(self):
        class FakeChecker:
            def market(self, mints):
                return [row(PUMP), row(ETCH, flags=["RUG"], risk=60)]
        import time
        tr = tg.Tracker(min_groups=2)
        for c in (1, 2):
            tr.add(PUMP, c, str(c), time.time())
            tr.add(ETCH, c, str(c), time.time())
        import io, contextlib
        with contextlib.redirect_stdout(io.StringIO()):
            good = tg.print_ranking(tr, FakeChecker(), top=10, max_risk=30)
        self.assertEqual([t["mint"] for t, _ in good], [PUMP])


class SummaryTests(unittest.TestCase):
    def test_summary_text(self):
        tr = tg.Tracker()
        tr.add(PUMP, 1, "A", 1000, 7)
        tr.add(PUMP, 2, "B", 1000, 8)
        good = dict(row(), wallets={"traders": 30, "buyers": 23, "sellers": 13}, dev_pct=0.0, dev_initial_pct=1.2)
        bad = row(ETCH, flags=["BUNDLED", "DEV_EXITED"], risk=45)
        txt = tg.summary_text([bad, good], tr)
        lines = txt.splitlines()
        self.assertTrue(lines[1].startswith("✅ POLYBEAR | Risiko 0 -"))  # sorted by risk
        self.assertIn("Wallets 30 (23K/13V)", lines[1])
        self.assertIn("Gruppen 2 Leute 2 Erw 2", lines[1])
        self.assertEqual(lines[2], PUMP)
        self.assertTrue(lines[3].startswith("❌ POLYBEAR | Risiko 45 BUNDLED,DEV_EXITED"))
        self.assertEqual(lines[4], ETCH)


class BotTxAndHolderTests(unittest.TestCase):
    def test_bot_tx_is_only_a_hint(self):
        t = row(flags=["NEW", "BOT_TX"], risk=20)
        t["wallets"] = {"traders": 1, "buyers": 1, "sellers": 0, "trades": 1, "tx_1h": 815}
        self.assertTrue(tg.is_good(t, 30))
        tr = tg.Tracker()
        tr.add(PUMP, 1, "A", 1000)
        txt = tg.report(t, tr.seen[PUMP], "Holder 705")
        self.assertIn("⚠ Volumen-Bots aktiv: 815 Transaktionen/h, aber nur 1 echte", txt)
        self.assertIn("Holder 705", txt)
        self.assertIn("⚠ Volumen-Bots", tg.summary_text([t], tr))

    def test_holder_growth(self):
        import tempfile, pathlib
        with tempfile.TemporaryDirectory() as d:
            path = pathlib.Path(d) / "h.json"
            log = tg.HolderLog(path)
            t0 = time.time() - 3600
            log.record(PUMP, "QKey", 500, t0)
            self.assertFalse(log.due_alert(PUMP))
            log.record(PUMP, "QKey", 520, t0 + 900)
            self.assertFalse(log.due_alert(PUMP))  # +4 %: not enough
            log.record(PUMP, "QKey", 640, t0 + 1800)
            self.assertIn("Holder 640 (+140 = +28 % seit", log.text(PUMP))
            self.assertTrue(log.due_alert(PUMP))
            self.assertFalse(log.due_alert(PUMP))  # no repeat at the same level
            log.record(PUMP, "QKey", 700, t0 + 2700)
            self.assertFalse(log.due_alert(PUMP))  # +9 % over the last alert level
            again = tg.HolderLog(path)  # survives a restart
            self.assertEqual(again.growth(PUMP)[:2], (500, 700))
            self.assertEqual(again.watching(), [PUMP])

    def test_growth_alert_text(self):
        log = tg.HolderLog()
        log.record(PUMP, "QKey", 500, time.time() - 1800)
        log.record(PUMP, "QKey", 700)
        txt = tg.growth_alert("QKey", PUMP, log, row(flags=["BOT_TX"], risk=10))
        self.assertIn("📈 QKey: die Holder wachsen", txt)
        self.assertIn("+200 = +40 %", txt)
        self.assertIn(PUMP, txt)


class ClusterTextTests(unittest.TestCase):
    def test_cluster_lines(self):
        t = row(flags=["CLUSTER"], risk=25)
        t.update(clusters=[{"wallets": 5, "pct": 11.6}, {"wallets": 2, "pct": 5.1}], cluster_checked=24)
        tr = tg.Tracker()
        tr.add(PUMP, 1, "A", 1000)
        self.assertIn("Cluster (gleiche Geldquelle): 5 Wallets = 11.6 %, 2 Wallets = 5.1 %",
                      tg.report(t, tr.seen[PUMP]))
        self.assertIn("Cluster 11.6%+5.1%", tg.summary_text([t], tr))
        self.assertEqual(tg.cluster_text(row()), "")
        t.update(clusters=[])
        self.assertEqual(tg.cluster_text(t), "Cluster: keine (Top 24 Holder geprüft)")

    def test_checker_clusters_updates_risk(self):
        class FakeChain:
            def cluster_check(self, t):
                return ["CLUSTER"], {"clusters": [{"wallets": 5, "pct": 11.6}], "cluster_checked": 24}
        c = tg.Checker.__new__(tg.Checker)
        c.chain = FakeChain()
        t = c.clusters(row(flags=["NEW"], risk=10))
        self.assertEqual((t["flags"], t["risk"]), (["NEW", "CLUSTER"], 35))
        self.assertFalse(tg.is_good(t, 30))


class SimLineTests(unittest.TestCase):
    def test_sim_in_report_and_summary(self):
        t = row()
        t["sim"] = {"stop": 30, "target": 100, "horizon": 24, "data_h": 80,
                    "history": {"n": 100, "target": 13, "stop": 69, "open": 18, "avg_ret": -0.07},
                    "mc": {"paths": 5000, "target": 1750, "stop": 2900, "open": 350, "avg_ret": 0.19,
                           "median_ret": -0.3}}
        tr = tg.Tracker()
        tr.add(PUMP, 1, "A", 1000)
        txt = tg.report(t, tr.seen[PUMP])
        self.assertIn("Vergangenheit (100 Einstiege): Ziel zuerst 13%, Stop zuerst 69%", txt)
        self.assertIn("Chancen: unklar", tg.summary_text([t], tr))


class RestartTests(unittest.TestCase):
    def test_live_mode_restarts_after_errors(self):
        import io, contextlib
        calls = []

        async def fake_run(a, cfg):
            calls.append(a.hours)
            if len(calls) == 1:
                raise ConnectionError("network gone")
            if len(calls) == 2:
                return  # disconnected normally
            raise KeyboardInterrupt

        saved = (tg.run, tg.load_config, tg.time.sleep)
        tg.run, tg.load_config, tg.time.sleep = fake_run, (lambda: {}), (lambda s: None)
        try:
            with contextlib.redirect_stdout(io.StringIO()) as out:
                tg.main(["--hours", "6"])
        finally:
            tg.run, tg.load_config, tg.time.sleep = saved
        self.assertEqual(len(calls), 3)
        self.assertEqual(calls[0], 6)
        self.assertLess(calls[1], 1)  # after a restart only the last minutes are read again
        self.assertIn("Fehler: ConnectionError", out.getvalue())

    def test_once_does_not_restart(self):
        calls = []

        async def fake_run(a, cfg):
            calls.append(1)

        saved = (tg.run, tg.load_config)
        tg.run, tg.load_config = fake_run, (lambda: {})
        try:
            tg.main(["--once"])
        finally:
            tg.run, tg.load_config = saved
        self.assertEqual(calls, [1])


class HistoryTests(unittest.TestCase):
    def test_scan_history_skips_quiet_and_private(self):
        import asyncio, datetime, io, contextlib, time
        now = datetime.datetime.fromtimestamp(time.time(), datetime.timezone.utc)
        old = now - datetime.timedelta(days=3)

        class D:
            def __init__(self, id, name, group, date):
                self.id, self.name, self.is_group, self.is_channel, self.date = id, name, group, False, date

        class M:
            def __init__(self, text, date, sender=1):
                self.message, self.date, self.sender_id = text, date, sender

        chats = [D(1, "Alpha", True, now), D(2, "Beta", True, now), D(3, "Quiet", True, old),
                 D(4, "Mama", False, now)]
        msgs = {1: [M(f"buy {PUMP}", now)], 2: [M(f"{PUMP} 🚀", now, 2), M(ETCH, old)]}
        read = []

        class Client:
            async def iter_dialogs(self):
                for d in chats:
                    yield d

            async def iter_messages(self, d, limit):
                read.append(d.name)
                for m in msgs.get(d.id, []):
                    yield m

        tr = tg.Tracker(min_groups=2)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            asyncio.run(tg.scan_history(Client(), {}, tr, hours=6, per_chat=100))
        self.assertEqual(read, ["Alpha", "Beta"])  # quiet group and private chat not read
        self.assertEqual(list(tr.seen), [PUMP])  # ETCH mention is older than the window
        self.assertEqual(len(tr.seen[PUMP].chats), 2)
        self.assertIn("[2/2] Beta", out.getvalue())


if __name__ == "__main__":
    unittest.main()
