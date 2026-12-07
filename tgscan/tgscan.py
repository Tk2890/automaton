#!/usr/bin/env python3
"""tgscan: find Solana coins that several of *your* Telegram groups talk about.

Runs on your own phone/PC with your own Telegram account (read-only):
it reads group and channel messages you already receive, pulls out Solana
contract addresses, counts in how many different groups each one shows up,
checks them with memecheck and sends a short report to your "Saved Messages".

It never writes into groups, never joins anything, never opens links and never
trades. Private chats are ignored.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import re
import shutil
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "memecheck"))
import memecheck as mc  # noqa: E402

B58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
CANDIDATE_RE = re.compile(r"(?<![1-9A-HJ-NP-Za-km-z])[1-9A-HJ-NP-Za-km-z]{32,44}(?![1-9A-HJ-NP-Za-km-z])")


def b58_len(s: str) -> int:
    """Length in bytes of a base58 string, -1 if it is not valid base58."""
    n = 0
    for ch in s:
        i = B58.find(ch)
        if i < 0:
            return -1
        n = n * 58 + i
    zeros = len(s) - len(s.lstrip("1"))
    return zeros + (n.bit_length() + 7) // 8


def extract_mints(text: str) -> list[str]:
    """Solana addresses in a message (plain or inside dexscreener/pump.fun/... links)."""
    out = []
    for m in CANDIDATE_RE.findall(text or ""):
        if m in mc.SKIP or m in out:
            continue
        if b58_len(m) == 32:
            out.append(m)
    return out


@dataclass
class Seen:
    chats: dict[int, str] = field(default_factory=dict)  # chat id -> title
    senders: set[int] = field(default_factory=set)
    mentions: int = 0
    first_ts: float = 0.0
    first_chat: str = ""
    last_ts: float = 0.0


class Tracker:
    """Mentions per mint inside a sliding time window."""

    def __init__(self, window_h: float = 6, min_groups: int = 2):
        self.window = window_h * 3600
        self.min_groups = min_groups
        self.seen: dict[str, Seen] = {}
        self.reported: set[str] = set()

    def add(self, mint: str, chat_id: int, chat_title: str, ts: float, sender: int | None = None) -> bool:
        """Record a mention. True the first time the mint reaches min_groups groups."""
        s = self.seen.get(mint)
        if s is None or ts - s.last_ts > self.window:
            s = self.seen[mint] = Seen(first_ts=ts, first_chat=chat_title)
        s.chats[chat_id] = chat_title
        if sender:
            s.senders.add(sender)
        s.mentions += 1
        s.last_ts = max(s.last_ts, ts)
        s.first_ts = min(s.first_ts, ts)
        if len(s.chats) >= self.min_groups and mint not in self.reported:
            self.reported.add(mint)
            return True
        return False

    def ranking(self, now: float | None = None) -> list[tuple[str, Seen]]:
        now = now or time.time()
        live = [(m, s) for m, s in self.seen.items() if now - s.last_ts <= self.window]
        return sorted(live, key=lambda x: (-len(x[1].chats), -len(x[1].senders), -x[1].mentions))


def pct(x: float) -> str:
    return f"{x:+.0f}%"


def report(t: dict, s: Seen) -> str:
    groups = ", ".join(list(s.chats.values())[:5]) + (" …" if len(s.chats) > 5 else "")
    lines = [
        f"🔎 {t['symbol']} – in {len(s.chats)} Gruppen, {s.mentions} Erwähnungen"
        + (f" von {len(s.senders)} Leuten" if s.senders else ""),
        f"Zuerst {time.strftime('%d.%m. %H:%M', time.localtime(s.first_ts))} in {s.first_chat}",
        f"Gruppen: {groups}",
        f"Alter {mc.age(t['age_h'])} | MCap {mc.money(t['mcap'])}$ | Liq {mc.money(t['liq'])}$",
        f"Kurs 1h {pct(t['ch1h'])} | 6h {pct(t['ch6h'])} | 24h {pct(t['ch24'])}",
        f"Käufe/Verkäufe 1h {t['buys1h']:.0f}/{t['sells1h']:.0f} | Vol 1h {mc.money(t['vol1h'])}$",
    ]
    w = t.get("wallets")
    if w:
        lines.append(f"Wallets (Stichprobe): {w['traders']} ({w['buyers']} Käufer / {w['sellers']} Verkäufer)")
    if "top10_pct" in t:
        lines.append(f"Holder: {t.get('holders', '?')} | Top 10 (ohne Pool): {t['top10_pct']} %")
    if "dev_pct" in t:
        lines.append(f"Ersteller hält {t['dev_pct']} % (Start: {t.get('dev_initial_pct', '?')} %)")
    lines.append(f"Risiko {mc.verdict(t['risk'])} {t['risk']}/100: {', '.join(t['flags']) or 'keine Flags'}")
    lines.append(t["mint"])
    lines.append(t["url"])
    lines.append("Kein Finanzrat. Holder auf quantumorb.app prüfen.")
    return "\n".join(lines)


class Checker:
    """memecheck with the free public RPC (slow, so only for shortlisted mints)."""

    def __init__(self, deep: bool = True):
        url = mc.rpc_url(mc.helius_key())
        self.chain = mc.Chain(url) if deep else None
        self.wallets = mc.RpcWallets(url, sample=40) if deep else None

    def market(self, mints: list[str]) -> list[dict]:
        rows = []
        for i in range(0, len(mints), 30):
            rows += mc.analyze(mints[i:i + 30], set(), None)
        return [t for t in rows if not mc.established(t)]

    def deep(self, mint: str) -> dict | None:
        rows = mc.analyze([mint], set(mc.boosted_mints()), self.chain, self.wallets, cto=mc.cto_mints())
        return rows[0] if rows else None


def is_good(t: dict, max_risk: int) -> bool:
    bad = {"RUG", "DUMPING", "WASH", "BOTSPAM", "MINT_AUTH", "FREEZE", "BUNDLED", "BOT_WALLETS", "BOT_TX"}
    return t["risk"] < max_risk and not bad & set(t["flags"])


def summary_text(results: list[dict], tracker: Tracker, max_risk: int = 30) -> str:
    """Compact, copy-friendly summary of the deep-checked coins (one block per coin)."""
    lines = [f"tgscan {time.strftime('%d.%m. %H:%M')} – {len(results)} Coins genau geprüft"]
    for r in sorted(results, key=lambda r: r["risk"]):
        s = tracker.seen.get(r["mint"])
        ok = "✅" if is_good(r, max_risk) else "❌"
        w = r.get("wallets") or {}
        parts = [
            f"{ok} {r['symbol']}",
            f"Risiko {r['risk']} {','.join(r['flags']) or '-'}",
            f"Alter {mc.age(r['age_h'])}",
            f"MCap {mc.money(r['mcap'])} Liq {mc.money(r['liq'])}",
            f"1h {pct(r['ch1h'])} 6h {pct(r['ch6h'])} 24h {pct(r['ch24'])}",
            f"K/V1h {r['buys1h']:.0f}/{r['sells1h']:.0f} Vol1h {mc.money(r['vol1h'])}",
        ]
        if w:
            parts.append(f"Wallets {w['traders']} ({w['buyers']}K/{w['sellers']}V)")
        if "top10_pct" in r:
            parts.append(f"Holder {r.get('holders', '?')} Top10 {r['top10_pct']}%")
        if "dev_pct" in r:
            parts.append(f"Dev {r['dev_pct']}% (Start {r.get('dev_initial_pct', '?')}%)")
        if s:
            parts.append(f"Gruppen {len(s.chats)} Leute {len(s.senders)} Erw {s.mentions}")
        lines.append(" | ".join(parts))
        lines.append(r["mint"])
    return "\n".join(lines)


def copy_to_clipboard(text: str) -> bool:
    """Termux (needs the Termux:API app) – silently skipped elsewhere."""
    if not shutil.which("termux-clipboard-set"):
        return False
    try:
        import subprocess
        subprocess.run(["termux-clipboard-set"], input=text.encode(), timeout=10, check=True)
        return True
    except Exception:
        return False


# ------------------------------------------------------------------ telegram

def load_config() -> dict:
    cfg = {}
    p = HERE / "config.json"
    if p.exists():
        cfg = json.loads(p.read_text())
    cfg["api_id"] = int(os.environ.get("TG_API_ID") or cfg.get("api_id") or 0)
    cfg["api_hash"] = os.environ.get("TG_API_HASH") or cfg.get("api_hash") or ""
    if not cfg["api_id"] or not cfg["api_hash"]:
        sys.exit("api_id und api_hash fehlen: siehe README (my.telegram.org), dann config.json anlegen.")
    return cfg


def chat_allowed(title: str, cfg: dict) -> bool:
    t = (title or "").lower()
    only = [x.lower() for x in cfg.get("only_groups") or []]
    ignore = [x.lower() for x in cfg.get("ignore_groups") or []]
    if only and not any(x in t for x in only):
        return False
    return not any(x in t for x in ignore)


def make_client(cfg: dict):
    try:
        from telethon import TelegramClient
    except ImportError:
        sys.exit("Telethon fehlt: pip install telethon")
    session = str(HERE / "tgscan")
    client = TelegramClient(session, cfg["api_id"], cfg["api_hash"])
    return client


async def scan_history(client, cfg: dict, tracker: Tracker, hours: float, per_chat: int) -> None:
    cutoff = time.time() - hours * 3600
    start = time.time()
    print(f"Lade deine Chat-Liste … (Verlauf der letzten {hours:g} h)", flush=True)
    dialogs = [d async for d in client.iter_dialogs()]
    chats = [d for d in dialogs if (d.is_group or d.is_channel) and chat_allowed(d.name, cfg)]
    active = [d for d in chats if d.date and d.date.timestamp() >= cutoff]
    print(f"{len(dialogs)} Chats, davon {len(chats)} Gruppen/Kanäle, {len(active)} mit neuen Nachrichten. "
          f"Lese …", flush=True)
    for i, d in enumerate(active, 1):
        found_before = len(tracker.seen)
        n_msgs = n_addr = 0
        try:
            async for msg in client.iter_messages(d, limit=per_chat):
                ts = msg.date.timestamp()
                if ts < cutoff:
                    break
                n_msgs += 1
                for m in extract_mints(msg.message or ""):
                    n_addr += 1
                    tracker.add(m, d.id, d.name, ts, msg.sender_id)
        except Exception as e:  # no access, deleted, flood wait ...
            print(f"  ! {d.name[:30]}: {str(e)[:80]}", flush=True)
            continue
        new = len(tracker.seen) - found_before
        print(f"  [{i}/{len(active)}] {d.name[:30]:30} {n_msgs:>4} Nachr., {n_addr:>3} Adressen"
              + (f" ({new} neu)" if new else ""), flush=True)
    print(f"Fertig nach {time.time() - start:.0f} s: {len(active)} Gruppen/Kanäle gelesen, "
          f"{len(tracker.seen)} verschiedene Adressen gefunden. Prüfe Marktdaten …", flush=True)


def print_ranking(tracker: Tracker, checker: Checker, top: int, max_risk: int) -> list[tuple[dict, Seen]]:
    ranked = tracker.ranking()
    by_mint = dict(ranked)
    rows = {t["mint"]: t for t in checker.market([m for m, _ in ranked[:150]])}
    good = []
    narrow = shutil.get_terminal_size((100, 20)).columns < 90  # phone
    if narrow:
        print("\nCoin          Grp/Pers/Erw  MCap   Liq\n   1h / 6h   K/V 1h   Risiko Flags")
    else:
        print(f"\n{'Coin':12} {'Grp':>3} {'Pers':>4} {'Erw':>4} {'MCap':>6} {'Liq':>6} {'1h':>6} {'6h':>6} "
              f"{'K/V 1h':>9}  Risiko / Flags")
    shown = 0
    for m, s in ranked:
        t = rows.get(m)
        if not t:
            continue
        shown += 1
        if shown <= top:
            bs = f"{t['buys1h']:.0f}/{t['sells1h']:.0f}"
            flags = ",".join(t["flags"])
            if narrow:
                print(f"{t['symbol'][:12]:12} {len(s.chats):>3}/{len(s.senders)}/{s.mentions:<4} "
                      f"{mc.money(t['mcap']):>5} {mc.money(t['liq']):>5}\n"
                      f"   {pct(t['ch1h'])} / {pct(t['ch6h'])}  {bs}  {t['risk']} {flags}")
            else:
                print(f"{t['symbol'][:12]:12} {len(s.chats):>3} {len(s.senders):>4} {s.mentions:>4} "
                      f"{mc.money(t['mcap']):>6} {mc.money(t['liq']):>6} {pct(t['ch1h']):>6} {pct(t['ch6h']):>6} "
                      f"{bs:>9}  {t['risk']:>3} {flags}")
        if len(s.chats) >= tracker.min_groups and is_good(t, max_risk):
            good.append((t, by_mint[m]))
    if not shown:
        print("Keine der gefundenen Adressen hat ein Handelspaar auf DexScreener.")
    return good


async def run(a, cfg: dict) -> None:
    from telethon import events

    tracker = Tracker(window_h=a.window, min_groups=a.min_groups)
    checker = Checker(deep=not a.fast)
    client = make_client(cfg)
    print("Verbinde mit Telegram …", flush=True)
    await client.start()  # asks for phone number and login code on first run, in this terminal
    me = await client.get_me()
    print(f"Eingeloggt als {me.first_name or me.username}.", flush=True)
    try:
        os.chmod(HERE / "tgscan.session", 0o600)
    except OSError:
        pass
    loop = asyncio.get_running_loop()

    async def deep_and_send(mint: str, s: Seen, prefix: str = "") -> None:
        t = await loop.run_in_executor(None, checker.deep, mint)
        if not t or mc.established(t):
            return None
        text = report(t, s)
        print("\n" + text, flush=True)
        if is_good(t, a.max_risk) and not a.no_send:
            await client.send_message("me", prefix + text, link_preview=False)
        return t

    await scan_history(client, cfg, tracker, a.hours, a.per_chat)
    good = await loop.run_in_executor(None, print_ranking, tracker, checker, a.top, a.max_risk)
    todo = good[:a.deep]
    print(f"\n{len(good)} Coins ohne harte Warnsignale in {a.min_groups}+ Gruppen, prüfe die besten "
          f"{len(todo)} genau (je ca. 30 s) …", flush=True)
    results = []
    for i, (t, s) in enumerate(todo, 1):
        tracker.reported.add(t["mint"])
        print(f"\n[{i}/{len(todo)}] {t['symbol']} …", flush=True)
        results.append(await deep_and_send(t["mint"], s, "📜 Aus dem Verlauf\n"))
    results = [r for r in results if r]
    if results:
        text = summary_text(results, tracker, a.max_risk)
        print("\n" + text, flush=True)
        out = HERE / "ergebnis.txt"
        out.write_text(text + "\n", encoding="utf-8")
        where = [f"gespeichert in {out}"]
        if copy_to_clipboard(text):
            where.append("in die Zwischenablage kopiert")
        if not a.no_send:
            await client.send_message("me", text, link_preview=False)
            where.append("an deine Gespeicherten Nachrichten geschickt")
        print("Ergebnis " + ", ".join(where) + ".", flush=True)
    if a.once:
        await client.disconnect()
        return

    print(f"\nLive: warte auf Adressen, die in {a.min_groups}+ Gruppen auftauchen (Strg+C zum Beenden) …", flush=True)

    @client.on(events.NewMessage(incoming=True))
    async def on_msg(ev):
        if ev.is_private:
            return
        chat = await ev.get_chat()
        title = getattr(chat, "title", "") or ""
        if not chat_allowed(title, cfg):
            return
        for m in extract_mints(ev.raw_text or ""):
            if tracker.add(m, ev.chat_id, title, ev.message.date.timestamp(), ev.sender_id):
                asyncio.create_task(deep_and_send(m, tracker.seen[m], "🚨 Neu in mehreren Gruppen\n"))

    await client.run_until_disconnected()


def main(argv=None) -> None:
    p = argparse.ArgumentParser(description="Coins finden, über die mehrere deiner Telegram-Gruppen reden")
    p.add_argument("--hours", type=float, default=6, help="so viele Stunden Verlauf lesen (Standard 6)")
    p.add_argument("--per-chat", type=int, default=400, help="höchstens so viele Nachrichten pro Gruppe")
    p.add_argument("--min-groups", type=int, default=2, help="ab so vielen Gruppen melden (Standard 2)")
    p.add_argument("--window", type=float, default=6, help="Zeitfenster für das Zählen in Stunden")
    p.add_argument("--max-risk", type=int, default=30, help="nur Coins unter diesem Risiko melden")
    p.add_argument("--top", type=int, default=20, help="so viele Zeilen in der Tabelle")
    p.add_argument("--deep", type=int, default=10, help="so viele Verlaufs-Treffer genau prüfen (Standard 10)")
    p.add_argument("--once", action="store_true", help="nur Verlauf auswerten, nicht live weiterlaufen")
    p.add_argument("--fast", action="store_true", help="ohne Start- und Wallet-Check (schneller)")
    p.add_argument("--no-send", action="store_true", help="nichts an „Gespeicherte Nachrichten“ schicken")
    a = p.parse_args(argv)
    # Telethon logs flood waits ("Sleeping for 30s ...") as warnings: show them so a pause is visible
    logging.basicConfig(level=logging.WARNING, format="  ⏳ %(message)s")
    try:
        asyncio.run(run(a, load_config()))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
