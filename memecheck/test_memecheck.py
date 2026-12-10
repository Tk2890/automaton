"""Offline tests, no network. Run: python -m unittest test_memecheck"""

import json
import unittest

import memecheck as mc

MINT = "CqsfiKuJmC3TFFgM4uN3frQ6cphP2TMP5yXUbHpipump"
NOW = 1_800_000_000_000


def pair(dex="pumpswap", liq=100_000, mcap=1_000_000, vol24=500_000, vol1h=20_000,
         h1=5, h6=10, h24=50, b1=300, s1=200, age_h=24, socials=1, addr="POOL1"):
    return {
        "baseToken": {"address": MINT, "symbol": "TEST", "name": "Test"},
        "dexId": dex, "pairAddress": addr,
        "pairCreatedAt": NOW - age_h * 3.6e6,
        "liquidity": {"usd": liq} if liq is not None else None,
        "marketCap": mcap,
        "volume": {"h1": vol1h, "h24": vol24},
        "priceChange": {"m5": 0, "h1": h1, "h6": h6, "h24": h24},
        "txns": {"h1": {"buys": b1, "sells": s1}, "h24": {"buys": b1 * 10, "sells": s1 * 10}},
        "info": {"socials": [{}] * socials},
    }


def flags(**kw):
    return mc.market_flags(mc.summarize(MINT, [pair(**kw)], NOW))


class FlagTests(unittest.TestCase):
    def test_healthy_token_has_no_flags(self):
        self.assertEqual(flags(), [])

    def test_rug_on_crash(self):
        self.assertIn("RUG", flags(h1=-80))

    def test_rug_on_missing_liquidity_but_not_on_bonding_curve(self):
        self.assertIn("RUG", flags(liq=0, vol24=50_000))
        f = flags(dex="pumpfun", liq=None, vol24=50_000, mcap=20_000)
        self.assertNotIn("RUG", f)
        self.assertIn("CURVE", f)

    def test_wash_trading(self):
        self.assertIn("WASH", flags(mcap=100_000, vol24=15_000_000, age_h=4))

    def test_bot_spam(self):
        self.assertIn("BOTSPAM", flags(b1=20_000, s1=19_000, vol1h=50_000))

    def test_thin_liquidity_only_for_young_tokens(self):
        self.assertIn("THIN_LIQ", flags(mcap=3_000_000, liq=100_000))
        self.assertNotIn("THIN_LIQ", flags(mcap=300e6, liq=1.1e6, age_h=900 * 24))

    def test_late_dumping_sellers(self):
        f = flags(h24=900, h1=-30, b1=100, s1=300)
        self.assertTrue({"LATE", "DUMPING", "SELLERS"} <= set(f))

    def test_risk_is_capped_and_never_green(self):
        self.assertEqual(mc.risk(list(mc.FLAGS)), 100)
        self.assertEqual(mc.verdict(0), "🟡 NORMAL")
        self.assertEqual(mc.verdict(60), "🔴 HOCH")


class SummaryTests(unittest.TestCase):
    def test_pools_are_merged(self):
        t = mc.summarize(MINT, [pair(liq=50_000, vol1h=1000, addr="A"),
                                pair(liq=80_000, vol1h=2000, addr="B")], NOW)
        self.assertEqual(t["liq"], 130_000)
        self.assertEqual(t["vol1h"], 3000)
        self.assertEqual(t["pairs"], ["A", "B"])

    def test_unknown_token(self):
        self.assertIsNone(mc.summarize("Other1111111111111111111111111111111", [pair()], NOW))


class FakeChain(mc.Chain):
    def __init__(self, mint_auth=None, freeze=None):
        self.mint_auth, self.freeze = mint_auth, freeze

    def rpc(self, method, params):
        if method == "getAccountInfo":
            return {"value": {"data": {"parsed": {"info": {
                "mintAuthority": self.mint_auth, "freezeAuthority": self.freeze,
                "supply": "1000000000000", "decimals": 6}}}}}
        if method == "getTokenLargestAccounts":
            # 1st = pool (40%), then 10 wallets with 4% each
            return {"value": [{"address": "pool_vault", "uiAmount": 400_000}] +
                             [{"address": f"w{i}", "uiAmount": 40_000} for i in range(10)]}
        if method == "getMultipleAccounts":
            owner = lambda a: "POOL1" if a == "pool_vault" else "someone"
            return {"value": [{"data": {"parsed": {"info": {"owner": owner(a)}}}} for a in params[0]]}
        raise AssertionError(method)


