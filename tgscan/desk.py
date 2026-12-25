#!/usr/bin/env python3
"""Trading Desk: six rule-based "bots" discuss each coin like a group chat.

Scout, Infos, Stimmung (sentiment), Charts, Risiko and Skeptiker each write one
line, then the Chef decides BUY / WAIT / SKIP. Every decision goes into a paper
trading logbook (desk.json) with play money, so you can see later whether the
desk would have made or lost money.

Free and without AI: the bots are plain rules on the data memecheck and tgscan
already collect. It NEVER buys anything and has no wallet access.

The money rules are fixed in code (not up to any "bot"): at most 0.5 % of the
play account is lost per trade, at most 10 % of it goes into one coin, never two
positions in the same coin, at most 5 open positions.

    python desk.py            # logbook report (win rate, expectancy, vs. holding SOL)
    python desk.py --update   # check open paper trades against the price candles first
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "memecheck"))
import memecheck as mc  # noqa: E402

SOL = "So11111111111111111111111111111111111111112"
GECKO_PRICE = "https://api.geckoterminal.com/api/v2/simple/networks/solana/token_price/{mint}"

RULES = {
    "money": 1000.0,     # play account in $
    "risk_pct": 0.5,     # max. loss per trade, % of the account
    "max_pos_pct": 10.0,  # max. % of the account in one coin
    "max_open": 5,       # max. open paper positions
    "stop": 30.0,        # stop loss in % below entry
    "target": 100.0,     # take profit in % above entry
    "hours": 24.0,       # close after this many hours if neither was hit
    "fee_pct": 2.0,      # fees + slippage per side (memecoins are expensive to trade)
    "min_liq": 10_000.0,  # below this you may not get out again
    "min_rr": 2.0,       # reward must be at least 2x the risk (after fees)
}

# flags that make the Risk Manager say FAIL no matter what
HARD = {"RUG", "DUMPING", "WASH", "BOTSPAM", "MINT_AUTH", "FREEZE", "BUNDLED", "BOT_WALLETS", "CLUSTER"}


def usd(x: float, digits: int = 0) -> str:
    """1'234.50 (Swiss style thousands separator)."""
    return f"{x:,.{digits}f}".replace(",", "'")


def fmt_px(x: float) -> str:
    if not x:
        return "?"
    if x >= 1:
        return f"{x:.4f}"
    s = f"{x:.12f}".rstrip("0")
    head = len(s) - len(s.lstrip("0.")) - 2  # leading zeros after the point
    return f"{x:.{max(4, head + 4)}f}"


# ------------------------------------------------------------------ the six bots

def scout(t: dict, s=None) -> str:
    who = ""
    if s is not None:
        who = (f"In {len(s.chats)} Gruppen" + (f" von {len(s.senders)} Leuten" if s.senders else "")
               + f" ({s.mentions} Erwähnungen), zuerst {time.strftime('%H:%M', time.localtime(s.first_ts))}. ")
    return (f"{who}Alter {mc.age(t['age_h'])}, MCap {mc.money(t['mcap'])}$, Liq {mc.money(t['liq'])}$, "
            f"Vol 1h {mc.money(t['vol1h'])}$.")


def infos(t: dict) -> str:
    f = set(t["flags"])
    parts = []
    if "CTO" in f:
        parts.append("Community-Takeover (Dev weg, Community macht weiter)")
    if "BOOSTED" in f:
        parts.append("bezahlte DexScreener-Werbung (Boost)")
    if "NO_SOCIALS" in f:
        parts.append("keine Website/X/Telegram eingetragen")
    elif t.get("socials"):
        parts.append(f"{t['socials']} Links eingetragen (Website/X/Telegram)")
    if "COPYCAT" in f:
        parts.append("gleicher Name wie ein anderer Coin (Nachahmer?)")
    if "CURVE" in f:
        parts.append("noch auf der pump.fun-Kurve")
    if "dev_pct" in t:
        parts.append(f"Ersteller hält {t['dev_pct']} %")
    if t.get("dev_exited_cto"):
        parts.append("Ersteller hat verkauft, aber CTO")
    return ("; ".join(parts) or "nichts Besonderes") + ". (Ohne X-/Websuche: Links selbst ansehen.)"


