"""
memecheck: quick risk check for Solana memecoins.

    python memecheck.py                  scan the current trends (GeckoTerminal + DexScreener)
    python memecheck.py <MINT> [...]     check one or more token addresses in detail
    python memecheck.py --watch 10       repeat the scan every 10 minutes
    python memecheck.py --json           machine-readable output

Free by default over the public Solana RPC. Optional: SOLANA_RPC_URL, HELIUS_KEY
(or helius_key in ../qlo/config.json) or BITQUERY_TOKEN for faster or fuller data.
Also checks token rights (mint, freeze authority), top-10 concentration and
real wallets behind recent trades.

This tool finds WARNING SIGNS. It cannot predict pumps. A token with no flags
can still go to zero. Not financial advice.

Python 3.9+, standard library only (also runs in Termux on Android).
It never needs a wallet, a private key or a seed phrase.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from collections import Counter
from pathlib import Path

GECKO_TRENDING = "https://api.geckoterminal.com/api/v2/networks/solana/trending_pools?page={page}&duration=1h"
DS_BOOSTS = "https://api.dexscreener.com/token-boosts/top/v1"
DS_TOKENS = "https://api.dexscreener.com/tokens/v1/solana/{mints}"
DS_PROFILES = "https://api.dexscreener.com/token-profiles/latest/v1"
DS_BOOSTS_LATEST = "https://api.dexscreener.com/token-boosts/latest/v1"
DS_CTO = "https://api.dexscreener.com/community-takeovers/latest/v1"
GECKO_NEW = "https://api.geckoterminal.com/api/v2/networks/solana/new_pools?page={page}"

# Not memecoins: SOL, USDC, USDT
SKIP = {
    "So11111111111111111111111111111111111111112",
    "EPjFWdd5AufLeSSo9xUiLM6aLqYvGzUzNq1XHVvbAn9b",
    "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY41NC8T8RSPwVyQ",
}
MINT_RE = re.compile(r"^[1-9A-HJ-NP-Za-km-z]{32,44}$")

# flag -> (risk points, short German text)
FLAGS = {
    "RUG":        (60, "Rugpull wahrscheinlich: Kurs eingebrochen oder Liquidität weg"),
    "MINT_AUTH":  (40, "Ersteller kann neue Tokens drucken (Mint Authority aktiv)"),
    "FREEZE":     (40, "Ersteller kann Wallets einfrieren (Freeze Authority aktiv)"),
    "WASH":       (30, "Volumen viel größer als die Marktkapitalisierung: Bot- bzw. Wash-Trading"),
    "BOTSPAM":    (30, "Tausende Mini-Trades: Bots pushen das Ranking"),
    "TOP10":      (25, "Top-10-Wallets halten einen großen Teil (ohne Pool)"),
    "THIN_LIQ":   (20, "Liquidität unter 5 % der Marktkapitalisierung: großer Abrutsch beim Verkauf"),
    "DUMPING":    (20, "Starker Abverkauf in den letzten Stunden"),
    "SELLERS":    (10, "Mehr Verkäufe als Käufe in der letzten Stunde"),
    "LATE":       (15, "Schon über 300 % in 24 h: der Pump ist vermutlich schon gelaufen"),
    "COPYCAT":    (15, "Mehrere Tokens mit gleichem Namen: Verwechslungsgefahr"),
    "NEW":        (10, "Jünger als 2 Stunden"),
    "BOOSTED":    (5,  "Bezahlte Werbung auf DexScreener"),
    "BORROWED_X": (10, "Profil verlinkt den Tweet eines fremden Accounts statt eines eigenen"),
    "BUNDLED":    (25, "Beim Start kauften 3+ Wallets im selben Block: gebündelter Start, typisch für Rugpulls"),
    "DEV_HOLDS":  (20, "Der Ersteller hält noch über 5 % aller Tokens und kann jederzeit verkaufen"),
    "SNIPED":     (5,  "1-2 Wallets kauften schon im Startblock mit (Sniper)"),
    "DEV_EXITED": (20, "Der Ersteller hat seine Start-Tokens schon fast komplett verkauft (junger Coin)"),
    "CTO":        (0,  "Community-Takeover: die Community führt den Coin, ein ausgestiegener Ersteller ist hier normal"),
    "CLUSTER":    (25, "Mehrere Top-Holder wurden von derselben Quelle finanziert und halten zusammen über 10 %"),
    "BOT_TX":     (10, "Volumen-Bots aktiv: viel Handel, aber kaum echte Wallets. Volumen und Käufe sagen wenig aus"),
    "BOT_WALLETS": (25, "Wenige Wallets machen sehr viele Trades: Bot-Farm statt echter Käufer"),
    "FEW_HOLDERS": (15, "Kaum echte Wallets handeln, trotz Volumen"),
    "NO_SOCIALS": (5,  "Keine Socials hinterlegt"),
    "TINY":       (10, "Fast kein Handel"),
    "CURVE":      (10, "Noch auf der Bonding-Curve (nicht graduiert), Liquidität unbekannt"),
}

# Bonding-curve launchpads: DexScreener reports no liquidity for these pools.
CURVE_DEXES = {"pumpfun", "meteoradbc", "moonit", "launchlab", "letsbonk", "boop"}


# ------------------------------------------------------------------ http

def get_json(url: str, data: bytes | None = None, timeout: float = 25):
    req = urllib.request.Request(url, data=data, headers={
        "Accept": "application/json", "Content-Type": "application/json",
        "User-Agent": "memecheck/1.0"})
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            if e.code == 429 and attempt < 2:  # rate limit: wait and retry
                time.sleep(3 * (attempt + 1))
                continue
            raise
    return None


# ------------------------------------------------------------------ sources

def trending_mints() -> list[str]:
    out = []
    for page in (1, 2):
        try:
            d = get_json(GECKO_TRENDING.format(page=page))
        except Exception as e:
            print(f"! GeckoTerminal nicht erreichbar: {e}", file=sys.stderr)
            break
        for p in d.get("data", []):
            tid = p["relationships"]["base_token"]["data"]["id"]
            out.append(tid.split("_", 1)[1])
    return out


def boosted_mints() -> list[str]:
    try:
        return [b["tokenAddress"] for b in get_json(DS_BOOSTS) if b.get("chainId") == "solana"]
    except Exception as e:
        print(f"! DexScreener-Boosts nicht erreichbar: {e}", file=sys.stderr)
        return []


def pairs_for(mints: list[str]) -> list[dict]:
    pairs = []
    for i in range(0, len(mints), 30):
        pairs += get_json(DS_TOKENS.format(mints=",".join(mints[i:i + 30]))) or []
    return pairs


# ------------------------------------------------------------------ analysis

def num(x) -> float:
    try:
        return float(x or 0)
    except (TypeError, ValueError):
        return 0.0


def summarize(mint: str, pairs: list[dict], now_ms: float | None = None) -> dict | None:
    """Merge all pools of one token: market data from the deepest pool, volume summed."""
    own = [p for p in pairs if p.get("baseToken", {}).get("address") == mint]
    if not own:
        return None
    now_ms = now_ms or time.time() * 1000
    main = max(own, key=lambda p: num((p.get("liquidity") or {}).get("usd")))
    tx = lambda p, k: (p.get("txns") or {}).get(k) or {}
    vol = lambda p, k: num((p.get("volume") or {}).get(k))
    pc = main.get("priceChange") or {}
    created = min((p.get("pairCreatedAt") or now_ms) for p in own)
    info = main.get("info") or {}
    return {
        "mint": mint,
        "symbol": main["baseToken"].get("symbol", "?"),
        "name": main["baseToken"].get("name", ""),
        "dex": main.get("dexId", ""),
        "url": main.get("url") or f"https://dexscreener.com/solana/{mint}",
        "pairs": [p.get("pairAddress") for p in own if p.get("pairAddress")],
        "age_h": max(0.0, (now_ms - created) / 3.6e6),
        "mcap": num(main.get("marketCap") or main.get("fdv")),
        "price": num(main.get("priceUsd")),
        "liq": sum(num((p.get("liquidity") or {}).get("usd")) for p in own),
        "vol1h": sum(vol(p, "h1") for p in own),
        "vol24": sum(vol(p, "h24") for p in own),
        "ch5m": num(pc.get("m5")), "ch1h": num(pc.get("h1")),
        "ch6h": num(pc.get("h6")), "ch24": num(pc.get("h24")),
        "buys1h": sum(num(tx(p, "h1").get("buys")) for p in own),
        "sells1h": sum(num(tx(p, "h1").get("sells")) for p in own),
        "buys24": sum(num(tx(p, "h24").get("buys")) for p in own),
        "sells24": sum(num(tx(p, "h24").get("sells")) for p in own),
        "socials": len(info.get("socials") or []) + len(info.get("websites") or []),
        "curve": all(p.get("dexId") in CURVE_DEXES for p in own),
    }


def established(t: dict) -> bool:
    """Older large tokens (RAY, JLP, wrapped coins ...): not the target of this tool."""
    return t["age_h"] > 90 * 24 and (t["mcap"] > 20e6 or t["liq"] > 1e6)


def market_flags(t: dict) -> list[str]:
    f = []
    mcap, liq = t["mcap"], t["liq"]
    tx1h = t["buys1h"] + t["sells1h"]
    if t["curve"]:
        f.append("CURVE")
    if t["ch1h"] <= -70 or t["ch6h"] <= -85 or (not t["curve"] and liq < 1000 and t["vol24"] > 10_000):
        f.append("RUG")
    if mcap > 0 and t["vol24"] / mcap > 20 and t["age_h"] < 72:
        f.append("WASH")
    if tx1h > 2000 and t["vol1h"] / tx1h < 5:
        f.append("BOTSPAM")
    if mcap > 0 and 0 < liq / mcap < 0.05 and not established(t):
        f.append("THIN_LIQ")
    if t["ch24"] > 300:
        f.append("LATE")
    if "RUG" not in f and (t["ch1h"] <= -20 or t["ch6h"] <= -40):
        f.append("DUMPING")
    if t["sells1h"] > 20 and t["sells1h"] > 1.3 * t["buys1h"]:
        f.append("SELLERS")
    if t["age_h"] < 2:
        f.append("NEW")
    if t["socials"] == 0:
        f.append("NO_SOCIALS")
    if t["vol24"] < 5_000:
        f.append("TINY")
    return f


def risk(flags: list[str]) -> int:
    return min(100, sum(FLAGS[f][0] for f in flags))


def verdict(score: int) -> str:
    if score >= 60:
        return "🔴 HOCH"
    if score >= 30:
        return "🟠 ERHÖHT"
    return "🟡 NORMAL"  # never green: memecoins are always risky


# ------------------------------------------------------------------ solana rpc (free by default)

PUBLIC_RPC = "https://api.mainnet-beta.solana.com"

def helius_key() -> str:
    key = os.environ.get("HELIUS_KEY", "")
    if key:
        return key
    cfg = Path(__file__).resolve().parent.parent / "qlo" / "config.json"
    if cfg.exists():
        try:
            k = json.loads(cfg.read_text()).get("helius_key", "")
            return "" if k.startswith("PUT_") else k
        except Exception:
            pass
    return ""


def rpc_url(key: str = "") -> str:
    """SOLANA_RPC_URL wins, then Helius with a key, else the free public endpoint."""
    url = os.environ.get("SOLANA_RPC_URL", "")
    if url:
        return url
    if key:
        return f"https://mainnet.helius-rpc.com/?api-key={key}"
    return PUBLIC_RPC


GECKO_TOKEN_INFO = "https://api.geckoterminal.com/api/v2/networks/solana/tokens/{mint}/info"


def gecko_holders(mint: str) -> dict | None:
    """Free holder count and top-10 share from GeckoTerminal (pool included)."""
    try:
        h = (((get_json(GECKO_TOKEN_INFO.format(mint=mint)) or {}).get("data") or {})
             .get("attributes") or {}).get("holders") or {}
        dist = h.get("distribution_percentage") or {}
        if not h.get("count") or dist.get("top_10") is None:
            return None
        return {"count": int(h["count"]), "top10": round(num(dist["top_10"]), 1),
                "top11_20": round(num(dist.get("11_20")), 1)}
    except Exception:
        return None


class Chain:
    def __init__(self, url: str = PUBLIC_RPC, clusters: bool = False):
        self.url = url
        self.clusters = clusters  # bubblemap-style funding check: about a minute per token

    def rpc(self, method, params):
        body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
        out = get_json(self.url, data=body)
        if "error" in out:
            raise RuntimeError(out["error"].get("message", "rpc error"))
        return out["result"]

    def check(self, t: dict) -> tuple[list[str], dict]:
        """Rights, launch (bundle/dev) and holder concentration."""
        flags, info = self._rights_and_holders(t)
        try:
            f, i = self.launch(t["mint"], info.get("supply", 0), age_h=t.get("age_h", 0))
            flags += f
            info.update(i)
        except Exception as e:
            info["launch_error"] = str(e)[:60]
        if getattr(self, "clusters", False):
            f, i = self.cluster_check(t)
            flags += f
            info.update(i)
        return flags, info

    def cluster_check(self, t: dict) -> tuple[list[str], dict]:
        try:
            return Clusters(self).check(t["mint"])
        except Exception as e:
            return [], {"cluster_error": str(e)[:60]}

    def _rights_and_holders(self, t: dict) -> tuple[list[str], dict]:
        """Rights and holder concentration. Pool accounts are excluded."""
        flags, info = [], {}
        mint_acc = self.rpc("getAccountInfo", [t["mint"], {"encoding": "jsonParsed"}])
        parsed = ((mint_acc or {}).get("value") or {}).get("data", {}).get("parsed", {}).get("info", {})
        if parsed.get("mintAuthority"):
            flags.append("MINT_AUTH")
        if parsed.get("freezeAuthority"):
            flags.append("FREEZE")
        supply = num(parsed.get("supply")) / (10 ** int(parsed.get("decimals", 0) or 0)) if parsed else 0
        info["supply"] = supply

        try:
            largest = self.rpc("getTokenLargestAccounts", [t["mint"]]).get("value", [])[:20]
        except Exception as e:
            # The public endpoint often rate-limits this call: rights are still checked.
            err = "Zugang limitiert" if "429" in str(e) or "Too many" in str(e) else str(e)[:60]
            g = gecko_holders(t["mint"])
            if not g:
                info["top10_error"] = err
                return flags, info
            info["holders"] = g["count"]
            info["top10_source"] = "GeckoTerminal"
            if t.get("curve"):
                # the bonding curve itself is one of the top 10 and holds an unknown share
                info["top10_raw_pct"] = g["top10"]
                return flags, info
            # GeckoTerminal counts the pool as a holder: half the liquidity is in tokens
            pool_pct = (t["liq"] / 2 / t["mcap"] * 100) if t.get("mcap") and t.get("liq") else 0
            top10 = max(0.0, g["top10"] - pool_pct)
            info["top10_pct"] = round(top10, 1)
            info["top10_raw_pct"] = g["top10"]
            if top10 > 30:
                flags.append("TOP10")
            return flags, info
        if largest and supply:
            accs = self.rpc("getMultipleAccounts",
                            [[a["address"] for a in largest], {"encoding": "jsonParsed"}]).get("value", [])
            pools = set(t.get("pairs", []))
            holders = []
            for a, acc in zip(largest, accs):
                owner = (((acc or {}).get("data") or {}).get("parsed") or {}).get("info", {}).get("owner")
                if owner in pools:
                    continue  # the liquidity pool is not a whale
                holders.append(num(a.get("uiAmount")))
            top10 = sum(holders[:10]) / supply * 100
            info["top10_pct"] = round(top10, 1)
            if top10 > 30:
                flags.append("TOP10")
        return flags, info

    def _payer_delta(self, signature: str, mint: str) -> tuple[str, float]:
        tx = self.rpc("getTransaction", [signature, {"encoding": "jsonParsed",
                                                     "maxSupportedTransactionVersion": 1}])
        if not tx:
            return "", 0.0
        keys = tx["transaction"]["message"]["accountKeys"]
        payer = keys[0]["pubkey"] if isinstance(keys[0], dict) else keys[0]
        meta = tx.get("meta") or {}

        def bal(rows):
            return sum(num((b.get("uiTokenAmount") or {}).get("uiAmount")) for b in rows or []
                       if b.get("mint") == mint and b.get("owner") == payer)
        return payer, bal(meta.get("postTokenBalances")) - bal(meta.get("preTokenBalances"))

    def launch(self, mint: str, supply: float, max_pages: int = 25,
               age_h: float = 0) -> tuple[list[str], dict]:
        """Bundle and dev check, the two checks every memecoin trading guide names.

        Pages back to the token's very first transactions. Wallets other than the
        creator that bought in the creation slot = bundle (3+) or snipers (1-2).
        The creator is the fee payer of the first transaction; how much does that
        wallet still hold?
        """
        flags, info = [], {}
        before, oldest = None, []
        for _ in range(max_pages):
            opts = {"limit": 1000}
            if before:
                opts["before"] = before
            res = self.rpc("getSignaturesForAddress", [mint, opts]) or []
            if not res:
                break
            oldest, before = res, res[-1]["signature"]
            if len(res) < 1000:
                break
        else:
            info["launch_error"] = "zu viele Transaktionen, Start nicht erreichbar"
            return flags, info
        if not oldest:
            return flags, info
        first = oldest[-1]
        slot = first.get("slot")
        launch_txs = [x for x in reversed(oldest) if x.get("slot") == slot and not x.get("err")][:25]
        creator, buyers, dev_initial = "", set(), 0.0
        for i, x in enumerate(launch_txs):
            payer, delta = self._payer_delta(x["signature"], mint)
            if i == 0:
                creator = payer
            if payer == creator:
                dev_initial += max(delta, 0)
            elif delta > 0:
                buyers.add(payer)
        info["creator"] = creator
        info["launch_buyers"] = len(buyers)
        if len(buyers) >= 3:
            flags.append("BUNDLED")
        elif buyers:
            flags.append("SNIPED")
        if creator and supply:
            accs = self.rpc("getTokenAccountsByOwner", [creator, {"mint": mint},
                                                        {"encoding": "jsonParsed"}]) or {}
            held = sum(num(((a.get("account") or {}).get("data") or {}).get("parsed", {})
                           .get("info", {}).get("tokenAmount", {}).get("uiAmount"))
                       for a in accs.get("value") or [])
            info["dev_pct"] = round(held / supply * 100, 2)
            info["dev_initial_pct"] = round(dev_initial / supply * 100, 2)
            if info["dev_pct"] > 5:
                flags.append("DEV_HOLDS")
            # Creator bought a real bag at launch and has already sold ~all of it,
            # within the first two days: often an abandoned or cash-out launch.
            if (age_h < 48 and info["dev_initial_pct"] >= 0.5
                    and info["dev_pct"] <= info["dev_initial_pct"] * 0.1):
                flags.append("DEV_EXITED")
        return flags, info


# ------------------------------------------------------------------ holder clusters (bubblemap-style)

SYSTEM_PROGRAM = "11111111111111111111111111111111"
TOKEN_PROGRAM = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"
TOKEN_2022 = "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb"


class Clusters:
    """Which top holders were funded by the same source? (like a bubblemap, free RPC only)

    For each of the largest wallets: who sent it its first SOL? Wallets whose funding goes back to
    the same small wallet (directly or through one hop) belong together. A busy funder (exchange,
    service) only links wallets that were funded within `batch_min` minutes of each other.
    """

    PAGE = 1000        # holders: up to 1000 transactions still counts as a fresh-ish wallet
    FUNDER_PAGE = 100  # funders with 100+ transactions are treated as services/exchanges

    def __init__(self, chain: "Chain", top: int = 25, batch_min: float = 30):
        self.chain, self.top, self.batch = chain, top, batch_min * 60

    def rpc(self, method, params, tries=5):
        for i in range(tries):
            try:
                time.sleep(0.12)
                return self.chain.rpc(method, params)
            except Exception as e:
                if ("429" in str(e) or "Too many" in str(e)) and i < tries - 1:
                    time.sleep(2 * (i + 1))
                    continue
                raise

    def holders(self, mint: str) -> tuple[list[tuple[str, float]], float]:
        """Wallet owners (no pools/curves) with their amount, largest first, and the supply."""
        acc = self.rpc("getAccountInfo", [mint, {"encoding": "jsonParsed"}])["value"]
        prog = acc["owner"]
        info = acc["data"]["parsed"]["info"]
        supply = num(info["supply"]) / 10 ** int(info.get("decimals", 0) or 0)
        flt = [{"memcmp": {"offset": 0, "bytes": mint}}]
        if prog == TOKEN_PROGRAM:
            flt.insert(0, {"dataSize": 165})
        res = self.rpc("getProgramAccounts", [prog, {"encoding": "jsonParsed", "filters": flt}])
        by: dict[str, float] = {}
        for a in res:
            i = a["account"]["data"]["parsed"]["info"]
            by[i["owner"]] = by.get(i["owner"], 0) + num(i["tokenAmount"].get("uiAmount"))
        top = sorted(by.items(), key=lambda x: -x[1])[:self.top + 5]
        owners = self.rpc("getMultipleAccounts", [[w for w, _ in top],
                                                  {"encoding": "base64", "dataSlice": {"offset": 0, "length": 0}}])
        # pools and bonding curves are owned by programs, people's wallets by the system program
        wallets = [(w, amt) for (w, amt), o in zip(top, owners["value"])
                   if amt > 0 and (o is None or o.get("owner") == SYSTEM_PROGRAM)]
        return wallets[:self.top], supply

    def rpc_batch(self, method: str, params: list, size: int = 10, tries: int = 6) -> list:
        """Many calls of one method in JSON-RPC batches; rate-limited ones are retried."""
        out: list = [None] * len(params)
        todo = list(range(len(params)))
        for attempt in range(tries):
            failed = []
            for i in range(0, len(todo), size):
                chunk = todo[i:i + size]
                body = json.dumps([{"jsonrpc": "2.0", "id": k, "method": method, "params": params[k]}
                                   for k in chunk]).encode()
                try:
                    res = get_json(self.chain.url, data=body)
                except Exception:
                    failed += chunk
                    continue
                res = res if isinstance(res, list) else []
                got = set()
                for r in res:
                    k = r.get("id")
                    if k in chunk and "result" in r:
                        out[k] = r["result"]
                        got.add(k)
                failed += [k for k in chunk if k not in got]
            if not failed:
                break
            todo = failed
            time.sleep(1.5 * (attempt + 1))
        return out

    @staticmethod
    def funder_of(addr: str, tx: dict | None) -> str | None:
        """Who sent `addr` SOL in this (its first) transaction."""
        if not tx:
            return None
        ins = list(tx["transaction"]["message"]["instructions"])
        for inner in (tx.get("meta") or {}).get("innerInstructions") or []:
            ins += inner.get("instructions") or []
        for x in ins:
            p = x.get("parsed")
            if not isinstance(p, dict):
                continue
            i = p.get("info") or {}
            if p.get("type") in ("transfer", "transferWithSeed", "createAccount", "createAccountWithSeed") \
                    and addr in (i.get("destination"), i.get("newAccount")):
                return i.get("source")
        keys = tx["transaction"]["message"]["accountKeys"]
        payer = keys[0]["pubkey"] if isinstance(keys[0], dict) else keys[0]
        return payer if payer != addr else None

    def fundings(self, addrs: list[str], page: int) -> dict[str, tuple[str | None, bool, float]]:
        """addr -> (first funder, busy/old, time of first transaction), all in batches."""
        sigs = self.rpc_batch("getSignaturesForAddress", [[a, {"limit": page}] for a in addrs])
        out, fresh = {}, []
        for a, ss in zip(addrs, sigs):
            if ss is None:
                continue  # could not be read
            if len(ss) >= page or not ss:
                out[a] = (None, bool(ss), 0.0)
            else:
                fresh.append((a, ss[-1]))
        txs = self.rpc_batch("getTransaction", [[f["signature"], {"encoding": "jsonParsed",
                                                               "maxSupportedTransactionVersion": 1}]
                                             for _, f in fresh])
        for (a, first), tx in zip(fresh, txs):
            out[a] = (self.funder_of(a, tx), False, float(first.get("blockTime") or 0))
        return out

    def check(self, mint: str) -> tuple[list[str], dict]:
        wallets, supply = self.holders(mint)
        amount = dict(wallets)
        first = self.fundings([w for w, _ in wallets], self.PAGE)
        funded = {w: (f, ts) for w, (f, busy, ts) in first.items() if not busy}
        funders = sorted({f for f, _ in funded.values() if f})
        # hop wallets used to hide a cluster have a handful of transactions
        second = self.fundings(funders, self.FUNDER_PAGE)
        busy_funder = {f: second.get(f, (None, True, 0))[1] for f in funders}
        hop = {f: (None if busy_funder[f] else second.get(f, (None,))[0]) for f in funders}

        parent: dict[str, str] = {}

        def find(x):
            parent.setdefault(x, x)
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x

        def union(a, b):
            parent[find(a)] = find(b)

        by_busy: dict[str, list[tuple[float, str]]] = {}
        for w, (f, ts) in funded.items():
            find(w)
            if not f:
                continue
            if busy_funder.get(f):
                by_busy.setdefault(f, []).append((ts, w))
                continue
            union(w, f)
            if hop.get(f):
                union(f, hop[f])
        for f, items in by_busy.items():  # exchange/service: only wallets funded in one batch
            items.sort()
            for (t1, w1), (t2, w2) in zip(items, items[1:]):
                if t1 and t2 and t2 - t1 <= self.batch:
                    union(w1, w2)

        groups: dict[str, list[str]] = {}
        for w in funded:
            groups.setdefault(find(w), []).append(w)
        clusters = sorted(({"wallets": len(ws), "pct": round(sum(amount[w] for w in ws) / supply * 100, 1)}
                           for ws in groups.values() if len(ws) >= 2), key=lambda c: -c["pct"])
        info = {"clusters": clusters, "cluster_checked": len(funded),
                "cluster_pct": clusters[0]["pct"] if clusters else 0.0}
        flags = ["CLUSTER"] if info["cluster_pct"] >= 10 else []
        return flags, info


# ------------------------------------------------------------------ trade simulator ("time machine")

GECKO_OHLCV = ("https://api.geckoterminal.com/api/v2/networks/solana/pools/{pool}/ohlcv/minute"
               "?aggregate=5&limit=1000&currency=usd")
BAR = 300  # seconds per candle


def gecko_bars(pool: str) -> list[tuple[int, float, float, float, float]]:
    """5-minute candles (ts, open, high, low, close), oldest first, on a gapless grid.

    GeckoTerminal leaves out candles without trades: those are filled with the last close.
    """
    d = get_json(GECKO_OHLCV.format(pool=pool)) or {}
    raw = (((d.get("data") or {}).get("attributes") or {}).get("ohlcv_list")) or []
    return fill_bars(raw)


def fill_bars(raw: list) -> list[tuple[int, float, float, float, float]]:
    rows = sorted((int(r[0]), float(r[1]), float(r[2]), float(r[3]), float(r[4])) for r in raw if r[4])
    out: list[tuple[int, float, float, float, float]] = []
    for r in rows:
        while out and r[0] - out[-1][0] > BAR:
            c = out[-1][4]
            out.append((out[-1][0] + BAR, c, c, c, c))
        out.append(r)
    return out


def first_hit(entry: float, bars, stop_px: float, target_px: float) -> tuple[str, float]:
    """Walk candles after the entry: ('target'|'stop'|'open', exit price or last close).

    If one candle touches both, the stop counts (conservative: we cannot see the order inside it).
    """
    last = entry
    for _, _, h, l, c in bars:
        if l <= stop_px:
            return "stop", stop_px
        if h >= target_px:
            return "target", target_px
        last = c
    return "open", last


def history_test(bars, stop_pct: float, target_pct: float, horizon_h: float, every: int = 3) -> dict:
    """Every past candle as an entry (every `every`-th): which came first within the horizon?"""
    n = int(horizon_h * 3600 / BAR)
    res = {"target": 0, "stop": 0, "open": 0}
    rets = []
    for i in range(0, len(bars) - n, every):
        entry = bars[i][4]
        kind, px = first_hit(entry, bars[i + 1:i + 1 + n], entry * (1 - stop_pct / 100),
                             entry * (1 + target_pct / 100))
        res[kind] += 1
        rets.append(px / entry - 1)
    res["n"] = sum(res[k] for k in ("target", "stop", "open"))
    res["avg_ret"] = sum(rets) / len(rets) if rets else 0.0
    return res


def monte_carlo(bars, stop_pct: float, target_pct: float, horizon_h: float, paths: int = 5000,
                seed: int = 19, block: int = 6) -> dict:
    """Replay the next hours many times from the coin's own candles (blocks of `block` candles,
    so streaks stay together). Each candle is moved as ratios to its previous close."""
    import random
    steps = []
    for (_, _, _, _, pc), (_, o, h, l, c) in zip(bars, bars[1:]):
        if pc > 0:
            steps.append((h / pc, l / pc, c / pc))
    n = int(horizon_h * 3600 / BAR)
    res = {"target": 0, "stop": 0, "open": 0, "paths": paths, "seed": seed}
    if len(steps) < block * 4:
        return {**res, "paths": 0}
    rng = random.Random(seed)
    finals = []
    for _ in range(paths):
        price, kind = 1.0, "open"
        k = 0
        while k < n and kind == "open":
            start = rng.randrange(0, len(steps) - block)
            for h, l, c in steps[start:start + block]:
                if price * l <= 1 - stop_pct / 100:
                    kind, price = "stop", 1 - stop_pct / 100
                    break
                if price * h >= 1 + target_pct / 100:
                    kind, price = "target", 1 + target_pct / 100
                    break
                price *= c
                k += 1
                if k >= n:
                    break
        res[kind] += 1
        finals.append(price - 1)
    finals.sort()
    res["median_ret"] = finals[len(finals) // 2]
    res["avg_ret"] = sum(finals) / len(finals)
    return res


def simulate(t: dict, stop_pct: float = 30, target_pct: float = 100, horizon_h: float = 24) -> dict:
    pool = (t.get("pairs") or [None])[0]
    if not pool:
        return {"error": "kein Pool gefunden"}
    bars = gecko_bars(pool)
    hours = len(bars) * BAR / 3600
    out = {"stop": stop_pct, "target": target_pct, "horizon": horizon_h, "data_h": round(hours, 1)}
    if hours < 6:
        return {**out, "error": f"zu wenig Kursdaten ({hours:.1f} h)"}
    h = min(horizon_h, hours / 3)  # leave enough history to test against
    out["horizon"] = round(h, 1)
    out["history"] = history_test(bars, stop_pct, target_pct, h)
    out["mc"] = monte_carlo(bars, stop_pct, target_pct, h)
    return out


def sim_verdict(r: dict) -> str:
    """Conservative: favourable only if the real past AND the simulation both say so."""
    evs = [x["avg_ret"] for x in (r.get("history") or {}, r.get("mc") or {})
           if x.get("n") or x.get("paths")]
    if not evs:
        return "keine Aussage möglich"
    if min(evs) > 0.10:
        return "eher günstig"
    if min(evs) < -0.10:
        return "eher ungünstig"
    if max(evs) - min(evs) > 0.20:
        return "unklar: Vergangenheit und Simulation widersprechen sich"
    return "etwa ausgeglichen (Münzwurf)"


def sim_text(r: dict) -> list[str]:
    if r.get("error"):
        return [f"Chancen-Check: nicht möglich ({r['error']})"]
    hs, mc_ = r["history"], r["mc"]
    lines = [f"Chancen-Check: Kauf jetzt, Stop -{r['stop']:g} %, Ziel +{r['target']:g} %, "
             f"Zeitraum {r['horizon']:g} h (Kursdaten: {r['data_h']:g} h)"]
    if hs["n"]:
        lines.append(f"  Vergangenheit ({hs['n']} Einstiege): Ziel zuerst {hs['target'] / hs['n']:.0%}, "
                     f"Stop zuerst {hs['stop'] / hs['n']:.0%}, weder noch {hs['open'] / hs['n']:.0%} "
                     f"| Ø Ergebnis {hs['avg_ret']:+.0%}")
    if mc_.get("paths"):
        p = mc_["paths"]
        lines.append(f"  {p} Simulationen: Ziel zuerst {mc_['target'] / p:.0%}, Stop zuerst {mc_['stop'] / p:.0%}, "
                     f"weder noch {mc_['open'] / p:.0%} | Ø Ergebnis {mc_['avg_ret']:+.0%}, "
                     f"Median {mc_['median_ret']:+.0%}")
    lines.append(f"  Einschätzung: {sim_verdict(r)}. Statistik aus den letzten Tagen, keine Vorhersage.")
    return lines


# ------------------------------------------------------------------ main flows

# ------------------------------------------------------------------ bitquery (optional)

BITQUERY_URL = os.environ.get("BITQUERY_URL", "https://streaming.bitquery.io/eap")
BITQUERY_QUERY = """query ($mints: [String!], $since: DateTime) {
  Solana {
    DEXTradeByTokens(
      where: {Trade: {Currency: {MintAddress: {in: $mints}}}, Block: {Time: {since: $since}},
              Transaction: {Result: {Success: true}}}
    ) {
      Trade { Currency { MintAddress } }
      traders: uniq(of: Trade_Account_Owner)
      buyers: uniq(of: Trade_Account_Owner, if: {Trade: {Side: {Type: {is: buy}}}})
      sellers: uniq(of: Trade_Account_Owner, if: {Trade: {Side: {Type: {is: sell}}}})
      trades: count
    }
  }
}"""


class Bitquery:
    """Counts real wallets (unique owners) per token, instead of raw transactions."""

    def __init__(self, token: str, url: str = BITQUERY_URL):
        self.token, self.url = token, url

    def post(self, variables: dict) -> dict:
        body = json.dumps({"query": BITQUERY_QUERY, "variables": variables}).encode()
        req = urllib.request.Request(self.url, data=body, headers={
            "Content-Type": "application/json", "Authorization": f"Bearer {self.token}",
            "User-Agent": "memecheck/1.0"})
        with urllib.request.urlopen(req, timeout=60) as r:
            out = json.loads(r.read())
        if out.get("errors"):
            raise RuntimeError(str(out["errors"][0].get("message", "bitquery error"))[:120])
        return out

    def wallets(self, mints: list[str], hours: float = 1) -> dict[str, dict]:
        since = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - hours * 3600))
        result: dict[str, dict] = {}
        for i in range(0, len(mints), 40):
            data = self.post({"mints": mints[i:i + 40], "since": since})
            for row in (data.get("data") or {}).get("Solana", {}).get("DEXTradeByTokens") or []:
                mint = row["Trade"]["Currency"]["MintAddress"]
                result[mint] = {k: int(num(row.get(k))) for k in ("traders", "buyers", "sellers", "trades")}
        return result


class RpcWallets:
    """Free wallet count over any Solana RPC (default: the public endpoint).

    Without an indexer we cannot read every trade, so this takes a SAMPLE: the
    most recent successful transactions of the token, and looks at who paid for
    each (the fee payer) and whether that wallet's token balance went up (buyer)
    or down (seller). Few distinct wallets in many recent trades = bots.
    """

    def __init__(self, url: str = PUBLIC_RPC, sample: int = 60, pause: float = 0.12):
        self.chain, self.sample, self.pause = Chain(url), sample, pause

    def count(self, mint: str, hours: float = 1, now: float | None = None) -> dict:
        cutoff = (now or time.time()) - hours * 3600
        sigs = self.chain.rpc("getSignaturesForAddress", [mint, {"limit": 1000}]) or []
        recent = [x for x in sigs if not x.get("err") and (x.get("blockTime") or 0) >= cutoff]
        traders, buyers, sellers, trades, oldest = set(), set(), set(), 0, None
        for x in recent[:self.sample]:
            try:
                tx = self.chain.rpc("getTransaction", [x["signature"], {
                    "encoding": "jsonParsed", "maxSupportedTransactionVersion": 1}])
            except Exception:
                tx = None  # skip a single unreadable transaction, keep the sample going
            time.sleep(self.pause)  # stay under the public rate limit
            if not tx:
                continue
            keys = tx["transaction"]["message"]["accountKeys"]
            payer = keys[0]["pubkey"] if isinstance(keys[0], dict) else keys[0]
            meta = tx.get("meta") or {}

            def bal(rows):
                return sum(num((b.get("uiTokenAmount") or {}).get("uiAmount")) for b in rows or []
                           if b.get("mint") == mint and b.get("owner") == payer)
            delta = bal(meta.get("postTokenBalances")) - bal(meta.get("preTokenBalances"))
            if delta == 0:
                continue  # not a trade of this wallet
            trades += 1
            traders.add(payer)
            (buyers if delta > 0 else sellers).add(payer)
            oldest = x.get("blockTime") or oldest
        newest = recent[0].get("blockTime") if recent else None
        return {"traders": len(traders), "buyers": len(buyers), "sellers": len(sellers),
                "trades": trades, "sample": True, "tx_1h": len(recent), "tx_1h_capped": len(sigs) >= 1000
                and len(recent) == len(sigs),
                "sample_min": round((newest - oldest) / 60, 1) if newest and oldest else 0}

    def wallets(self, mints: list[str], hours: float = 1) -> dict[str, dict]:
        out = {}
        for m in mints:
            try:
                out[m] = self.count(m, hours)
            except Exception as e:
                print(f"! Wallet-Stichprobe {m[:8]}...: {str(e)[:60]}", file=sys.stderr)
        return out


def wallet_flags(t: dict) -> list[str]:
    w = t.get("wallets")
    if not w:
        return []
    f = []
    if w.get("sample"):
        # Sample of recent trades: under 15 % distinct wallets = the same few wallets trade over and over.
        if w["trades"] >= 40 and w["traders"] / w["trades"] < 0.15:
            f.append("BOT_WALLETS")
        # Busy token, but almost none of the sampled transactions is a plain wallet buy/sell:
        # the volume runs through bots/routers (arbitrage, volume bots), not people.
        if w.get("tx_1h", 0) >= 300 and w["trades"] < 10:
            f.append("BOT_TX")
        return f
    if w["trades"] >= 200 and w["trades"] / max(w["traders"], 1) > 15:
        f.append("BOT_WALLETS")
    if t["vol1h"] > 20_000 and w["traders"] < 15:
        f.append("FEW_HOLDERS")
    return f


def bitquery_client() -> Bitquery | None:
    tok = os.environ.get("BITQUERY_TOKEN", "")
    return Bitquery(tok) if tok else None


HELIUS_TX_URL = "https://api.helius.xyz/v0/addresses/{addr}/transactions?api-key={key}&limit=100"


class HeliusWallets:
    """Counts real wallets per token from Helius' parsed transactions of the last hour.

    Pages back through the token's transactions (100 per call) until the window is
    covered or max_pages is reached. If the cap is hit, the counts are a lower
    bound ("capped"). Buyer = wallet that received the token, seller = sent it.
    """

    def __init__(self, key: str, max_pages: int = 5):
        self.key, self.max_pages = key, max_pages

    def fetch(self, mint: str, before: str | None) -> list[dict]:
        url = HELIUS_TX_URL.format(addr=mint, key=self.key)
        if before:
            url += f"&before={before}"
        return get_json(url) or []

    def count(self, mint: str, hours: float = 1, now: float | None = None) -> dict:
        cutoff = (now or time.time()) - hours * 3600
        traders, buyers, sellers = set(), set(), set()
        trades, before, capped = 0, None, False
        for page in range(self.max_pages):
            txs = self.fetch(mint, before)
            if not txs:
                break
            for tx in txs:
                if (tx.get("timestamp") or 0) < cutoff:
                    return self._result(traders, buyers, sellers, trades, False)
                if tx.get("transactionError"):
                    continue
                payer = tx.get("feePayer")
                moves = [x for x in tx.get("tokenTransfers") or [] if x.get("mint") == mint]
                if not payer or not moves:
                    continue
                trades += 1
                traders.add(payer)
                if any(x.get("toUserAccount") == payer for x in moves):
                    buyers.add(payer)
                if any(x.get("fromUserAccount") == payer for x in moves):
                    sellers.add(payer)
            before = txs[-1].get("signature")
            if len(txs) < 100 or not before:
                break
        else:
            capped = True
        return self._result(traders, buyers, sellers, trades, capped)

    @staticmethod
    def _result(traders, buyers, sellers, trades, capped) -> dict:
        return {"traders": len(traders), "buyers": len(buyers), "sellers": len(sellers),
                "trades": trades, "capped": capped}

    def wallets(self, mints: list[str], hours: float = 1) -> dict[str, dict]:
        out = {}
        for m in mints:
            try:
                out[m] = self.count(m, hours)
            except Exception as e:
                print(f"! Helius-Wallets {m[:8]}...: {type(e).__name__}", file=sys.stderr)
        return out


def cto_mints() -> set[str]:
    """Solana mints with a DexScreener community takeover."""
    try:
        return {c["tokenAddress"] for c in get_json(DS_CTO) or []
                if c.get("chainId") == "solana" and c.get("tokenAddress")}
    except Exception as e:
        print(f"! Community-Takeovers nicht erreichbar: {e}", file=sys.stderr)
        return set()


def analyze(mints: list[str], boosted: set[str], chain: Chain | None = None,
            wallets_src=None, cto: set[str] | None = None) -> list[dict]:
    cto = cto or set()
    mints = [m for m in dict.fromkeys(mints) if m not in SKIP]
    pairs = pairs_for(mints)
    out = []
    for m in mints:
        t = summarize(m, pairs)
        if not t:
            continue
        t["flags"] = market_flags(t)
        if m in boosted:
            t["flags"].append("BOOSTED")
        if m in cto:
            t["cto"] = True
            t["flags"].append("CTO")
        out.append(t)
    if wallets_src and out:
        try:
            w = wallets_src.wallets([t["mint"] for t in out])
            for t in out:
                if isinstance(wallets_src, Bitquery):
                    # no row = no successful trade in the last hour
                    t["wallets"] = w.get(t["mint"], {"traders": 0, "buyers": 0, "sellers": 0, "trades": 0})
                elif t["mint"] in w:
                    t["wallets"] = w[t["mint"]]
                else:
                    continue
                t["flags"] += wallet_flags(t)
        except Exception as e:
            print(f"! Wallet-Zählung fehlgeschlagen: {str(e)[:120]}", file=sys.stderr)
    names = Counter(t["symbol"].lower() for t in out)
    for t in out:
        if names[t["symbol"].lower()] > 1:
            t["flags"].append("COPYCAT")
        if chain:
            try:
                f, info = chain.check(t)
                if t.get("cto") and "DEV_EXITED" in f:
                    # Community took over: the original dev leaving is expected.
                    f = [x for x in f if x != "DEV_EXITED"]
                    info["dev_exited_cto"] = True
                t["flags"] += f
                t.update(info)
            except Exception as e:
                t["chain_error"] = str(e)[:80]
        t["risk"] = risk(t["flags"])
    return out


def money(x: float) -> str:
    if x >= 1e9:
        return f"{x / 1e9:.1f}B"
    if x >= 1e6:
        return f"{x / 1e6:.1f}M"
    if x >= 1e3:
        return f"{x / 1e3:.0f}K"
    return f"{x:.0f}"


def age(h: float) -> str:
    return f"{h:.1f}h" if h < 48 else f"{h / 24:.0f}d"


def wallets_col(t: dict) -> str:
    w = t.get("wallets")
    return f"{w['traders']}{'+' if w.get('capped') else ''}" if w else "-"


def print_table(rows: list[dict]) -> None:
    rows = sorted(rows, key=lambda t: (t["risk"], -t["vol1h"]))
    print(f"\n{'Token':<11}{'Alter':>6}{'MCap':>8}{'Liq':>7}{'Vol1h':>7}{'Wall1h':>7}{'1h%':>7}{'24h%':>8}  Risiko      Flags")
    print("-" * 107)
    for t in rows:
        print(f"{t['symbol'][:10]:<11}{age(t['age_h']):>6}{money(t['mcap']):>8}{money(t['liq']):>7}"
              f"{money(t['vol1h']):>7}{wallets_col(t):>7}{t['ch1h']:>7.0f}{t['ch24']:>8.0f}  {verdict(t['risk']):<11} "
              f"{','.join(t['flags']) or '-'}")
    clean = momentum_candidates(rows)
    print("\nMomentum mit wenigen Warnsignalen (keine Empfehlung, nur ein Startpunkt für eigene Recherche):")
    for t in clean[:5] or []:
        print(f"  {t['symbol']:<10} {t['url']}")
    if not clean:
        print("  keiner")
    print("\nFlags:  " + "  ".join(f"{k}" for k in FLAGS) + "   (Details: python memecheck.py <MINT>)")


def print_detail(t: dict) -> None:
    print(f"\n{'=' * 70}\n{t['symbol']}  {t['name']}\n{t['mint']}\n{t['url']}\n{'=' * 70}")
    print(f"Alter {age(t['age_h'])} | MCap {money(t['mcap'])}$ | Liquidität {money(t['liq'])}$ | DEX {t['dex']}")
    print(f"Volumen 1h {money(t['vol1h'])}$ / 24h {money(t['vol24'])}$")
    print(f"Kurs 5m {t['ch5m']:+.0f}% | 1h {t['ch1h']:+.0f}% | 6h {t['ch6h']:+.0f}% | 24h {t['ch24']:+.0f}%")
    print(f"Käufe/Verkäufe 1h {t['buys1h']:.0f}/{t['sells1h']:.0f} | 24h {t['buys24']:.0f}/{t['sells24']:.0f}")
    if "wallets" in t:
        w = t["wallets"]
        per = w["trades"] / max(w["traders"], 1)
        if w.get("sample"):
            more = "1000+" if w.get("tx_1h_capped") else str(w["tx_1h"])
            print(f"Wallets (Stichprobe der letzten {w['trades']} Trades, {w['sample_min']} Min.): "
                  f"{w['traders']} verschiedene ({w['buyers']} Käufer, {w['sellers']} Verkäufer) = "
                  f"{per:.1f} Trades pro Wallet | Transaktionen in 1h: {more}")
        else:
            src = "Helius, Untergrenze" if w.get("capped") else ("Helius" if "capped" in w else "Bitquery")
            print(f"Echte Wallets 1h ({src}): {w['traders']} ({w['buyers']} Käufer, {w['sellers']} Verkäufer), "
                  f"{w['trades']} Trades = {per:.1f} Trades pro Wallet")
    if "holders" in t:
        print(f"Holder: {t['holders']}")
    if "top10_pct" in t:
        src = f", geschätzt aus {t['top10_source']} ({t['top10_raw_pct']} % mit Pool)" if t.get("top10_source") else ""
        print(f"Top-10-Holder (ohne Pool): {t['top10_pct']}%{src}")
    elif "top10_raw_pct" in t:
        print(f"Top-10-Holder: {t['top10_raw_pct']}% inkl. Bonding-Curve (Anteil der Curve unbekannt)")
    if "creator" in t:
        dev = (f"hält jetzt {t['dev_pct']} % (beim Start gekauft: {t['dev_initial_pct']} %)"
               if "dev_pct" in t else "Bestand unbekannt")
        print(f"Start: {t['launch_buyers']} fremde Wallet(s) im Startblock | Ersteller {t['creator'][:6]}… {dev}")
        if t.get("dev_exited_cto"):
            print("       Ersteller ist ausgestiegen, aber der Coin ist ein Community-Takeover: kein DEV_EXITED.")
    elif "launch_error" in t:
        print(f"Start-Check: nicht möglich ({t['launch_error']})")
    if "clusters" in t:
        cl = t["clusters"]
        if cl:
            parts = ", ".join(f"{c['wallets']} Wallets = {c['pct']} %" for c in cl[:3])
            print(f"Cluster (gleiche Geldquelle, Top {t['cluster_checked']} geprüft): {parts}")
        else:
            print(f"Cluster: keine gefunden (Top {t['cluster_checked']} Holder geprüft)")
    elif "cluster_error" in t:
        print(f"Cluster-Check: nicht möglich ({t['cluster_error']})")
    if "top10_error" in t:
        print(f"Top-10-Holder: nicht verfügbar ({t['top10_error']}). Prüfe die Holder auf quantumorb.app.")
    if "chain_error" in t:
        print(f"Holder-Check fehlgeschlagen: {t['chain_error']}")
    if t.get("sim"):
        print("\n" + "\n".join(sim_text(t["sim"])))
    print(f"\nRisiko: {verdict(t['risk'])} ({t['risk']}/100)")
    for f in t["flags"]:
        print(f"  ⚠ {f}: {FLAGS[f][1]}")
    if not t["flags"]:
        print("  Keine Warnsignale gefunden. Das heißt NICHT, dass der Token sicher ist.")
    print("\nSelbst nachschauen (mit --open im Browser):")
    for label, url in research_links(t):
        print(f"  {label:<22} {url}")


# ------------------------------------------------------------------ --open: research in the browser

def momentum_candidates(rows: list[dict]) -> list[dict]:
    return [t for t in sorted(rows, key=lambda t: (t["risk"], -t["vol1h"]))
            if t["risk"] < 30 and t["vol1h"] > 10_000 and t["ch1h"] > 0 and not established(t)]


def promoted_candidates(rows: list[dict]) -> list[dict]:
    calm = [t for t in rows if t["risk"] < 30 and (t.get("profile") or t.get("boost") or t.get("cto"))
            and not {"RUG", "DUMPING"} & set(t["flags"])]
    return sorted(calm, key=lambda t: -t["vol24"])


def research_links(t: dict) -> list[tuple[str, str]]:
    """Pages where people talk about the coin. Read them yourself, logged in as you."""
    q = urllib.parse.quote
    links = []
    if t["mint"].endswith("pump"):
        links.append(("Pump.fun (Kommentare)", f"https://pump.fun/coin/{t['mint']}"))
    links.append(("X: Contract-Adresse", f"https://x.com/search?q={q(t['mint'])}&f=live"))
    sym = re.sub(r"[^0-9A-Za-z_]", "", t.get("symbol", ""))
    if sym:
        links.append((f"X: ${sym}", f"https://x.com/search?q={q('$' + sym)}&f=live"))
    links.append(("DexScreener (Chart)", t["url"]))
    return links


def open_url(url: str) -> bool:
    if shutil.which("termux-open-url"):  # Android / Termux
        return subprocess.run(["termux-open-url", url], check=False).returncode == 0
    return webbrowser.open_new_tab(url)


def open_research(targets: list[dict], opened: set[str]) -> None:
    """Open the research pages for coins not opened yet in this run."""
    todo = [t for t in targets if t["mint"] not in opened]
    if not todo:
        print("\n(--open: keine neuen Coins zum Öffnen)")
        return
    print(f"\nÖffne Recherche-Seiten für {len(todo)} Coin(s) im Browser ...")
    for t in todo:
        opened.add(t["mint"])
        for label, url in research_links(t):
            if not open_url(url):
                print(f"  ! Browser nicht erreichbar, Link selbst öffnen: {url}")
            time.sleep(0.4)
        print(f"  {t['symbol']}: {', '.join(label for label, _ in research_links(t))}")


# ------------------------------------------------------------------ --new: promotion

X_STATUS = re.compile(r"(?:x|twitter)\.com/([A-Za-z0-9_]{1,15})/status/", re.I)
X_COMMUNITY = re.compile(r"(?:x|twitter)\.com/i/communities/", re.I)
X_ACCOUNT = re.compile(r"(?:x|twitter)\.com/([A-Za-z0-9_]{1,15})/?(?:\?.*)?$", re.I)


def classify_x(links: list[dict]) -> tuple[str, str]:
    """Where does the project's X link lead? -> (kind, text)."""
    for l in links or []:
        url = str(l.get("url") or "")
        if l.get("type") != "twitter" and "x.com" not in url and "twitter.com" not in url:
            continue
        if X_COMMUNITY.search(url):
            return "community", "X-Community"
        m = X_STATUS.search(url)
        if m:
            return "tweet", f"Tweet von @{m.group(1)}"
        m = X_ACCOUNT.search(url)
        if m:
            return "account", f"@{m.group(1)}"
        return "other", "X-Link"
    return "none", "-"


