#!/usr/bin/env python3
"""sigcheck: how good is a Telegram signal channel really?

Reads every trade signal of one channel you are in ("Sell NOW XAUUSD @ 3783 /
SL @ 3848 / TP @ 3629"), checks each one against real 1-minute prices and
then keeps following the channel live: every new signal becomes a paper
trade at the real market price of that minute.

For every signal: did SL or TP come first, how far did it run into plus
(MFE) and into minus (MAE) before that, result in R (1 R = the planned risk)
and in pips. At the end: what 1000 $ with 1 % risk per signal would have
become since the first signal, compared with what the channel claimed.

Read-only. It never writes into the channel, never trades, never opens links.
Uses its own Telegram login (sigcheck.session), so it can run next to tgscan.

Prices: Dukascopy (free 1-minute history for forex, spot gold, BTC ...),
Yahoo Finance as fallback for the last hours. Both run from your phone.
"""
from __future__ import annotations

import argparse
import asyncio
import csv
import json
import lzma
import math
import re
import struct
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
UA = {"User-Agent": "Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/131.0 Mobile Safari/537.36", "Accept": "*/*"}

# ------------------------------------------------------------------ parsing

SIGNAL_RE = re.compile(
    r"\b(BUY|SELL)\b\s*(NOW|LIMIT|STOP)?\s*([A-Z]{3,10})\s*[@:]?\s*@?\s*([0-9][0-9.,]*)", re.I)
SL_RE = re.compile(r"\bS\s*/?\s*L\b\s*[@:]?\s*@?\s*([0-9][0-9.,]*)", re.I)
TP_RE = re.compile(r"\bT\s*/?\s*P\s*\d?\b\s*[@:]?\s*@?\s*([0-9][0-9.,]*)", re.I)


def num(s: str) -> float:
    s = s.strip().rstrip(".")
    if s.count(",") and not s.count("."):
        s = s.replace(",", ".") if len(s.split(",")[-1]) != 3 else s.replace(",", "")
    return float(s.replace(",", ""))


def parse_signal(text: str) -> dict | None:
    """'Sell NOW XAUUSD @ 3783 SL @ 3848 TP @ 3629' -> dict, else None."""
    if not text:
        return None
    m = SIGNAL_RE.search(text)
    sl = SL_RE.search(text)
    tps = TP_RE.findall(text)
    if not m or not sl or not tps:
        return None
    side, kind, sym = m.group(1).upper(), (m.group(2) or "NOW").upper(), m.group(3).upper()
    try:
        entry, stop, targets = num(m.group(4)), num(sl.group(1)), [num(x) for x in tps]
    except ValueError:
        return None
    if side == "BUY" and not (stop < entry < max(targets)):
        return None
    if side == "SELL" and not (stop > entry > min(targets)):
        return None
    return {"side": side, "kind": kind, "symbol": sym, "said": entry, "sl": stop, "tps": targets}


FOLLOW = [
    ("sl_hit", r"HIT\s+(MY\s+|THE\s+|OUR\s+)?S\s*/?\s*L\b|\bS\s*/?\s*L\s+(WAS\s+)?HIT|STOPPED\s+OUT"),
    ("tp_hit", r"\bTP\s*\d?\s+(WAS\s+|IS\s+)?HIT|HIT\s+(THE\s+|OUR\s+)?TP|TARGET\s+(REACHED|HIT)"),
    ("breakeven", r"BREAK\s*-?\s*EVEN|\bS\s*/?\s*L\s+(TO|AT)\s+(ENTRY|BE)\b|RISK\s*-?\s*FREE|\bSET\s+BE\b"),
    ("partial", r"CLOSE\s+(HALF|PARTIAL|SOME)|PARTIAL(S|LY)?\s+(CLOSE|PROFIT)|SECURE\s+(SOME\s+)?PROFIT"),
    ("close", r"\bCLOSE\s+(NOW|ALL|IT|THE\s+TRADE)\b|\bCLOSED\s+(THE\s+TRADE|IN\s+PROFIT|AT)\b|EXIT\s+NOW"),
    ("double", r"DOUBLED?\s+(MY\s+|THE\s+)?LOT"),
    ("reenter", r"RE\s*-?\s*ENTER"),
]
PIPS_RE = re.compile(r"([+-]\s?\d[\d,]*)\s?PIPS", re.I)
SYM_RE = re.compile(r"^\s*([A-Z]{3,10})\s*>", re.I)


def classify(text: str) -> list[str]:
    t = (text or "").upper()
    return [k for k, rx in FOLLOW if re.search(rx, t)]


# ------------------------------------------------------------------ instruments

def pip(sym: str) -> float:
    s = sym.upper()
    if s.endswith("JPY"):
        return 0.01
    if s.startswith("XAU"):
        return 0.1
    if s.startswith("XAG"):
        return 0.01
    if s.startswith(("BTC", "ETH")) or s in INDEX:
        return 1.0
    return 0.0001


def default_spread(sym: str) -> float:
    s = sym.upper()
    if s.startswith("XAU"):
        return 0.35
    if s.startswith("XAG"):
        return 0.03
    if s.startswith("BTC"):
        return 30.0
    if s.startswith("ETH"):
        return 2.0
    if s in INDEX:
        return 2.0
    return 1.5 * pip(s)