def stimmung(t: dict, s=None, growth=None) -> str:
    parts = []
    if s is not None and s.mentions:
        h = max(0.25, (s.last_ts - s.first_ts) / 3600)
        parts.append(f"{s.mentions / h:.1f} Erwähnungen/h in deinen Gruppen")
    if growth:
        first, last, h = growth
        if h >= 0.05 and first:
            parts.append(f"Holder {first}→{last} ({(last - first) / first * 100:+.0f} % in {h:.1f} h)")
    elif t.get("holders"):
        parts.append(f"{t['holders']} Holder")
    if t["buys1h"] + t["sells1h"]:
        parts.append(f"Käufe/Verkäufe 1h {t['buys1h']:.0f}/{t['sells1h']:.0f}")
    w = t.get("wallets")
    if w:
        parts.append(f"{w['traders']} echte Wallets in der Stichprobe")
    if "BOT_TX" in t["flags"]:
        parts.append("Volumen-Bots aktiv")
    return ", ".join(parts) + "." if parts else "keine Daten."


def plan(t: dict, rules: dict = RULES) -> dict:
    px = t.get("price") or 0.0
    fee = rules["fee_pct"] / 100
    risk = rules["stop"] / 100 + 2 * fee          # what a stop really costs
    reward = rules["target"] / 100 - 2 * fee      # what the target really brings
    return {"entry": px, "stop_px": px * (1 - rules["stop"] / 100), "target_px": px * (1 + rules["target"] / 100),
            "rr": reward / risk if risk > 0 else 0.0, "risk_frac": risk}


def charts(t: dict, p: dict, rules: dict = RULES) -> str:
    sim = t.get("sim") or {}
    chance = mc.sim_verdict(sim).split(":")[0] if sim and not sim.get("error") else "kein Chancen-Check"
    return (f"1h {t['ch1h']:+.0f} % | 6h {t['ch6h']:+.0f} % | 24h {t['ch24']:+.0f} %. "
            f"Plan: Einstieg {fmt_px(p['entry'])} $, Stop -{rules['stop']:g} % ({fmt_px(p['stop_px'])}), "
            f"Ziel +{rules['target']:g} % ({fmt_px(p['target_px'])}), Chance:Risiko nach Gebühren "
            f"{p['rr']:.1f}:1. Chancen-Check: {chance}.")


def size(equity: float, p: dict, rules: dict = RULES) -> float:
    """The hard money rule. No bot can change it."""
    if p["risk_frac"] <= 0:
        return 0.0
    by_risk = equity * rules["risk_pct"] / 100 / p["risk_frac"]
    by_cap = equity * rules["max_pos_pct"] / 100
    return round(max(0.0, min(by_risk, by_cap)), 2)


def risk_check(t: dict, p: dict, book: "Book", max_risk: int, rules: dict = RULES) -> tuple[bool, str, float]:
    fails = []
    hard = sorted(HARD & set(t["flags"]))
    if hard:
        fails.append("harte Warnsignale " + ",".join(hard))
    if t["risk"] >= max_risk:
        fails.append(f"Risiko {t['risk']} ≥ {max_risk}")
    if t["liq"] < rules["min_liq"]:
        fails.append(f"Liquidität unter {mc.money(rules['min_liq'])}$ (Ausstieg schwierig)")
    if not p["entry"]:
        fails.append("kein Preis")
    if p["rr"] < rules["min_rr"]:
        fails.append(f"Chance:Risiko unter {rules['min_rr']:g}:1")
    if t["mint"] in book.held():
        fails.append("schon im Übungsdepot")
    if len(book.held()) >= rules["max_open"]:
        fails.append(f"schon {rules['max_open']} offene Positionen")
    eq = book.equity()
    amount = size(eq, p, rules)
    if fails:
        return False, "FAIL – " + "; ".join(fails) + ".", 0.0
    return True, (f"PASS – Größe {amount:.2f} $ ({amount / eq * 100:.1f} % vom Übungskonto {usd(eq)} $), "
                  f"max. Verlust {amount * p['risk_frac']:.2f} $ ({rules['risk_pct']:g} %)."), amount