class ChainTests(unittest.TestCase):
    def test_pool_is_excluded_and_top10_flagged(self):
        t = mc.summarize(MINT, [pair()], NOW)
        f, info = FakeChain().check(t)
        self.assertEqual(info["top10_pct"], 40.0)  # without the 40 % pool
        self.assertEqual(f, ["TOP10"])

    def test_gecko_fallback_when_rpc_limited(self):
        class Limited(FakeChain):
            def rpc(self, method, params):
                if method == "getTokenLargestAccounts":
                    raise RuntimeError("429 Too many requests")
                return super().rpc(method, params)
        t = mc.summarize(MINT, [pair()], NOW)
        t.update(mcap=100_000, liq=20_000, curve=False)  # pool holds ~10 % of supply
        orig = mc.gecko_holders
        try:
            mc.gecko_holders = lambda m: {"count": 571, "top10": 34.0, "top11_20": 14.3}
            f, info = Limited().check(t)
            self.assertEqual((info["holders"], info["top10_pct"]), (571, 24.0))
            self.assertNotIn("TOP10", f)
            mc.gecko_holders = lambda m: {"count": 90, "top10": 55.0, "top11_20": 10}
            f, info = Limited().check(t)
            self.assertIn("TOP10", f)
            mc.gecko_holders = lambda m: None
            f, info = Limited().check(t)
            self.assertEqual(info["top10_error"], "Zugang limitiert")
        finally:
            mc.gecko_holders = orig

    def test_authorities(self):
        t = mc.summarize(MINT, [pair()], NOW)
        f, _ = FakeChain(mint_auth="X", freeze="Y").check(t)
        self.assertIn("MINT_AUTH", f)
        self.assertIn("FREEZE", f)


class NewModeTests(unittest.TestCase):
    def test_classify_x(self):
        self.assertEqual(mc.classify_x([{"type": "twitter", "url": "https://x.com/elonmusk/status/123?s=20"}]),
                         ("tweet", "Tweet von @elonmusk"))
        self.assertEqual(mc.classify_x([{"type": "twitter", "url": "https://x.com/i/communities/99"}])[0], "community")
        self.assertEqual(mc.classify_x([{"type": "twitter", "url": "https://x.com/MyCoin?s=11"}]),
                         ("account", "@MyCoin"))
        self.assertEqual(mc.classify_x([{"label": "Website", "url": "https://a.com"}]), ("none", "-"))

    def test_analyze_new_flags_borrowed_tweet(self):
        promo = {MINT: {"profile": True, "boost": 0, "cto": False, "new_pool": False,
                        "links": [{"type": "twitter", "url": "https://x.com/elonmusk/status/1"}]}}
        orig = mc.pairs_for
        mc.pairs_for = lambda mints: [pair()]
        try:
            rows = mc.analyze_new(promo)
        finally:
            mc.pairs_for = orig
        self.assertEqual(len(rows), 1)
        self.assertIn("BORROWED_X", rows[0]["flags"])
        self.assertEqual(mc.promo_text(rows[0]), "Profil")


class OpenTests(unittest.TestCase):
    def test_research_links(self):
        t = mc.summarize(MINT, [pair()], NOW)
        t["symbol"] = "$TE ST!"
        links = dict(mc.research_links(t))
        self.assertEqual(links["Pump.fun (Kommentare)"], f"https://pump.fun/coin/{MINT}")
        self.assertIn(f"q={MINT}", links["X: Contract-Adresse"])
        self.assertEqual(links["X: $TEST"], "https://x.com/search?q=%24TEST&f=live")

    def test_no_pumpfun_link_for_other_tokens(self):
        t = {"mint": "So11111111111111111111111111111111111111112", "symbol": "X", "url": "u"}
        self.assertNotIn("Pump.fun (Kommentare)", dict(mc.research_links(t)))

    def test_each_coin_opened_once(self):
        t = mc.summarize(MINT, [pair()], NOW)
        calls, orig = [], mc.open_url
        mc.open_url = lambda u: calls.append(u) or True
        orig_sleep, mc.time.sleep = mc.time.sleep, lambda s: None
        try:
            opened = set()
            mc.open_research([t], opened)
            mc.open_research([t], opened)  # --watch: second round opens nothing
        finally:
            mc.open_url, mc.time.sleep = orig, orig_sleep
        self.assertEqual(len(calls), 4)