INDEX = {"US30": "USA30IDXUSD", "DJ30": "USA30IDXUSD", "NAS100": "USATECHIDXUSD", "US100": "USATECHIDXUSD",
         "SPX500": "USA500IDXUSD", "US500": "USA500IDXUSD", "GER40": "DEUIDXEUR", "DE40": "DEUIDXEUR"}
YAHOO_SYM = {"XAUUSD": "GC=F", "GOLD": "GC=F", "XAGUSD": "SI=F", "BTCUSD": "BTC-USD", "ETHUSD": "ETH-USD",
             "US30": "YM=F", "NAS100": "NQ=F", "US100": "NQ=F", "SPX500": "ES=F", "US500": "ES=F"}


def duka_sym(sym: str) -> str:
    s = sym.upper()
    return INDEX.get(s, "XAUUSD" if s == "GOLD" else s)


def yahoo_sym(sym: str) -> str:
    s = sym.upper()
    return YAHOO_SYM.get(s, f"{s}=X")


# ------------------------------------------------------------------ prices

CRYPTO = {"BTCUSD": "BTCUSDT", "ETHUSD": "ETHUSDT", "SOLUSD": "SOLUSDT", "XRPUSD": "XRPUSDT", "BTCUSDT": "BTCUSDT"}
BINANCE = ["https://data-api.binance.vision/api/v3/klines", "https://api.binance.com/api/v3/klines"]
DUKA = "https://datafeed.dukascopy.com/datafeed/{s}/{y:04d}/{m:02d}/{d:02d}/"
YAHOO = "https://query1.finance.yahoo.com/v8/finance/chart/{s}?interval={iv}&period1={a}&period2={b}"


class Throttle:
    """One shared brake per host: a short gap between requests, and a pause for everyone after a block."""

    def __init__(self, gap: float = 0.5):
        import threading
        self.gap = gap
        self.lock = threading.Lock()
        self.next: dict[str, float] = {}

    def wait(self, host: str) -> None:
        while True:
            with self.lock:
                now = time.time()
                at = self.next.get(host, 0.0)
                if now >= at:
                    self.next[host] = now + self.gap
                    return
            time.sleep(min(5.0, at - now))

    def block(self, host: str, seconds: float) -> None:
        with self.lock:
            self.next[host] = max(self.next.get(host, 0.0), time.time() + seconds)


THROTTLE = Throttle()


class FetchError(Exception):
    pass


def _read(url: str, timeout: float, limit: float) -> bytes:
    """urlopen with a hard limit on the whole download (a server that drips bytes cannot hang us)."""
    t0 = time.time()
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=timeout) as r:
        out = bytearray()
        while True:
            chunk = r.read(65536)
            if not chunk:
                return bytes(out)
            out += chunk
            if time.time() - t0 > limit:
                raise TimeoutError("Download zu langsam")


def http(url: str, tries: int = 8, timeout: float = 25, log=None, budget: float = 75) -> bytes | None:
    """GET with a per-host brake and backoff. None for 404 (no data that day).
    Gives up after `budget` seconds in total, so one bad file never blocks the run."""
    host = url.split("/")[2]
    last = ""
    t_start = time.time()
    for i in range(tries):
        if time.time() - t_start > budget:
            break
        THROTTLE.wait(host)
        try:
            return _read(url, timeout, limit=2 * timeout)
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            last = f"HTTP {e.code}"
            if e.code >= 500:
                if i >= 4:
                    break  # Dukascopy answers 503 now and then (and always for a few symbols)
                time.sleep(2 * 2 ** i)
                continue
            if e.code in (429, 403):
                # blocked for asking too often: everybody waits, longer each time
                wait = float(e.headers.get("Retry-After") or 0) or min(300, 30 * (i + 1))
                THROTTLE.block(host, wait)
                if log and i in (0, 3):
                    log(f"  ⏳ {host} bremst ({last}), warte {wait:.0f} s …")
                continue
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as e:
            last = type(e).__name__
        time.sleep(min(60, 3 * 2 ** i))
    raise FetchError(last or "keine Antwort")