def fetch_promotions() -> dict[str, dict]:
    """New pools + everything somebody paid for or took over, per mint."""
    promo: dict[str, dict] = {}

    def entry(m: str) -> dict:
        return promo.setdefault(m, {"profile": False, "boost": 0, "cto": False,
                                    "new_pool": False, "links": []})

    def safe(url, what):
        try:
            return get_json(url) or []
        except Exception as e:
            print(f"! {what} nicht erreichbar: {e}", file=sys.stderr)
            return []

    for p in safe(DS_PROFILES, "DexScreener-Profile"):
        if p.get("chainId") == "solana":
            e = entry(p["tokenAddress"])
            e["profile"] = True
            e["links"] = p.get("links") or e["links"]
    for url in (DS_BOOSTS_LATEST, DS_BOOSTS):
        for b in safe(url, "DexScreener-Boosts"):
            if b.get("chainId") == "solana":
                e = entry(b["tokenAddress"])
                e["boost"] = max(e["boost"], int(num(b.get("totalAmount") or b.get("amount"))))
                e["links"] = e["links"] or b.get("links") or []
    for c in safe(DS_CTO, "Community-Takeovers"):
        if c.get("chainId") == "solana":
            e = entry(c["tokenAddress"])
            e["cto"] = True
            e["links"] = e["links"] or c.get("links") or []
    for page in (1, 2, 3):
        d = safe(GECKO_NEW.format(page=page), "GeckoTerminal-Neue-Pools")
        for p in (d.get("data", []) if isinstance(d, dict) else []):
            entry(p["relationships"]["base_token"]["data"]["id"].split("_", 1)[1])["new_pool"] = True
    return promo