class FakeBitquery(mc.Bitquery):
    def __init__(self, rows):
        super().__init__("t")
        self.rows, self.calls = rows, []

    def post(self, variables):
        self.calls.append(variables)
        return {"data": {"Solana": {"DEXTradeByTokens": self.rows}}}


class BitqueryTests(unittest.TestCase):
    def row(self, traders, trades, mint=MINT):
        return {"Trade": {"Currency": {"MintAddress": mint}}, "traders": str(traders),
                "buyers": traders // 2, "sellers": traders // 2, "trades": str(trades)}

    def run_analyze(self, rows):
        orig = mc.pairs_for
        mc.pairs_for = lambda mints: [pair()]
        try:
            return mc.analyze([MINT], set(), wallets_src=FakeBitquery(rows))[0]
        finally:
            mc.pairs_for = orig

    def test_real_wallets_no_flags(self):
        t = self.run_analyze([self.row(300, 900)])
        self.assertEqual(t["wallets"]["traders"], 300)
        self.assertNotIn("BOT_WALLETS", t["flags"])

    def test_bot_farm(self):
        t = self.run_analyze([self.row(20, 2000)])
        self.assertIn("BOT_WALLETS", t["flags"])

    def test_few_wallets_despite_volume(self):
        t = self.run_analyze([self.row(5, 40)])  # pair() has 20K vol1h
        self.assertNotIn("FEW_HOLDERS", t["flags"])
        orig = mc.pairs_for
        mc.pairs_for = lambda mints: [pair(vol1h=50_000)]
        try:
            t = mc.analyze([MINT], set(), wallets_src=FakeBitquery([self.row(5, 40)]))[0]
        finally:
            mc.pairs_for = orig
        self.assertIn("FEW_HOLDERS", t["flags"])

    def test_no_trades_means_zero_wallets(self):
        t = self.run_analyze([])
        self.assertEqual(t["wallets"]["traders"], 0)

    def test_batches_of_40(self):
        bq = FakeBitquery([])
        bq.wallets([f"m{i}" for i in range(95)])
        self.assertEqual([len(c["mints"]) for c in bq.calls], [40, 40, 15])

    def test_errors_do_not_break_scan(self):
        class Broken(mc.Bitquery):
            def post(self, v):
                raise RuntimeError("401")
        orig = mc.pairs_for
        mc.pairs_for = lambda mints: [pair()]
        try:
            t = mc.analyze([MINT], set(), wallets_src=Broken("t"))[0]
        finally:
            mc.pairs_for = orig
        self.assertNotIn("wallets", t)


def htx(ts, payer, to=None, frm=None, mint=MINT, sig="s", err=None):
    return {"timestamp": ts, "feePayer": payer, "signature": sig, "transactionError": err,
            "tokenTransfers": [{"mint": mint, "toUserAccount": to, "fromUserAccount": frm}]}


class FakeHeliusWallets(mc.HeliusWallets):
    def __init__(self, pages, max_pages=5):
        super().__init__("k", max_pages)
        self.pages, self.calls = pages, []

    def fetch(self, mint, before):
        self.calls.append(before)
        return self.pages[len(self.calls) - 1] if len(self.calls) <= len(self.pages) else []


class HeliusWalletTests(unittest.TestCase):
    NOW = 1_000_000

    def test_counts_buyers_sellers_and_stops_at_window(self):
        page = [htx(self.NOW - 60, "A", to="A"), htx(self.NOW - 120, "A", to="A"),
                htx(self.NOW - 180, "B", frm="B"), htx(self.NOW - 200, "C", err="fail", to="C"),
                htx(self.NOW - 240, "D", to="X", mint="OTHER"),
                htx(self.NOW - 4000, "E", to="E")]  # older than 1 h: stop here
        hw = FakeHeliusWallets([page])
        r = hw.count(MINT, now=self.NOW)
        self.assertEqual(r, {"traders": 2, "buyers": 1, "sellers": 1, "trades": 3, "capped": False})

    def test_pagination_and_cap(self):
        full = [htx(self.NOW - 10, f"w{i}", to=f"w{i}", sig=f"s{i}") for i in range(100)]
        hw = FakeHeliusWallets([full, full, full], max_pages=2)
        r = hw.count(MINT, now=self.NOW)
        self.assertTrue(r["capped"])
        self.assertEqual(hw.calls, [None, "s99"])
        self.assertEqual(r["traders"], 100)
        self.assertEqual(r["trades"], 200)

    def test_bot_farm_detected_from_helius(self):
        page = [htx(self.NOW - i, f"bot{i % 3}", to=f"bot{i % 3}", sig=f"s{i}") for i in range(100)]
        orig = mc.pairs_for
        mc.pairs_for = lambda mints: [pair()]

        class HW(FakeHeliusWallets):
            def count(s, mint, hours=1, now=None):
                return mc.HeliusWallets.count(s, mint, hours, now=self.NOW)
        try:
            t = mc.analyze([MINT], set(), wallets_src=HW([page, page, page], max_pages=3))[0]
        finally:
            mc.pairs_for = orig
        self.assertEqual(t["wallets"]["traders"], 3)
        self.assertIn("BOT_WALLETS", t["flags"])
        self.assertEqual(mc.wallets_col(t), "3+")


def rpc_tx(payer, pre, post, mint=MINT):
    bal = lambda amt: [{"mint": mint, "owner": payer, "uiTokenAmount": {"uiAmount": amt}}] if amt is not None else []
    return {"transaction": {"message": {"accountKeys": [{"pubkey": payer}, {"pubkey": "x"}]}},
            "meta": {"preTokenBalances": bal(pre), "postTokenBalances": bal(post)}}


class FakeRpcChain:
    def __init__(self, sigs, txs):
        self.sigs, self.txs = sigs, txs

    def rpc(self, method, params):
        if method == "getSignaturesForAddress":
            return self.sigs
        if method == "getTransaction":
            tx = self.txs[params[0]]
            if tx == "boom":
                raise RuntimeError("Transaction version (2) is not supported")
            return tx
        raise AssertionError(method)


class RpcWalletTests(unittest.TestCase):
    NOW = 1_000_000

    def make(self, txs, extra_sigs=()):
        sigs = [{"signature": k, "blockTime": self.NOW - 10 * i, "err": None} for i, k in enumerate(txs)]
        sigs += list(extra_sigs)
        rw = mc.RpcWallets(sample=60, pause=0)
        rw.chain = FakeRpcChain(sigs, txs)
        return rw.count(MINT, now=self.NOW)

    def test_buyers_sellers_and_skips(self):
        r = self.make({
            "a": rpc_tx("A", None, 100),     # buy (new token account)
            "b": rpc_tx("B", 50, 0),         # sell
            "c": rpc_tx("A", 100, 150),      # A buys again
            "d": rpc_tx("C", 10, 10),        # no change: arbitrage / not a trade
            "e": "boom",                     # unreadable: skipped, sample continues
        }, extra_sigs=[{"signature": "old", "blockTime": self.NOW - 7200, "err": None},
                       {"signature": "fail", "blockTime": self.NOW - 5, "err": {"x": 1}}])
        self.assertEqual((r["traders"], r["buyers"], r["sellers"], r["trades"]), (2, 1, 1, 3))
        self.assertEqual(r["tx_1h"], 5)
        self.assertTrue(r["sample"])

    def test_bot_farm_in_sample(self):
        txs = {f"s{i}": rpc_tx(f"bot{i % 3}", 0, 1) for i in range(50)}
        r = self.make(txs)
        t = {"wallets": r, "vol1h": 50_000}
        self.assertEqual(mc.wallet_flags(t), ["BOT_WALLETS"])

    def test_real_crowd_in_sample(self):
        txs = {f"s{i}": rpc_tx(f"w{i}", 0, 1) for i in range(50)}
        self.assertEqual(mc.wallet_flags({"wallets": self.make(txs), "vol1h": 50_000}), [])


class RpcUrlTests(unittest.TestCase):
    def test_priority(self):
        import os
        old = os.environ.pop("SOLANA_RPC_URL", None)
        try:
            self.assertEqual(mc.rpc_url(""), mc.PUBLIC_RPC)
            self.assertIn("helius", mc.rpc_url("k"))
            os.environ["SOLANA_RPC_URL"] = "https://my.rpc"
            self.assertEqual(mc.rpc_url("k"), "https://my.rpc")
        finally:
            os.environ.pop("SOLANA_RPC_URL", None)
            if old:
                os.environ["SOLANA_RPC_URL"] = old


class LaunchChain(mc.Chain):
    """First transactions of a token: slot 100 = creation slot."""
    def __init__(self, launch, dev_now, pages=1):
        self.launch_txs, self.dev_now, self.pages, self.page_calls = launch, dev_now, pages, 0

    def rpc(self, method, params):
        if method == "getSignaturesForAddress":
            self.page_calls += 1
            if self.page_calls < self.pages:
                return [{"signature": f"p{i}", "slot": 999, "err": None} for i in range(1000)]
            later = [{"signature": "late", "slot": 150, "err": None}]
            first = [{"signature": sig, "slot": slot, "err": None} for sig, slot, _, _ in self.launch_txs]
            return later + list(reversed(first))  # newest first, creation last
        if method == "getTransaction":
            sig = params[0]
            for s, slot, payer, delta in self.launch_txs:
                if s == sig:
                    return rpc_tx(payer, 0, delta) if delta else rpc_tx(payer, 0, 0)
            raise AssertionError(sig)
        if method == "getTokenAccountsByOwner":
            return {"value": [{"account": {"data": {"parsed": {"info": {"tokenAmount": {"uiAmount": self.dev_now}}}}}}]}
        raise AssertionError(method)


class BotTxTests(unittest.TestCase):
    def test_bot_tx(self):
        t = {"vol1h": 250_000, "wallets": {"traders": 2, "buyers": 0, "sellers": 2, "trades": 2,
                                           "sample": True, "tx_1h": 1000}}
        self.assertEqual(mc.wallet_flags(t), ["BOT_TX"])
        t["wallets"].update(traders=25, buyers=14, sellers=12, trades=30)
        self.assertEqual(mc.wallet_flags(t), [])
        t["wallets"].update(traders=2, trades=2, tx_1h=40)  # quiet token: small sample is normal
        self.assertEqual(mc.wallet_flags(t), [])


class ClusterTests(unittest.TestCase):
    """Wallets A1-A3 funded via hop wallet H (itself funded by boss B), C1/C2 by an exchange
    in one batch, D1 by the same exchange a day later, E1 on its own."""

    def make(self):
        funders = {"A1": "H", "A2": "H", "A3": "B", "C1": "EX", "C2": "EX", "D1": "EX", "E1": "Z", "H": "B"}
        times = {"C1": 1000, "C2": 1600, "D1": 90000}
        busy = {"EX", "OLD"}
        amounts = {"A1": 60, "A2": 40, "A3": 20, "C1": 30, "C2": 30, "D1": 50, "E1": 70, "OLD": 90}

        class Fake(mc.Clusters):
            def holders(self, mint):
                return sorted(amounts.items(), key=lambda x: -x[1]), 1000.0

            def fundings(self, addrs, page):
                return {a: (None, True, 0.0) if a in busy else (funders.get(a), False, times.get(a, 500.0))
                        for a in addrs}
        return Fake(mc.Chain())

    def test_clusters(self):
        flags, info = self.make().check(MINT)
        self.assertEqual(info["clusters"], [{"wallets": 3, "pct": 12.0}, {"wallets": 2, "pct": 6.0}])
        self.assertEqual(flags, ["CLUSTER"])  # 12 % >= 10 %
        self.assertEqual(info["cluster_checked"], 7)  # OLD (busy wallet) skipped

    def test_funder_of(self):
        tx = {"transaction": {"message": {"accountKeys": [{"pubkey": "PAYER"}], "instructions": [
            {"parsed": {"type": "transfer", "info": {"source": "BOSS", "destination": "W", "lamports": 1}}}]}},
              "meta": {"innerInstructions": []}}
        self.assertEqual(mc.Clusters.funder_of("W", tx), "BOSS")
        tx["transaction"]["message"]["instructions"] = []
        self.assertEqual(mc.Clusters.funder_of("W", tx), "PAYER")
        self.assertIsNone(mc.Clusters.funder_of("PAYER", tx))

    def test_batch_retries_rate_limited(self):
        calls = []

        def fake_get_json(url, data=None, timeout=25):
            req = json.loads(data)
            calls.append(len(req))
            # first round: every second call is rate-limited
            return [{"id": r["id"], "result": r["params"][0]} if len(calls) > 1 or r["id"] % 2 == 0
                    else {"id": r["id"], "error": {"code": 429}} for r in req]
        orig, mc.get_json = mc.get_json, fake_get_json
        orig_sleep, mc.time.sleep = mc.time.sleep, lambda s: None
        try:
            out = mc.Clusters(mc.Chain()).rpc_batch("x", [[k] for k in range(4)])
        finally:
            mc.get_json, mc.time.sleep = orig, orig_sleep
        self.assertEqual(out, [0, 1, 2, 3])
        self.assertEqual(calls, [4, 2])


class SimTests(unittest.TestCase):
    def test_fill_bars_fills_gaps_with_last_close(self):
        raw = [[1200, 2, 2, 2, 2, 1], [600, 1, 1.5, 0.9, 1.2, 1]]  # newest first, 900 s missing
        bars = mc.fill_bars(raw)
        self.assertEqual([b[0] for b in bars], [600, 900, 1200])
        self.assertEqual(bars[1], (900, 1.2, 1.2, 1.2, 1.2))

    def test_first_hit_is_conservative(self):
        bars = [(0, 1, 1.1, 0.95, 1.0), (300, 1, 2.5, 0.5, 1.0)]  # 2nd candle touches both
        self.assertEqual(mc.first_hit(1.0, bars, 0.7, 2.0), ("stop", 0.7))
        self.assertEqual(mc.first_hit(1.0, bars[:1], 0.7, 2.0), ("open", 1.0))
        self.assertEqual(mc.first_hit(1.0, [(0, 1, 2.1, 0.9, 2)], 0.7, 2.0), ("target", 2.0))

    def test_history_steady_rise_hits_target(self):
        bars = [(k * 300, 1.01 ** k, 1.01 ** k, 1.01 ** k, 1.01 ** k) for k in range(300)]
        r = mc.history_test(bars, 30, 100, horizon_h=12, every=1)  # +1 % per candle: 2x in 70 candles
        self.assertEqual((r["stop"], r["open"]), (0, 0))
        self.assertEqual(r["target"], r["n"])
        self.assertAlmostEqual(r["avg_ret"], 1.0)

    def test_monte_carlo_falling_coin_and_repeatable(self):
        bars = [(k * 300, 0.99 ** k, 0.99 ** k, 0.99 ** (k + 1), 0.99 ** (k + 1)) for k in range(200)]
        a = mc.monte_carlo(bars, 30, 100, horizon_h=12, paths=200)
        self.assertEqual((a["stop"], a["target"]), (200, 0))
        self.assertEqual(a, mc.monte_carlo(bars, 30, 100, horizon_h=12, paths=200))  # same seed

    def test_verdict(self):
        mk = lambda h, m: {"history": {"n": 10, "avg_ret": h}, "mc": {"paths": 10, "avg_ret": m}}
        self.assertEqual(mc.sim_verdict(mk(0.2, 0.3)), "eher günstig")
        self.assertEqual(mc.sim_verdict(mk(-0.2, 0.3)), "eher ungünstig")
        self.assertTrue(mc.sim_verdict(mk(-0.07, 0.19)).startswith("unklar"))
        self.assertEqual(mc.sim_verdict(mk(0.0, 0.05)), "etwa ausgeglichen (Münzwurf)")

    def test_too_little_data(self):
        orig = mc.gecko_bars
        mc.gecko_bars = lambda pool: [(k * 300, 1, 1, 1, 1) for k in range(20)]  # 1.7 h
        try:
            r = mc.simulate({"pairs": ["P"]})
        finally:
            mc.gecko_bars = orig
        self.assertIn("zu wenig Kursdaten", r["error"])
        self.assertIn("nicht möglich", mc.sim_text(r)[0])


class LaunchTests(unittest.TestCase):
    def test_bundle_and_dev_holding(self):
        c = LaunchChain([("create", 100, "DEV", 50_000_000), ("b1", 100, "X1", 10), ("b2", 100, "X2", 10),
                         ("b3", 100, "X3", 10), ("next", 101, "Y", 10)], dev_now=60_000_000)
        flags, info = c.launch(MINT, supply=1_000_000_000)
        self.assertEqual(info["creator"], "DEV")
        self.assertEqual(info["launch_buyers"], 3)  # Y bought in a later slot: not counted
        self.assertIn("BUNDLED", flags)
        self.assertEqual(info["dev_initial_pct"], 5.0)
        self.assertEqual(info["dev_pct"], 6.0)
        self.assertIn("DEV_HOLDS", flags)

    def test_clean_launch(self):
        c = LaunchChain([("create", 100, "DEV", 20_000_000), ("next", 102, "Y", 10)], dev_now=20_000_000)
        flags, info = c.launch(MINT, supply=1_000_000_000)
        self.assertEqual(flags, [])  # 2 % bought, 2 % still held: neither DEV_HOLDS nor DEV_EXITED
        self.assertEqual(info["dev_pct"], 2.0)

    def test_dev_exited_young_token(self):
        c = LaunchChain([("create", 100, "DEV", 17_500_000)], dev_now=0)
        flags, info = c.launch(MINT, supply=1_000_000_000, age_h=1.2)
        self.assertEqual(info["dev_initial_pct"], 1.75)
        self.assertIn("DEV_EXITED", flags)

    def test_dev_exit_on_old_token_is_normal(self):
        c = LaunchChain([("create", 100, "DEV", 17_500_000)], dev_now=0)
        self.assertNotIn("DEV_EXITED", c.launch(MINT, supply=1e9, age_h=500)[0])

    def test_tiny_dev_buy_sold_is_not_flagged(self):
        c = LaunchChain([("create", 100, "DEV", 1_000_000)], dev_now=0)  # 0.1 %
        self.assertNotIn("DEV_EXITED", c.launch(MINT, supply=1e9, age_h=1)[0])

    def test_snipers(self):
        c = LaunchChain([("create", 100, "DEV", 0), ("b1", 100, "X1", 10)], dev_now=0)
        self.assertEqual(c.launch(MINT, supply=1e9)[0], ["SNIPED"])

    def test_cto_exempts_dev_exited(self):
        class ExitChain:
            def check(self, t):
                return ["DEV_EXITED"], {"dev_pct": 0.0}
        orig = mc.pairs_for
        mc.pairs_for = lambda mints: [pair()]
        try:
            normal = mc.analyze([MINT], set(), ExitChain())[0]
            cto = mc.analyze([MINT], set(), ExitChain(), cto={MINT})[0]
        finally:
            mc.pairs_for = orig
        self.assertIn("DEV_EXITED", normal["flags"])
        self.assertNotIn("DEV_EXITED", cto["flags"])
        self.assertIn("CTO", cto["flags"])
        self.assertTrue(cto["dev_exited_cto"])
        self.assertEqual(cto["risk"], normal["risk"] - 20)

    def test_too_old_to_reach_launch(self):
        c = LaunchChain([("create", 100, "DEV", 0)], dev_now=0, pages=99)
        flags, info = c.launch(MINT, supply=1e9, max_pages=3)
        self.assertEqual(flags, [])
        self.assertIn("launch_error", info)


if __name__ == "__main__":
    unittest.main()