def decode_candles(raw: bytes, day_ts: int) -> list[list[int]]:
    """Dukascopy minute file -> [[ts, open, high, low, close]] (integers, BID)."""
    if not raw:
        return []
    data = lzma.decompress(raw)
    out = []
    for i in range(len(data) // 24):
        sec, o, c, lo, hi, _v = struct.unpack(">5if", data[i * 24:(i + 1) * 24])
        out.append([day_ts + sec, o, hi, lo, c])
    return out


def decode_ticks(raw: bytes, hour_ts: int) -> list[list[int]]:
    """Dukascopy hourly tick file -> minute bars [[ts, o, h, l, c]] from the BID."""
    if not raw:
        return []
    data = lzma.decompress(raw)
    bars: dict[int, list[int]] = {}
    for i in range(len(data) // 20):
        ms, _ask, bid, _av, _bv = struct.unpack(">3i2f", data[i * 20:(i + 1) * 20])
        t = hour_ts + ms // 60000 * 60
        b = bars.get(t)
        if b is None:
            bars[t] = [t, bid, bid, bid, bid]
        else:
            b[2], b[3], b[4] = max(b[2], bid), min(b[3], bid), bid
    return [bars[t] for t in sorted(bars)]


class Prices:
    """1-minute BID candles: Dukascopy with a disk cache, Yahoo fallback for recent gaps."""

    def __init__(self, cache: Path | None = None, fetch=None, log=print):
        self.cache = cache
        self.fetch = fetch or (lambda url: http(url, log=log))
        self.log = log
        self.mem: dict[str, list] = {}
        self.failed: set[str] = set()
        self.streak = 0          # downloads failed in a row
        self.offline = False     # provider gave up on us for this run
        if cache:
            cache.mkdir(exist_ok=True)

    def _day(self, sym: str, day: datetime, now: float) -> list[list[int]] | None:
        key = f"{sym}_{day:%Y%m%d}"
        if key in self.mem:
            return self.mem[key]
        f = self.cache / f"{key}.json" if self.cache else None
        if f and f.exists():
            self.mem[key] = json.loads(f.read_text())
            return self.mem[key]
        if key in self.failed:
            return None  # already failed in this run: do not ask again for every signal
        day_ts = int(day.timestamp())
        complete = now - day_ts > 26 * 3600
        if sym in CRYPTO:
            bars = self._binance_day(CRYPTO[sym], day_ts, now)
            if bars is None:
                self.failed.add(key)
                return None
            self.mem[key] = bars
            if f and now - day_ts > 86400 + 600:
                f.write_text(json.dumps(bars))
            return bars
        base = DUKA.format(s=sym, y=day.year, m=day.month - 1, d=day.day)  # Dukascopy months start at 0
        if self.offline:
            self.failed.add(key)
            return None
        try:
            raw = self.fetch(base + "BID_candles_min_1.bi5") if complete else None
            bars = decode_candles(raw, day_ts) if raw else []
            if not complete:
                # today / yesterday: the day file is not there yet, build it from the hourly tick files
                bars = []
                for h in range(24):
                    if day_ts + (h + 1) * 3600 > now:
                        break
                    raw = self.fetch(base + f"{h:02d}h_ticks.bi5")
                    bars += decode_ticks(raw, day_ts + h * 3600) if raw else []
        except Exception as e:
            self.failed.add(key)
            self.streak += 1
            self.log(f"  ! Kursdaten {sym} {day:%d.%m.%Y}: {e or type(e).__name__} (später nochmal)")
            if self.streak >= 6 and not self.offline:
                self.offline = True
                self.log("  ⚠ Der Kursanbieter antwortet gerade nicht. Ich rechne mit dem, was da ist, "
                         "und hole den Rest beim nächsten Durchlauf.")
            return None
        self.streak = 0
        self.mem[key] = bars
        if f and complete:
            f.write_text(json.dumps(bars))
        return bars

    def _month(self, sym: str, y: int, m: int) -> list[list[int]] | None:
        """Dukascopy hourly candles of one finished month (one small file instead of ~30 day files)."""
        key = f"{sym}_{y:04d}{m:02d}_h1"
        if key in self.mem:
            return self.mem[key]
        f = self.cache / f"{key}.json" if self.cache else None
        if f and f.exists():
            self.mem[key] = json.loads(f.read_text())
            return self.mem[key]
        mts = int(datetime(y, m, 1, tzinfo=timezone.utc).timestamp())
        try:
            raw = self.fetch(f"https://datafeed.dukascopy.com/datafeed/{sym}/{y:04d}/{m - 1:02d}/BID_candles_hour_1.bi5")
        except Exception as e:
            self.log(f"  ! Stundenkurse {sym} {m:02d}.{y}: {e or type(e).__name__} (nehme Minuten)")
            return None
        bars = decode_candles(raw, mts) if raw else []
        self.mem[key] = bars
        if f:
            f.write_text(json.dumps(bars))
        return bars

    def hours(self, sym: str, start: float, end: float, ref: float) -> tuple[list[tuple], float]:
        """Hourly bars for the finished months in [start, end], and up to when they reach."""
        ds = duka_sym(sym)
        if ds in CRYPTO:
            return [], start
        raw: list[list[int]] = []
        d = datetime.fromtimestamp(start, timezone.utc).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        covered = d.timestamp()
        while covered < end:
            nxt = (d + timedelta(days=32)).replace(day=1)
            if time.time() - nxt.timestamp() < 2 * 86400:
                break  # month not finished yet: minutes from here on
            got = self._month(ds, d.year, d.month)
            if got is None:
                break
            raw += got
            d, covered = nxt, nxt.timestamp()
        div = self.scale(raw, ref)
        return [(b[0], b[1] / div, b[2] / div, b[3] / div, b[4] / div) for b in raw
                if start - 3600 <= b[0] <= end], max(start, covered)

    def _binance_day(self, pair: str, day_ts: int, now: float) -> list | None:
        """Crypto: Binance 1-minute candles (public market data, close to real time)."""
        bars: list = []
        t, end = day_ts * 1000, min(day_ts + 86400, int(now)) * 1000
        while t < end:
            raw = None
            for base in BINANCE:
                try:
                    raw = self.fetch(f"{base}?symbol={pair}&interval=1m&startTime={t}&endTime={end - 1}&limit=1000")
                    break
                except Exception as e:
                    err = e
            if raw is None:
                self.log(f"  ! Binance {pair}: {err or type(err).__name__} (später nochmal)")
                return None
            rows = json.loads(raw)
            if not rows:
                break
            bars += [[int(r[0]) // 1000, float(r[1]), float(r[2]), float(r[3]), float(r[4])] for r in rows]
            t = int(rows[-1][0]) + 60000
        return bars

    @staticmethod
    def scale(bars: list[list[int]], ref: float) -> float:
        """Dukascopy stores prices as integers: find the divisor that matches the signal price."""
        if not bars:
            return 1.0
        c = sorted(b[4] for b in bars)[len(bars) // 2]
        return min((10.0 ** k for k in range(0, 7)), key=lambda d: abs(math.log(c / d / ref)))

    def yahoo(self, sym: str, start: float, end: float) -> list[tuple]:
        age = time.time() - start
        iv = "1m" if age < 6.5 * 86400 else "5m" if age < 59 * 86400 else "60m"
        raw = self.fetch(YAHOO.format(s=yahoo_sym(sym), iv=iv, a=int(start) - 60, b=int(end) + 60))
        if not raw:
            return []
        r = (json.loads(raw).get("chart", {}).get("result") or [{}])[0]
        ts, q = r.get("timestamp") or [], ((r.get("indicators") or {}).get("quote") or [{}])[0]
        out = []
        for i, t in enumerate(ts):
            o, h, lo, c = (q.get(k, [None] * len(ts))[i] for k in ("open", "high", "low", "close"))
            if None not in (o, h, lo, c):
                out.append((int(t), float(o), float(h), float(lo), float(c)))
        return out

    def bars(self, sym: str, start: float, end: float, ref: float) -> tuple[list[tuple], str]:
        """(bars from start to end, source text). Bars are (ts, open, high, low, close) floats."""
        ds = duka_sym(sym)
        day = datetime.fromtimestamp(start, timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
        raw: list[list[int]] = []
        missing = False
        while day.timestamp() < end:
            got = self._day(ds, day, time.time())
            if got is None:
                # never jump over a hole: stop here, the trade stays open and is tried again later
                missing = True
                end = day.timestamp()
                break
            raw += got
            day += timedelta(days=1)
        d = self.scale(raw, ref)
        out = [(b[0], b[1] / d, b[2] / d, b[3] / d, b[4] / d) for b in raw if start - 60 <= b[0] <= end]
        sources = ["Dukascopy"] if out else []
        last = out[-1][0] if out else start
        recent = time.time() - end < 2 * 86400  # Yahoo only fills the newest hours (Dukascopy lags a bit)
        if recent and (missing or not out or (end - last > 3 * 3600 and end - start > 3 * 3600)):
            try:
                y = self.yahoo(sym, last, end)
            except Exception as e:
                self.log(f"  ! Yahoo {sym}: {e or type(e).__name__}")
                y = []
            if y:
                # futures (gold) trade a few $ away from spot: shift them onto the Dukascopy/signal level
                anchor = out[-1][4] if out else ref
                near = min(y, key=lambda b: abs(b[0] - last))
                off = anchor - near[4] if abs(anchor - near[4]) / anchor > 0.001 else 0.0
                out += [(t, o + off, h + off, lo + off, c + off) for t, o, h, lo, c in y if t > last]
                sources.append("Yahoo" + (" (angeglichen)" if off else ""))
        src = " + ".join(sources) or "keine"
        return out, src


# ------------------------------------------------------------------ simulation

def simulate(sig: dict, bars: list[tuple], events: list[list] | None = None, now: float | None = None,
             spread: float | None = None, max_days: float = 30) -> dict:
    """Follow one signal minute by minute. Entry at the real price of the minute it was posted.

    Conservative: if one candle touches both SL and TP, SL counts. A gap through the stop fills at the
    open. 'close' / 'breakeven' follow-ups from the channel are applied at their time.
    """
    now = now or time.time()
    spread = default_spread(sig["symbol"]) if spread is None else spread
    buy = sig["side"] == "BUY"
    t0 = sig["ts"] // 60 * 60
    after = [b for b in bars if b[0] >= t0]
    if not after:
        return {"status": "nodata"}
    entry = after[0][1] + (spread if buy else 0.0)  # buy at the ask, sell at the bid
    sl, tp = sig["sl"], sig["tps"][-1]
    risk = (entry - sl) if buy else (sl - entry)
    res = {"entry": entry, "risk": risk, "status": "open", "mfe": 0.0, "mae": 0.0}
    if risk <= 0:
        res.update(status="stop", exit=entry, exit_ts=after[0][0], r=-0.0, note="Kurs schon hinter dem SL")
        return res
    evs = sorted((e for e in (events or []) if e[1] in ("close", "breakeven") and e[0] >= sig["ts"]),
                 key=lambda e: e[0])
    end = sig["ts"] + max_days * 86400
    best = worst = 0.0
    ei = 0
    for t, o, h, lo, c in after:
        if t > end:
            res.update(status="timeout", exit=res.get("last", entry), exit_ts=end)
            break
        while ei < len(evs) and evs[ei][0] <= t + 59:
            if evs[ei][1] == "breakeven":
                sl = entry
                res["be"] = True
            elif evs[ei][1] == "close":
                px = c + (0.0 if buy else spread)
                res.update(status="closed", exit=px, exit_ts=t)
            ei += 1
        if res["status"] == "closed":
            break
        if buy:
            hit_sl, hit_tp = lo <= sl, h >= tp
            best, worst = max(best, h - entry), min(worst, lo - entry)
            if hit_sl:
                res.update(status="stop", exit=min(sl, o), exit_ts=t)
            elif hit_tp:
                res.update(status="target", exit=max(tp, o), exit_ts=t)
        else:
            ah, al, ao = h + spread, lo + spread, o + spread
            hit_sl, hit_tp = ah >= sl, al <= tp
            best, worst = max(best, entry - al), min(worst, entry - ah)
            if hit_sl:
                res.update(status="stop", exit=max(sl, ao), exit_ts=t)
            elif hit_tp:
                res.update(status="target", exit=min(tp, ao), exit_ts=t)
        if res["status"] != "open":
            break
        res["last"] = c + (0.0 if buy else spread)
        res["last_ts"] = t
    else:
        if now > end and res.get("last") is not None:
            res.update(status="timeout", exit=res["last"], exit_ts=end)
    px = res.get("exit", res.get("last", entry))
    res["r"] = ((px - entry) if buy else (entry - px)) / risk
    res["pips"] = ((px - entry) if buy else (entry - px)) / pip(sig["symbol"])
    res["mfe"], res["mae"] = best / risk, worst / risk
    res["mfe_pips"], res["mae_pips"] = best / pip(sig["symbol"]), worst / pip(sig["symbol"])
    if res["status"] == "stop" and res.get("be"):
        res["status"] = "breakeven"
    return res


def mixed_bars(sig: dict, hbars: list[tuple], minutes, events: list | None = None,
               spread: float | None = None) -> list[tuple]:
    """Hourly bars, with minute bars only where the order inside the hour matters.

    The signal's hour: if neither SL nor TP lies inside its range, nothing can have happened after the
    entry either, so the entry is the signal price (inside that hour) and we go on hourly. Otherwise, and
    for every later hour that touches both SL and TP (or holds a channel follow-up), minutes decide.
    `minutes(a, b)` returns minute bars from a to b.
    """
    spread = default_spread(sig["symbol"]) if spread is None else spread
    sl, tp, entry = sig["sl"], sig["tps"][-1], sig["said"]
    ev_hours = {int(e[0]) // 3600 * 3600 for e in (events or []) if e[1] in ("close", "breakeven")}
    be = any(e[1] == "breakeven" for e in (events or []))
    h0 = int(sig["ts"]) // 3600 * 3600
    out: list[tuple] = []
    for t, o, h, lo, c in sorted(hbars):
        if t < h0:
            continue
        levels = [sl, tp] + ([entry] if be else [])
        touched = [x for x in levels if lo - spread <= x <= h + spread]
        if t == h0:
            if touched or t in ev_hours:
                m = minutes(sig["ts"], t + 3600)
                if m:
                    out += m
                    continue
            px = min(max(entry, lo), h)  # the signal price, kept inside that hour's real range
            out.append((int(sig["ts"]) // 60 * 60, px, px, px, px))
            if touched:  # no minutes available: keep the hour's range (conservative: SL first)
                out.append((int(sig["ts"]) // 60 * 60 + 60, px, h, lo, c))
            continue
        if len(touched) >= 2 or (touched and t in ev_hours):
            m = minutes(t, t + 3600)
            if m:
                out += m
                continue
        out.append((t, o, h, lo, c))
    return out


def account(signals: list[dict], money: float = 1000.0, risk_pct: float = 1.0) -> dict:
    """1 % of the account risked on every signal, in the order they opened and closed."""
    done = [s for s in signals if s.get("res", {}).get("status") in DONE]
    # a trade can end in the very minute it opened (exit stamped at the minute start): never before its entry
    ev = sorted([(s["ts"], 0, s) for s in done] + [(max(s["res"]["exit_ts"], s["ts"]), 1, s) for s in done],
                key=lambda e: (e[0], e[1]))
    eq, peak, dd, stake, curve = money, money, 0.0, {}, [(signals[0]["ts"] if signals else 0, money)]
    for t, kind, s in ev:
        if kind == 0:
            stake[id(s)] = eq * risk_pct / 100
        else:
            eq += stake.pop(id(s), eq * risk_pct / 100) * s["res"]["r"]
            peak = max(peak, eq)
            dd = min(dd, eq / peak - 1)
            curve.append((t, round(eq, 2)))
    return {"start": money, "end": eq, "dd": dd, "curve": curve}


DONE = ("target", "stop", "breakeven", "closed", "timeout")


def summary(state: dict, money: float = 1000.0, risk_pct: float = 1.0) -> str:
    sigs = sorted(state["signals"].values(), key=lambda s: s["ts"])
    if not sigs:
        return "Noch keine Signale im Format „Buy/Sell … @ … SL @ … TP @ …“ gefunden."
    done = [s for s in sigs if s.get("res", {}).get("status") in DONE]
    opn = [s for s in sigs if s.get("res", {}).get("status") == "open"]
    cnt = lambda st: sum(s["res"]["status"] == st for s in done)
    rs = [s["res"]["r"] for s in done]
    wins = [r for r in rs if r > 0]
    streak = worst = 0
    for s in sorted(done, key=lambda s: s["res"]["exit_ts"]):
        streak = streak + 1 if s["res"]["r"] <= 0 else 0
        worst = max(worst, streak)
    acc = account(sigs, money, risk_pct)
    since = time.strftime("%d.%m.%Y", time.localtime(sigs[0]["ts"]))
    by_sym: dict[str, list] = {}
    for s in done:
        by_sym.setdefault(s["symbol"], []).append(s["res"]["r"])
    lines = [f"📡 Signal-Check {state.get('channel', '')} – seit {since}",
             f"Signale: {len(sigs)} ({len(done)} abgeschlossen, {len(opn)} offen, "
             f"{sum(1 for s in sigs if s.get('res', {}).get('status') == 'nodata')} ohne Kursdaten)"]
    if done:
        lines += [
            f"Ziel erreicht {cnt('target')} | Stop {cnt('stop')} | Break-even {cnt('breakeven')} | "
            f"vom Kanal geschlossen {cnt('closed')} | nach 30 Tagen beendet {cnt('timeout')}",
            f"Trefferquote {len(wins) / len(done):.0%} | Summe {sum(rs):+.1f} R | Ø {sum(rs) / len(done):+.2f} R "
            f"pro Signal (1 R = geplantes Risiko bis SL)",
            f"Im Schnitt lief ein Trade bis {sum(s['res']['mfe'] for s in done) / len(done):+.2f} R ins Plus "
            f"und bis {sum(s['res']['mae'] for s in done) / len(done):+.2f} R ins Minus, bevor er endete.",
            f"Seit Anfang dabei mit {risk_pct:g} % Risiko pro Signal: {money:,.0f} $ → {acc['end']:,.0f} $ "
            f"({acc['end'] / money - 1:+.1%}) | größter Rückgang {acc['dd']:.1%} | längste Verlustserie {worst}"
            .replace(",", "'"),
        ]
        said_sl = sum(1 for s in done if s["res"]["status"] == "stop" and "sl_hit" in s.get("claims", []))
        said_tp = sum(1 for s in done if "tp_hit" in s.get("claims", []))
        lines.append(f"Kanal selbst: {said_sl} von {cnt('stop')} Stops zugegeben, {said_tp}× „TP hit“ gemeldet "
                     f"(echt erreicht: {cnt('target')}).")
        dbl = sum(s.get("doubles", 0) for s in sigs)
        if dbl:
            lines.append(f"„Lot verdoppelt“ {dbl}× – nicht mitgerechnet (das würde Gewinne UND Verluste verdoppeln).")
        lines.append("Pro Symbol: " + " | ".join(
            f"{k} {len(v)}× {sum(v):+.1f} R" for k, v in sorted(by_sym.items(), key=lambda x: -len(x[1]))))
    for s in opn[-5:]:
        r = s["res"]
        lines.append(f"offen: {s['side']} {s['symbol']} seit {time.strftime('%d.%m. %H:%M', time.localtime(s['ts']))}"
                     f" → jetzt {r['r']:+.2f} R ({r['pips']:+.0f} Pips)")
    lines.append("Spread wird eingerechnet, Kommission nicht. Gelöschte Signale sieht das Skript nicht. "
                 "Kein Finanzrat.")
    return "\n".join(lines)


def signal_text(s: dict) -> str:
    rr = abs(s["tps"][-1] - s["said"]) / abs(s["said"] - s["sl"])
    return (f"📡 Neues Signal: {s['side']} {s['symbol']} @ {s['said']:g} | SL {s['sl']:g} | TP {s['tps'][-1]:g} "
            f"(Chance:Risiko {rr:.1f}:1). Übungstrade läuft ab dem Marktpreis dieser Minute.")


def result_text(s: dict) -> str:
    r = s["res"]
    what = {"target": "✅ Ziel erreicht", "stop": "❌ Stop getroffen", "breakeven": "➖ Break-even",
            "closed": "✋ vom Kanal geschlossen", "timeout": "⏱ nach 30 Tagen beendet"}[r["status"]]
    return (f"📡 {s['side']} {s['symbol']} vom {time.strftime('%d.%m. %H:%M', time.localtime(s['ts']))}: {what}, "
            f"{r['r']:+.2f} R ({r['pips']:+.0f} Pips). Lief max. {r['mfe']:+.2f} R ins Plus und "
            f"{r['mae']:+.2f} R ins Minus. Kein Finanzrat.")


def write_csv(state: dict, path: Path) -> None:
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f, delimiter=";")
        w.writerow(["zeit", "symbol", "richtung", "einstieg_signal", "einstieg_echt", "sl", "tp", "status",
                    "r", "pips", "max_plus_r", "max_minus_r", "max_plus_pips", "max_minus_pips", "kanal_meldete",
                    "quelle"])
        for s in sorted(state["signals"].values(), key=lambda s: s["ts"]):
            r = s.get("res") or {}
            w.writerow([time.strftime("%Y-%m-%d %H:%M", time.localtime(s["ts"])), s["symbol"], s["side"], s["said"],
                        round(r.get("entry", 0), 5), s["sl"], s["tps"][-1], r.get("status", ""),
                        round(r.get("r", 0), 2), round(r.get("pips", 0)), round(r.get("mfe", 0), 2),
                        round(r.get("mae", 0), 2), round(r.get("mfe_pips", 0)), round(r.get("mae_pips", 0)),
                        ",".join(s.get("claims", [])), s.get("source", "")])


# ------------------------------------------------------------------ state

class State:
    def __init__(self, path: Path):
        self.path = path
        self.data = {"channel": "", "last_id": 0, "signals": {}, "report_day": ""}
        if path.exists():
            try:
                self.data.update(json.loads(path.read_text()))
            except ValueError:
                pass

    def save(self) -> None:
        self.path.write_text(json.dumps(self.data, indent=1))

    def feed(self, mid: int, ts: float, text: str, reply_to: int | None) -> dict | None:
        """One channel message. Returns the new signal if it was one."""
        sigs = self.data["signals"]
        self.data["last_id"] = max(self.data["last_id"], mid)
        p = parse_signal(text)
        if p:
            s = sigs[str(mid)] = {**p, "id": mid, "ts": ts, "events": [], "claims": [], "doubles": 0}
            return s
        kinds = classify(text)
        pips = PIPS_RE.search(text or "")
        if not kinds and not pips:
            return None
        target = sigs.get(str(reply_to)) if reply_to else None
        if target is None:
            m = SYM_RE.match(text or "")
            same = [s for s in sigs.values() if s["ts"] <= ts and (not m or s["symbol"] == m.group(1).upper())]
            target = max(same, key=lambda s: s["ts"]) if same else None
        if target is None:
            return None
        for k in kinds:
            if k == "double":
                target["doubles"] = target.get("doubles", 0) + 1
            elif k in ("sl_hit", "tp_hit"):
                target["claims"].append(k)
            target["events"].append([ts, k])
        if pips:
            target["claims"].append(pips.group(1).replace(" ", "") + "pips")
        return None

    def evaluate(self, prices: Prices, only_open: bool = True, log=print, workers: int = 2, stall: float = 480) -> list[dict]:
        """Simulate signals; returns those that closed during this call.

        Prices are loaded in growing windows (1, 3, 7, 15, 30 days) and the window stops growing as soon
        as SL or TP is hit, so a trade that ends after 4 hours costs 1 day of data, not 30.
        Several signals are checked at once, progress is saved every 25 signals.
        """
        from concurrent.futures import ThreadPoolExecutor, as_completed
        closed = []
        todo = sorted((s for s in self.data["signals"].values()
                       if not only_open or s.get("res", {}).get("status") not in DONE), key=lambda s: s["ts"])

        def one(s):
            now = time.time()
            res, src = {"status": "nodata"}, "keine"
            sym, ref = s["symbol"], s["said"]
            minutes = lambda a, b: prices.bars(sym, a, b, ref)[0]
            for days in (1, 3, 7, 15, 30):
                end = min(now, s["ts"] + days * 86400 + 3600)
                hb, covered = prices.hours(sym, s["ts"], end, ref)
                if hb and covered > s["ts"] + 3600:
                    bars = mixed_bars(s, hb, minutes, s["events"])
                    src = "Dukascopy (Stunden, Minuten wo nötig)"
                    if covered < end:  # the newest part: minutes
                        more, src2 = prices.bars(sym, covered, end, ref)
                        bars += [b for b in more if b[0] >= covered]
                        src += " + " + src2
                else:
                    bars, src = prices.bars(sym, s["ts"], end, ref)
                res = simulate(s, bars, s["events"], now=now)
                if res["status"] in DONE or end >= now:
                    break
            return s, res, src

        from concurrent.futures import wait, FIRST_COMPLETED
        t0 = time.time()
        pool = ThreadPoolExecutor(max_workers=max(1, workers))
        pending = {pool.submit(one, s) for s in todo}
        i = 0
        while pending:
            done, pending = wait(pending, timeout=stall, return_when=FIRST_COMPLETED)
            if not done:
                # nothing finished for a long time: a download hangs. Keep what we have, the rest next time.
                log(f"  ⚠ Seit {stall / 60:.0f} Min. kein Fortschritt – {len(pending)} Signale beim "
                    f"nächsten Durchlauf.")
                for f in pending:
                    f.cancel()
                break
            for f in done:
                i += 1
                try:
                    s, res, src = f.result()
                except Exception as e:
                    log(f"  ! Fehler bei einem Signal: {e}")
                    continue
                was = s.get("res", {}).get("status")
                s["res"], s["source"] = res, src
                if res["status"] in DONE and was not in DONE:
                    closed.append(s)
                if len(todo) > 5 and (i % 10 == 0 or i == len(todo)):
                    left = (time.time() - t0) / i * (len(todo) - i)
                    log(f"  {i}/{len(todo)} Signale geprüft"
                        + (f", noch ca. {left / 60:.0f} Min." if i < len(todo) else ""))
                if i % 25 == 0:
                    self.save()
        pool.shutdown(wait=False, cancel_futures=True)
        self.save()
        return closed


# ------------------------------------------------------------------ telegram

async def find_channel(client, name: str):
    hits = [d async for d in client.iter_dialogs() if (d.is_channel or d.is_group) and name.lower() in d.name.lower()]
    if not hits:
        sys.exit(f"Kein Kanal mit „{name}“ im Namen gefunden. Bist du dort Mitglied?")
    if len(hits) > 1:
        names = "\n  ".join(d.name for d in hits)
        sys.exit(f"Mehrere Treffer für „{name}“, bitte genauer:\n  {names}")
    return hits[0]


async def run(a, cfg: dict) -> None:
    sys.path.insert(0, str(HERE))
    from telethon import events
    import tgscan

    state = State(HERE / "sigcheck.json")
    prices = Prices(HERE / "sigcache", log=lambda m: print(m, flush=True))
    client = tgscan.make_client(cfg, "sigcheck")
    print("Verbinde mit Telegram …", flush=True)
    await client.start()  # first run: phone number + login code, in this terminal only
    try:
        (HERE / "sigcheck.session").chmod(0o600)
    except OSError:
        pass
    try:
        ch = await find_channel(client, a.channel)
        state.data["channel"] = ch.name
        loop = asyncio.get_running_loop()

        async def send(text: str) -> None:
            print("\n" + text, flush=True)
            if not a.no_send:
                await client.send_message("me", text, link_preview=False)

        print(f"Lese den Verlauf von „{ch.name}“ (ab Nachricht {state.data['last_id']}) …", flush=True)
        n = 0
        async for msg in client.iter_messages(ch, reverse=True, min_id=state.data["last_id"]):
            n += 1
            state.feed(msg.id, msg.date.timestamp(), msg.message or "",
                       getattr(msg.reply_to, "reply_to_msg_id", None) if msg.reply_to else None)
            if n % 500 == 0:
                print(f"  {n} Nachrichten gelesen, {len(state.data['signals'])} Signale …", flush=True)
        state.save()
        print(f"{n} neue Nachrichten, {len(state.data['signals'])} Signale insgesamt. Prüfe die Kurse "
              f"(beim ersten Mal dauert das, danach ist alles im Cache) …", flush=True)
        if not a.report_only:
            await loop.run_in_executor(None, lambda: state.evaluate(prices, only_open=not a.recheck,
                                                                    log=lambda m: print(m, flush=True)))
        text = summary(state.data, a.money, a.risk)
        write_csv(state.data, HERE / "sigcheck.csv")
        (HERE / "sigcheck.txt").write_text(text + "\n", encoding="utf-8")
        await send(text)
        print(f"Details pro Signal: {HERE / 'sigcheck.csv'}", flush=True)
        if a.once:
            await client.disconnect()
            return

        @client.on(events.NewMessage(chats=ch))
        async def on_msg(ev):
            m = ev.message
            s = state.feed(m.id, m.date.timestamp(), m.message or "",
                           getattr(m.reply_to, "reply_to_msg_id", None) if m.reply_to else None)
            state.save()
            if s:
                await send(signal_text(s))

        async def watch():
            while True:
                await asyncio.sleep(a.recheck_min * 60)
                try:
                    for s in await loop.run_in_executor(None, lambda: state.evaluate(prices, log=lambda m: None)):
                        await send(result_text(s))
                    today = time.strftime("%Y-%m-%d")
                    if time.localtime().tm_hour >= a.report_hour and state.data.get("report_day") != today:
                        state.data["report_day"] = today
                        state.save()
                        write_csv(state.data, HERE / "sigcheck.csv")
                        await send(summary(state.data, a.money, a.risk))
                except Exception as e:
                    print(f"! {type(e).__name__}: {str(e)[:100]}", flush=True)

        asyncio.create_task(watch())
        print(f"\nLive: neue Signale werden sofort als Übungstrade gestartet, alle {a.recheck_min:g} Min. "
              f"geprüft (Strg+C zum Beenden) …", flush=True)
        await client.run_until_disconnected()
    finally:
        await client.disconnect()


def main(argv=None) -> None:
    p = argparse.ArgumentParser(description="Wie gut ist ein Signal-Kanal wirklich? (nur lesen, nur Übung)")
    p.add_argument("channel", nargs="?", help="Teil des Kanalnamens, z. B. FEROFX")
    p.add_argument("--once", action="store_true", help="nur den Verlauf auswerten, nicht live weiterlaufen")
    p.add_argument("--recheck", action="store_true", help="alle Signale neu rechnen (nicht nur offene)")
    p.add_argument("--money", type=float, default=1000, help="Startbetrag für die Rechnung (Standard 1000)")
    p.add_argument("--risk", type=float, default=1.0, help="Risiko pro Signal in %% (Standard 1)")
    p.add_argument("--recheck-min", type=float, default=15, help="live: offene Trades alle N Minuten prüfen")
    p.add_argument("--report-hour", type=int, default=20, help="live: Tagesbericht ab dieser Uhrzeit")
    p.add_argument("--report-only", action="store_true",
                   help="nur den Bericht aus den gespeicherten Ergebnissen, keine Kurse laden")
    p.add_argument("--no-send", action="store_true", help="nichts an „Gespeicherte Nachrichten“ schicken")
    a = p.parse_args(argv)
    sys.path.insert(0, str(HERE))
    import tgscan
    cfg = tgscan.load_config()
    a.channel = a.channel or cfg.get("signal_channel")
    if not a.channel:
        sys.exit("Welcher Kanal? Beispiel:  python sigcheck.py FEROFX")
    restarts = 0
    while True:
        try:
            asyncio.run(run(a, cfg))
            if a.once:
                import os
                sys.stdout.flush()
                os._exit(0)  # do not wait for a hanging download thread
        except KeyboardInterrupt:
            # do not wait for running downloads: progress is saved every 25 signals, prices are cached
            print("\nBeendet. Beim nächsten Start geht es dort weiter.", flush=True)
            import os
            os._exit(0)
        except SystemExit:
            raise
        except Exception as e:
            if "database is locked" in str(e):
                sys.exit("sigcheck läuft schon. Beende es dort mit Strg+C oder:  pkill -f sigcheck.py")
            print(f"[{time.strftime('%H:%M')}] Fehler: {type(e).__name__}: {str(e)[:120]}", flush=True)
            if a.once:
                import os
                os._exit(1)
        restarts += 1
        wait = min(300, 30 * restarts)
        print(f"Starte in {wait} s neu …", flush=True)
        try:
            time.sleep(wait)
        except KeyboardInterrupt:
            return


if __name__ == "__main__":
    main()