def analyze_new(promo: dict[str, dict], min_vol24: float = 3000, wallets_src=None) -> list[dict]:
    boosted = {m for m, e in promo.items() if e["boost"]}
    rows = []
    cto = {m for m, e in promo.items() if e["cto"]}
    for t in analyze(list(promo), boosted, wallets_src=wallets_src, cto=cto):
        if established(t) or t["vol24"] < min_vol24:
            continue
        e = promo[t["mint"]]
        kind, text = classify_x(e["links"])
        t.update(profile=e["profile"], boost=e["boost"], cto=e["cto"], new_pool=e["new_pool"],
                 x_kind=kind, x_text=text,
                 telegram=any(l.get("type") == "telegram" for l in e["links"]))
        if kind == "tweet" and not e["cto"]:
            t["flags"].append("BORROWED_X")
        t["risk"] = risk(t["flags"])
        rows.append(t)
    return rows


def promo_text(t: dict) -> str:
    parts = []
    if t["profile"]:
        parts.append("Profil")
    if t["boost"]:
        parts.append(f"Boost {t['boost']}")
    if t["cto"]:
        parts.append("CTO")
    if not parts and t["new_pool"]:
        parts.append("neu")
    return "+".join(parts) or "-"


def print_new(rows: list[dict]) -> None:
    rows = sorted(rows, key=lambda t: t["age_h"])
    print(f"\n{'Token':<11}{'Alter':>6}{'MCap':>7}{'24h%':>7}{'Tx24':>7}{'Wall1h':>7}  {'Werbung':<16}{'X':<26}{'Risiko':<11} Flags")
    print("-" * 127)
    for t in rows:
        x = t["x_text"] + (" +TG" if t["telegram"] else "")
        flags = ",".join(f for f in t["flags"] if f != "BOOSTED") or "-"
        print(f"{t['symbol'][:10]:<11}{age(t['age_h']):>6}{money(t['mcap']):>7}{t['ch24']:>7.0f}"
              f"{t['buys24'] + t['sells24']:>7.0f}{wallets_col(t):>7}  {promo_text(t):<16}{x[:25]:<26}{verdict(t['risk']):<11} {flags}")

    paid = [t for t in rows if t["profile"] or t["boost"]]
    young = [t for t in paid if t["age_h"] < 6]
    if young:
        rugs = sum("RUG" in t["flags"] for t in young)
        print(f"\nBezahlte Werbung, jünger als 6 h: {len(young)} Tokens, davon {rugs} schon Rugpull "
              f"({rugs / len(young):.0%}).")
    borrowed = [t for t in rows if "BORROWED_X" in t["flags"]]
    if borrowed:
        print(f"{len(borrowed)} Profile verlinken einen fremden Tweet. Das ist KEINE Werbung durch diesen Account.")
    calm = promoted_candidates(rows)
    print("\nBeworben und (noch) wenige Warnsignale (keine Empfehlung):")
    for t in calm[:6]:
        print(f"  {t['symbol']:<10} {promo_text(t):<14} {t['x_text']:<24} {t['url']}")
    if not calm:
        print("  keiner")
    print("\nHinweis: Transaktionen sind keine Personen, viele davon sind Bots. Wie viel auf X oder"
          "\nTelegram über einen Coin geredet wird, misst dieses Tool nicht.")


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description="Risiko-Check für Solana-Memecoins (kein Finanzrat).")
    ap.add_argument("mints", nargs="*", help="Token-Adresse(n); leer = aktuelle Trends scannen")
    ap.add_argument("--watch", type=float, metavar="MIN", help="Scan alle MIN Minuten wiederholen")
    ap.add_argument("--json", action="store_true", help="JSON ausgeben")
    ap.add_argument("--no-chain", action="store_true", help="Holder-Check auslassen")
    ap.add_argument("--no-sim", action="store_true", help="Chancen-Check (Simulation) auslassen")
    ap.add_argument("--stop", type=float, default=30, help="Chancen-Check: Stop-Loss in %% (Standard 30)")
    ap.add_argument("--target", type=float, default=100, help="Chancen-Check: Ziel in %% (Standard 100 = 2x)")
    ap.add_argument("--hours", type=float, default=24, help="Chancen-Check: Zeitraum in Stunden (Standard 24)")
    ap.add_argument("--no-clusters", action="store_true",
                    help="Cluster-Check (gleiche Geldquelle der Top-Holder, ca. 1-2 Min.) auslassen")
    ap.add_argument("--no-bitquery", action="store_true", help="Wallet-Zählung über Bitquery auslassen")
    ap.add_argument("--wallets", action="store_true",
                    help="echte Wallets auch beim Scan über Helius zählen (kostet Helius-Credits)")
    ap.add_argument("--no-wallets", action="store_true", help="Wallet-Zählung ganz auslassen")
    ap.add_argument("--all", action="store_true", help="auch etablierte Coins (RAY, JLP ...) zeigen")
    ap.add_argument("--new", action="store_true",
                    help="neue und beworbene Coins: wer bezahlt, CTO, wohin der X-Link führt")
    ap.add_argument("--open", nargs="?", type=int, const=3, metavar="N",
                    help="Recherche-Seiten (Pump.fun-Kommentare, X-Suche, Chart) im Browser öffnen; "
                         "bei Scans für die Top N Kandidaten (Standard 3)")
    a = ap.parse_args(argv)
    opened: set[str] = set()

    bad = [m for m in a.mints if not MINT_RE.match(m)]
    if bad:
        sys.exit(f"Keine gültige Solana-Adresse: {bad[0]}")
    key = helius_key()
    url = rpc_url(key)
    chain = None if a.no_chain else Chain(url, clusters=not a.no_clusters)
    # Wallet counting: Bitquery if a token is set, else Helius (always for single
    # tokens, for scans only with --wallets because it costs credits per token).
    bq = None if (a.no_bitquery or a.no_wallets) else bitquery_client()
    if a.no_wallets:
        mint_wallets = scan_wallets = None
    elif key:
        mint_wallets = bq or HeliusWallets(key)
        scan_wallets = bq or (HeliusWallets(key) if a.wallets else None)
    else:  # free: sample over the public RPC; smaller sample per token in scans
        mint_wallets = bq or RpcWallets(url)
        scan_wallets = bq or (RpcWallets(url, sample=25) if a.wallets else None)

    while True:
        if a.new:
            rows = analyze_new(fetch_promotions(), wallets_src=scan_wallets)
            if a.json:
                print(json.dumps(rows, indent=1, ensure_ascii=False))
            else:
                print(f"\nStand: {time.strftime('%Y-%m-%d %H:%M')}  |  {len(rows)} neue/beworbene Tokens")
                print_new(rows)
                if a.open:
                    open_research(promoted_candidates(rows)[:a.open], opened)
                print("\nKein Finanzrat. Memecoins können jederzeit auf null fallen.")
            if not a.watch:
                break
            time.sleep(a.watch * 60)
            continue
        boosted = set(boosted_mints())
        if a.mints:
            rows = analyze(a.mints, boosted, chain, mint_wallets, cto=cto_mints())
            if not rows:
                print("Kein Handelspaar auf DexScreener gefunden.")
            if not a.no_sim:
                for t in rows:
                    try:
                        t["sim"] = simulate(t, a.stop, a.target, a.hours)
                    except Exception as e:
                        t["sim"] = {"error": str(e)[:60]}
        else:
            # Holder check for the whole list would burn Helius credits: only with explicit mints.
            rows = analyze(trending_mints() + list(boosted), boosted, None, scan_wallets,
                           cto=cto_mints())
            hidden = 0 if a.all else sum(established(t) for t in rows)
            rows = rows if a.all else [t for t in rows if not established(t)]
        if a.json:
            print(json.dumps(rows, indent=1, ensure_ascii=False))
        elif a.mints:
            for t in rows:
                print_detail(t)
            if not chain:
                print("\n(Holder-Check aus: --no-chain)")
        else:
            print(f"\nStand: {time.strftime('%Y-%m-%d %H:%M')}  |  {len(rows)} Tokens"
                  + (f"  ({hidden} etablierte ausgeblendet, --all zeigt sie)" if hidden else ""))
            print_table(rows)
        if a.open and not a.json:
            open_research(rows if a.mints else momentum_candidates(rows)[:a.open], opened)
        if not a.json:
            print("\nKein Finanzrat. Memecoins können jederzeit auf null fallen.")
        if not a.watch:
            break
        time.sleep(a.watch * 60)


if __name__ == "__main__":
    main()
