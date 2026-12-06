"""Offline tests: Helius and Telegram are replaced by fakes. Run: python -m unittest test_qlo"""

import tempfile
import unittest
from pathlib import Path

import qlo

MINT = "7GCihgDB8fe6KNjn2MYtkzZcRjQy3t9GHdC8uHYmW2hr"
MINT2 = "Ce2gx9KGXJ6C9Mp5b5x1sn9KgQ2gvkGh1jZkJzdvpump"


class FakeHelius:
    def __init__(self, first_tx_age_h):
        self.first_tx_age_h = first_tx_age_h

    def age_minutes(self, mint, grad_ts, min_age_h):
        return self.first_tx_age_h * 60

    def token_meta(self, mint):
        return "<b>X</b>", "Evil & Co"


class FakeTelegram:
    token = "fake"

    def __init__(self):
        self.sent = []

    def send(self, chat_id, text, buttons=None):
        self.sent.append((chat_id, text))
        return {"ok": True}

    def api(self, method, params, timeout=15):
        return {"ok": True, "result": {"status": "member"}}


def make_app(age_h=8.0, allowed=()):
    tmp = Path(tempfile.mkdtemp())
    cfg = {"helius_key": "k", "tg_token": "", "min_age_hours": 6.0,
           "channel": "", "allowed_users": set(allowed)}
    app = qlo.App(cfg, qlo.State(tmp))
    app.rpc = FakeHelius(age_h)
    app.tg = FakeTelegram()
    return app, tmp


class EventTests(unittest.TestCase):
    def test_subscription_confirmation_is_ignored(self):
        app, _ = make_app()
        self.assertFalse(app.on_event({"message": "Successfully subscribed to token migrations."}))

    def test_migration_is_queued_once(self):
        app, _ = make_app()
        ev = {"signature": "s", "mint": MINT2, "txType": "migrate", "pool": "pump-amm"}
        self.assertTrue(app.on_event(ev, now=1000))
        self.assertFalse(app.on_event(ev, now=1010))  # duplicate within an hour
        self.assertEqual(len(app.state.queue), 1)

    def test_other_tx_types_and_bad_mints_are_ignored(self):
        app, _ = make_app()
        self.assertFalse(app.on_event({"mint": MINT, "txType": "buy"}))
        self.assertFalse(app.on_event({"mint": "not-a-mint!", "txType": "migrate"}))
        self.assertFalse(app.on_event(["list"]))


class ProcessTests(unittest.TestCase):
    def test_slow_token_alerts_subscribers_and_logs_csv(self):
        app, tmp = make_app(age_h=8.0)
        app.state.users["42"] = {"member": True, "checked": 9e18}
        self.assertTrue(app.process(MINT, 1_000_000))
        self.assertEqual(len(app.tg.sent), 1)
        text = app.tg.sent[0][1]
        self.assertIn("8.0 h", text)
        self.assertIn("&lt;b&gt;X&lt;/b&gt;", text)  # creator-chosen name is escaped
        self.assertNotIn("<b>X</b>", text)
        self.assertIn(MINT, (tmp / "alerts.csv").read_text())

    def test_fast_token_is_skipped(self):
        app, tmp = make_app(age_h=0.2)
        app.state.users["42"] = {"member": True, "checked": 9e18}
        self.assertFalse(app.process(MINT, 1_000_000))
        self.assertEqual(app.tg.sent, [])
        self.assertFalse((tmp / "alerts.csv").exists())


class TelegramTests(unittest.TestCase):
    def upd(self, uid, text):
        return {"message": {"chat": {"id": uid, "type": "private"}, "text": text}}

    def test_allowlist_blocks_strangers(self):
        app, _ = make_app(allowed={"1"})
        app.on_update(self.upd(2, "/start"))
        self.assertNotIn("2", app.state.users)
        app.on_update(self.upd(1, "/start"))
        self.assertIn("1", app.state.users)

    def test_start_status_stop(self):
        app, tmp = make_app()
        app.on_update(self.upd(5, "/start"))
        self.assertTrue((tmp / "users.json").exists())
        app.on_update(self.upd(5, "/status"))
        self.assertIn("QLO", app.tg.sent[-1][1])
        app.on_update(self.upd(5, "/stop"))
        self.assertNotIn("5", app.state.users)


class AgeWalkTests(unittest.TestCase):
    def test_paging_stops_at_threshold(self):
        state = qlo.State(Path(tempfile.mkdtemp()))
        h = qlo.Helius("k", state)
        grad = 100_000
        pages = [
            {"result": [{"signature": f"a{i}", "blockTime": grad - 10 * i} for i in range(1000)]},
            {"result": [{"signature": "old", "blockTime": grad - 7 * 3600}]},
        ]
        calls = []
        h.call = lambda m, p: (calls.append(p), pages[len(calls) - 1])[1]
        mins = h.age_minutes(MINT, grad, 6)
        self.assertAlmostEqual(mins, 420)
        self.assertEqual(calls[1][1]["before"], "a999")


class ConfigTests(unittest.TestCase):
    def test_placeholder_key_is_rejected(self):
        p = Path(tempfile.mkdtemp()) / "config.json"
        p.write_text('{"helius_key": "PUT_YOUR_HELIUS_API_KEY_HERE"}')
        with self.assertRaises(SystemExit):
            qlo.load_config(p)

    def test_placeholder_tg_token_means_console_only(self):
        p = Path(tempfile.mkdtemp()) / "config.json"
        p.write_text('{"helius_key": "abc", "tg_token": "PUT_YOUR_BOT_TOKEN_HERE", "allowed_users": [123]}')
        cfg = qlo.load_config(p)
        self.assertEqual(cfg["tg_token"], "")
        self.assertEqual(cfg["allowed_users"], {"123"})


if __name__ == "__main__":
    unittest.main()