def objections(t: dict, growth=None, s=None) -> tuple[list[str], list[str]]:
    """(strong, medium) reasons this trade could fail."""
    f = set(t["flags"])
    strong, medium = [], []
    sim = t.get("sim") or {}
    sv = mc.sim_verdict(sim) if sim and not sim.get("error") else ""
    if sv.startswith("eher ungünstig"):
        strong.append("Chancen-Check eher ungünstig: in der Vergangenheit kam meist zuerst der Stop")
    if "LATE" in f or t["ch6h"] > 200:
        strong.append("der Pump ist schon gelaufen, wer jetzt kauft, ist der Ausstieg der Frühen")
    if "SELLERS" in f:
        strong.append("deutlich mehr Verkäufer als Käufer")
    if t.get("holders") and t["holders"] < 100:
        strong.append(f"nur {t['holders']} Holder")
    if t.get("top10_pct", 0) > 40:
        strong.append(f"Top 10 halten {t['top10_pct']} %")
    if t.get("dev_pct", 0) > 10:
        strong.append(f"Ersteller hält noch {t['dev_pct']} %")
    if growth and growth[2] >= 0.5 and growth[1] < growth[0]:
        strong.append("Holder werden weniger")
    if "THIN_LIQ" in f:
        strong.append("dünne Liquidität im Verhältnis zur MCap")
    if "BOT_TX" in f:
        medium.append("Volumen kommt von Bots, echtes Interesse unklar")
    if sim.get("error"):
        medium.append("zu wenig Kursdaten für den Chancen-Check")
    elif sv.startswith("etwa ausgeglichen") or sv.startswith("unklar"):
        medium.append("Chancen-Check sagt Münzwurf")
    if "NEW" in f:
        medium.append("jünger als 2 h")
    if s is not None and s.senders and len(s.senders) < 3:
        medium.append(f"nur {len(s.senders)} Leute posten ihn (Eigenwerbung?)")
    if "NO_SOCIALS" in f:
        medium.append("keine Socials")
    if "BOOSTED" in f:
        medium.append("bezahlte Werbung")
    if "COPYCAT" in f:
        medium.append("Nachahmer-Name")
    if 30 < t.get("top10_pct", 0) <= 40:
        medium.append(f"Top 10 halten {t['top10_pct']} %")
    if "clusters" not in t:
        medium.append("Cluster nicht geprüft")
    if t["ch1h"] < -10:
        medium.append("fällt in der letzten Stunde")
    return strong, medium


def skeptic(t: dict, growth=None, s=None) -> tuple[str, str]:
    strong, medium = objections(t, growth, s)
    if strong:
        vote, why = "SKIP", strong[0] + (f" (+{len(strong) + len(medium) - 1} weitere Punkte)"
                                          if len(strong) + len(medium) > 1 else "")
    elif len(medium) >= 2:
        vote, why = "WAIT", "; ".join(medium[:3])
    elif medium:
        vote, why = "BUY", "nur ein schwacher Einwand: " + medium[0]
    else:
        vote, why = "BUY", "ich finde keinen guten Grund dagegen, und das macht mich misstrauisch"
    return vote, f"{why}. Stimme: {vote}."


def chief(ok: bool, vote: str) -> tuple[str, str]:
    if not ok:
        return "SKIP", "SKIP – der Risiko-Check ist durchgefallen, darüber diskutieren wir nicht."
    if vote == "SKIP":
        return "SKIP", "SKIP – der Skeptiker hat einen starken Einwand."
    if vote == "WAIT":
        return "WAIT", "WAIT – zu viele offene Fragen. Die meisten Runden enden ohne Trade, das ist gut so."
    return "BUY", "BUY (nur Übungsgeld) – Risiko bestanden und der Skeptiker hat nur schwache Einwände."


def meeting(t: dict, book: "Book", s=None, growth=None, max_risk: int = 30, rules: dict = RULES) -> dict:
    p = plan(t, rules)
    ok, risk_line, amount = risk_check(t, p, book, max_risk, rules)
    vote, skep_line = skeptic(t, growth, s)
    decision, chief_line = chief(ok, vote)
    lines = [
        f"🏦 Trading Desk – {t['symbol']}",
        f"🔭 Scout: {scout(t, s)}",
        f"📰 Infos: {infos(t)}",
        f"💬 Stimmung: {stimmung(t, s, growth)}",
        f"📊 Charts: {charts(t, p, rules)}",
        f"🛡 Risiko: {risk_line}",
        f"🤨 Skeptiker: {skep_line}",
        f"🎩 Chef: {chief_line}",
    ]
    note = book.add(t, decision, p, amount if decision == "BUY" else 0.0, rules)
    if note:
        lines.append(f"📒 Logbuch: {note}")
    lines += [t["mint"], t.get("url", ""), "Kein Finanzrat. Der Desk kauft nie echt, alles ist Übungsgeld."]
    return {"decision": decision, "text": "\n".join(x for x in lines if x), "amount": amount, "plan": p}


# ------------------------------------------------------------------ paper trading logbook

def gecko_price(mint: str) -> float:
    try:
        d = mc.get_json(GECKO_PRICE.format(mint=mint)) or {}
        return float(((d.get("data") or {}).get("attributes") or {}).get("token_prices", {}).get(mint) or 0)
    except Exception:
        return 0.0


class Book:
    """desk.json: every desk decision, BUY with play money, WAIT/SKIP only as 'what if'."""

    def __init__(self, path: Path | None = None, money: float = RULES["money"], price_of=None):
        self.path = path
        self.price_of = price_of or gecko_price
        self.data = {"money": money, "created": time.time(), "sol_start": 0.0, "trades": [], "report_day": ""}
        if path and path.exists():
            try:
                self.data.update(json.loads(path.read_text()))
            except ValueError:
                pass

    def save(self) -> None:
        if self.path:
            self.path.write_text(json.dumps(self.data, indent=1))

    @property
    def trades(self) -> list[dict]:
        return self.data["trades"]

    def held(self) -> set[str]:
        return {x["mint"] for x in self.trades if x["decision"] == "BUY" and x["status"] == "open"}

    def equity(self) -> float:
        return self.data["money"] + sum(x.get("pnl", 0.0) for x in self.trades
                                        if x["decision"] == "BUY" and x["status"] != "open")

    def add(self, t: dict, decision: str, p: dict, amount: float, rules: dict = RULES,
            now: float | None = None) -> str:
        if not p["entry"]:
            return ""
        if any(x["mint"] == t["mint"] and x["status"] == "open" for x in self.trades):
            return "schon im Logbuch, wird weiter verfolgt."
        if not self.data.get("sol_start"):  # to compare the desk with simply holding SOL
            self.data["sol_start"] = self.price_of(SOL)
        self.trades.append({
            "mint": t["mint"], "symbol": t["symbol"], "pool": (t.get("pairs") or [""])[0],
            "ts": now or time.time(), "decision": decision, "entry": p["entry"],
            "stop_px": p["stop_px"], "target_px": p["target_px"], "hours": rules["hours"],
            "fee_pct": rules["fee_pct"], "amount": amount, "status": "open",
        })
        self.save()
        if decision == "BUY":
            return (f"Übungskauf {amount:.2f} $ zu {fmt_px(p['entry'])} $. Ich melde, wenn Stop, Ziel oder "
                    f"{rules['hours']:g} h erreicht sind.")
        return f"als {decision} notiert. Später sehen wir, ob das richtig war."

    @staticmethod
    def settle(x: dict, bars, now: float) -> bool:
        """Close trade x if stop/target was hit in the candles or the time is up. True if closed."""
        end = x["ts"] + x["hours"] * 3600
        after = [b for b in bars if x["ts"] < b[0] <= end]
        kind, px = "open", x["entry"]
        for _, o, h, l, c in after:
            if l <= x["stop_px"]:  # a candle that opens below the stop fills at its open (gap down)
                kind, px = "stop", min(x["stop_px"], o)
                break
            if h >= x["target_px"]:
                kind, px = "target", max(x["target_px"], o)
                break
        if kind == "open":
            if after:
                x["last_px"] = after[-1][4]
            if now < end or not after:
                return False
            kind, px = "timeout", after[-1][4]
        fee = x["fee_pct"] / 100
        x["status"], x["exit_px"] = kind, px
        x["exit_ts"] = min(now, end)
        x["ret"] = px / x["entry"] * (1 - fee) / (1 + fee) - 1
        x["pnl"] = round(x["amount"] * x["ret"], 2)
        return True

    def update(self, now: float | None = None, bars_of=None, pause: float = 2.5) -> list[dict]:
        """Check open trades against GeckoTerminal 5-min candles. Returns the BUY trades just closed."""
        now = now or time.time()
        bars_of = bars_of or mc.gecko_bars
        closed = []
        cache: dict[str, list] = {}
        for x in [x for x in self.trades if x["status"] == "open"]:
            if not x.get("pool"):
                continue
            if x["pool"] not in cache:
                try:
                    cache[x["pool"]] = bars_of(x["pool"])
                except Exception:
                    cache[x["pool"]] = []
                if pause:
                    time.sleep(pause)  # GeckoTerminal allows about 30 calls per minute
            if self.settle(x, cache[x["pool"]], now) and x["decision"] == "BUY":
                closed.append(x)
        self.save()
        return closed

    def sol_change(self) -> float | None:
        now = self.price_of(SOL)
        if not self.data.get("sol_start"):
            self.data["sol_start"] = now
            self.save()
        start = self.data["sol_start"]
        return (now / start - 1) if start and now else None


def closed_text(x: dict) -> str:
    what = {"target": "Ziel erreicht", "stop": "Stop ausgelöst", "timeout": "Zeit abgelaufen"}[x["status"]]
    return (f"📒 Übungstrade {x['symbol']}: {what}, {x['ret']:+.0%} nach Gebühren ({x['pnl']:+.2f} $). "
            f"Kein echtes Geld.")


def stats(trades: list[dict]) -> dict:
    rets = [x["ret"] for x in trades]
    wins = [r for r in rets if r > 0]
    losses = [r for r in rets if r <= 0]
    streak = worst = 0
    for r in rets:
        streak = streak + 1 if r <= 0 else 0
        worst = max(worst, streak)
    n = len(rets)
    win_rate = len(wins) / n if n else 0.0
    avg_win = sum(wins) / len(wins) if wins else 0.0
    avg_loss = sum(losses) / len(losses) if losses else 0.0
    return {"n": n, "win_rate": win_rate, "avg_win": avg_win, "avg_loss": avg_loss,
            "expectancy": win_rate * avg_win + (1 - win_rate) * avg_loss, "worst_streak": worst}


def report(book: Book, sol: float | None = None) -> str:
    tr = book.trades
    buys = [x for x in tr if x["decision"] == "BUY" and x["status"] != "open"]
    start = book.data["money"]
    eq = book.equity()
    since = time.strftime("%d.%m.", time.localtime(book.data["created"]))
    lines = [f"📒 Trading-Desk-Logbuch seit {since} (nur Übungsgeld)",
             f"Konto: {usd(eq, 2)} $ (Start {usd(start)} $, {eq / start - 1:+.1%})"
             + (f" | SOL einfach halten: {sol:+.1%}" if sol is not None else "")]
    s = stats(buys)
    open_buys = [x for x in tr if x["decision"] == "BUY" and x["status"] == "open"]
    if s["n"]:
        lines.append(f"BUY-Trades: {s['n']} abgeschlossen, {len(open_buys)} offen | Treffer {s['win_rate']:.0%} | "
                     f"Ø Gewinn {s['avg_win']:+.0%} | Ø Verlust {s['avg_loss']:+.0%} | "
                     f"Erwartung pro Trade {s['expectancy']:+.1%} | längste Verlustserie {s['worst_streak']}")
    else:
        lines.append(f"BUY-Trades: noch keiner abgeschlossen, {len(open_buys)} offen.")
    for d, label in (("WAIT", "WAIT"), ("SKIP", "SKIP")):
        done = [x for x in tr if x["decision"] == d and x["status"] != "open"]
        if not done:
            continue
        hit = sum(x["status"] == "target" for x in done)
        stop = sum(x["status"] == "stop" for x in done)
        avg = sum(x["ret"] for x in done) / len(done)
        right = "der Desk lag richtig" if avg <= 0 else "da wäre was drin gewesen"
        lines.append(f"{label} ({len(done)}, wenn man doch gekauft hätte): Ziel {hit}, Stop {stop}, "
                     f"Ø {avg:+.0%} → {right}")
    lines.append(f"Hürde vor echtem Geld: 50 Trades (jetzt {s['n']}), Erwartung > 0 "
                 f"({'ja' if s['n'] and s['expectancy'] > 0 else 'nein'}), besser als SOL halten "
                 f"({'ja' if sol is not None and s['n'] and eq / start - 1 > sol else 'nein'}).")
    lines.append("Kein Finanzrat. Vergangene Übungstrades sagen nichts sicher über die Zukunft.")
    return "\n".join(lines)


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description="Trading-Desk-Logbuch anzeigen (nur Übungsgeld)")
    ap.add_argument("--update", action="store_true", help="offene Übungstrades zuerst mit den Kursen abgleichen")
    ap.add_argument("--file", default=str(HERE / "desk.json"))
    ap.add_argument("--html", action="store_true", help="Dashboard desk.html erzeugen und öffnen")
    a = ap.parse_args(argv)
    book = Book(Path(a.file))
    if not book.trades:
        print("Das Logbuch ist noch leer: es füllt sich, sobald tgscan Coins genau prüft.")
        return
    if a.update:
        print("Gleiche offene Übungstrades mit den Kursen ab …", flush=True)
        for x in book.update():
            print(closed_text(x))
    sol = book.sol_change()
    print(report(book, sol))
    if a.html:
        out = write_dashboard(book, sol)
        print(f"Dashboard gespeichert: {out}")
        if shutil.which("termux-open"):
            subprocess.run(["termux-open", str(out)], check=False)
        else:
            print("Öffne die Datei im Browser (auf dem Handy: termux-open desk.html).")


def write_dashboard(book: "Book", sol: float | None = None, path: Path | None = None) -> Path:
    import dashboard
    path = path or (book.path.parent if book.path else HERE) / "desk.html"
    path.write_text(dashboard.build(book, sol), encoding="utf-8")
    return path


if __name__ == "__main__":
    main()
