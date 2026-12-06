"""
QLO, version without a domain: Pump.fun graduation scanner.

Based on https://github.com/gustaffsonKotte/qlo (MIT). The original needs a
public HTTPS server because Helius and Telegram push webhooks to it. This
version needs no domain and no open port. It connects out on its own:

  * graduations (migrations to PumpSwap) come in live through the free
    PumpPortal WebSocket (wss://pumpportal.fun/api/data, subscribeMigration)
  * how long the token sat on the bonding curve is measured over Solana RPC,
    exactly as in the original (getSignaturesForAddress, paging backwards).
    By default the FREE public endpoint is used, no account needed. A Helius key
    or any other RPC URL (rpc_url) is optional and only makes it faster.
  * Telegram is read by long polling (getUpdates) instead of a webhook

It runs on any computer with Python 3.10+ and an internet connection: a
laptop, a Raspberry Pi or a small VPS.

It never needs a wallet, a private key or a seed phrase. It only reads public data.

Run:
    python qlo.py
"""

from __future__ import annotations

import asyncio
import csv
import html
import json
import logging
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import websockets

BASE = Path(__file__).resolve().parent
CONFIG_PATH = Path(os.environ.get("QLO_CONFIG", BASE / "config.json"))
DATA_DIR = Path(os.environ.get("QLO_DATA", BASE / "data"))

PUMPPORTAL_WS = "wss://pumpportal.fun/api/data"
PUBLIC_RPC = "https://api.mainnet-beta.solana.com"
DEXSCREENER_TOKEN = "https://api.dexscreener.com/tokens/v1/solana/{mint}"
MINT_RE = re.compile(r"^[1-9A-HJ-NP-Za-km-z]{32,44}$")

log = logging.getLogger("qlo")


# ------------------------------------------------------------------ config

def load_config(path: Path = CONFIG_PATH) -> dict:
    if not path.exists():
        raise SystemExit(
            f"{path} fehlt. Kopiere config.example.json nach config.json und trage deine Keys ein."
        )
    cfg = json.loads(path.read_text(encoding="utf-8"))
    key = str(cfg.get("helius_key", "") or "")
    cfg["helius_key"] = "" if key.startswith("PUT_") else key
    url = str(cfg.get("rpc_url", "") or "")
    cfg["rpc_url"] = "" if url.startswith("PUT_") else url
    tok = str(cfg.get("tg_token", ""))
    if tok.startswith("PUT_"):
        cfg["tg_token"] = ""
    cfg["min_age_hours"] = float(cfg.get("min_age_hours", 6))
    cfg["channel"] = str(cfg.get("channel", "") or "")
    cfg["allowed_users"] = {str(u) for u in cfg.get("allowed_users", []) or []}
    return cfg


# ------------------------------------------------------------------- state

class State:
    """Everything shared between the threads, behind one lock."""

    def __init__(self, data_dir: Path):
        self.lock = threading.Lock()
        self.data_dir = data_dir
        data_dir.mkdir(parents=True, exist_ok=True)
        self.users_file = data_dir / "users.json"
        self.alerts_file = data_dir / "alerts.csv"
        self.users: dict[str, dict] = (
            json.loads(self.users_file.read_text(encoding="utf-8"))
            if self.users_file.exists() else {}
        )
        self.queue: list[tuple[str, float]] = []
        self.seen: dict[str, float] = {}
        self.stats = {"events": 0, "graduations": 0, "alerts": 0, "rpc": 0,
                      "started": int(time.time())}

    def save_users(self) -> None:
        tmp = self.users_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.users, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(self.users_file)

    def log_alert(self, mint: str, symbol: str, name: str, hours: float) -> None:
        new = not self.alerts_file.exists()
        with self.alerts_file.open("a", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            if new:
                w.writerow(["utc_time", "mint", "symbol", "name", "hours_on_curve"])
            w.writerow([time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime()),
                        mint, symbol, name, f"{hours:.2f}"])


# ---------------------------------------------------------------- telegram

class Telegram:
    def __init__(self, token: str):
        self.token = token

    def api(self, method: str, params: dict, timeout: float = 15) -> dict:
        if not self.token:
            return {"ok": False}
        url = f"https://api.telegram.org/bot{self.token}/{method}"
        data = urllib.parse.urlencode(params).encode()
        try:
            with urllib.request.urlopen(url, data, timeout=timeout) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            try:
                return json.loads(e.read())
            except Exception:
                return {"ok": False, "error_code": e.code}
        except Exception as e:  # network trouble: never log the URL (it has the token)
            log.warning("telegram %s: %s", method, type(e).__name__)
            return {"ok": False}

    def send(self, chat_id, text: str, buttons=None) -> dict:
        p = {"chat_id": chat_id, "text": text, "parse_mode": "HTML",
             "disable_web_page_preview": "true"}
        if buttons:
            p["reply_markup"] = json.dumps({"inline_keyboard": buttons})
        return self.api("sendMessage", p)


# --------------------------------------------------------------------- rpc

def rpc_url_for(cfg: dict) -> str:
    """rpc_url from config wins, then Helius with a key, else the free public endpoint."""
    if cfg.get("rpc_url"):
        return cfg["rpc_url"]
    if cfg.get("helius_key"):
        return f"https://mainnet.helius-rpc.com/?api-key={cfg['helius_key']}"
    return PUBLIC_RPC


class Rpc:
    def __init__(self, url: str, state: State):
        self.url = url
        self.state = state
        self.public = url == PUBLIC_RPC
        self.is_helius = "helius-rpc.com" in url

    def call(self, method: str, params):
        body = json.dumps({"jsonrpc": "2.0", "id": 1,
                           "method": method, "params": params}).encode()
        for attempt in range(4):
            req = urllib.request.Request(self.url, data=body, method="POST")
            req.add_header("Content-Type", "application/json")
            self.state.stats["rpc"] += 1
            try:
                with urllib.request.urlopen(req, timeout=25) as r:
                    out = json.loads(r.read())
            except urllib.error.HTTPError as e:
                if e.code == 429 and attempt < 3:  # public endpoint: rate limit, back off
                    time.sleep(2 ** (attempt + 1))
                    continue
                raise RuntimeError(f"rpc {method}: HTTP {e.code}") from None
            if self.public:
                time.sleep(0.15)  # stay politely under the public rate limit
            if "error" in out:
                raise RuntimeError(f"rpc {method}: {out['error'].get('message', 'error')}")
            return out
        raise RuntimeError(f"rpc {method}: rate limited")

    def age_minutes(self, mint: str, grad_ts: float, min_age_h: float) -> float | None:
        """How long the token lived before graduating.

        Pages signatures backwards and stops as soon as one is older than the
        threshold, so old tokens cost one or two calls instead of twelve.
        """
        cutoff = grad_ts - min_age_h * 3600
        before = None
        oldest = grad_ts
        for _ in range(20):
            opts = {"limit": 1000}
            if before:
                opts["before"] = before
            try:
                res = self.call("getSignaturesForAddress", [mint, opts]).get("result") or []
            except Exception as e:
                log.warning("age %s: %s", mint, e if isinstance(e, RuntimeError) else type(e).__name__)
                return None
            if not res:
                break
            bt = res[-1].get("blockTime")
            if bt:
                oldest = bt
                if bt < cutoff:
                    return (grad_ts - bt) / 60
            before = res[-1]["signature"]
            if len(res) < 1000:
                break
        return (grad_ts - oldest) / 60

    def token_meta(self, mint: str) -> tuple[str, str]:
        """Symbol and name. Free: pump.fun tokens carry them on chain (Token-2022
        metadata extension); older tokens fall back to DexScreener."""
        if self.is_helius:
            try:
                a = self.call("getAsset", {"id": mint}).get("result") or {}
                md = (a.get("content") or {}).get("metadata") or {}
                if md.get("symbol"):
                    return str(md.get("symbol", "")), str(md.get("name", ""))
            except Exception:
                pass
        try:
            acc = self.call("getAccountInfo", [mint, {"encoding": "jsonParsed"}]).get("result") or {}
            info = (((acc.get("value") or {}).get("data") or {}).get("parsed") or {}).get("info") or {}
            for ext in info.get("extensions") or []:
                if ext.get("extension") == "tokenMetadata":
                    st = ext.get("state") or {}
                    if st.get("symbol"):
                        return str(st.get("symbol", "")), str(st.get("name", ""))
        except Exception:
            pass
        try:
            req = urllib.request.Request(DEXSCREENER_TOKEN.format(mint=mint),
                                         headers={"Accept": "application/json", "User-Agent": "qlo"})
            with urllib.request.urlopen(req, timeout=15) as r:
                pairs = json.loads(r.read()) or []
            for p in pairs:
                bt = p.get("baseToken") or {}
                if bt.get("address") == mint:
                    return str(bt.get("symbol", "")), str(bt.get("name", ""))
        except Exception:
            pass
        return "", ""


# ------------------------------------------------------------------ alerts

def keyboard(mint: str):
    return [[
        {"text": "Pump.fun", "url": f"https://pump.fun/coin/{mint}"},
        {"text": "DexScreener", "url": f"https://dexscreener.com/solana/{mint}"},
    ], [
        {"text": "Axiom", "url": f"https://axiom.trade/t/{mint}"},
        {"text": "Solscan", "url": f"https://solscan.io/token/{mint}"},
    ]]


def build(mint: str, symbol: str, name: str, mins: float) -> str:
    # Token names are chosen by the creator: escape them so they cannot inject HTML.
    hours = mins / 60
    age = f"{hours:.1f} h" if hours < 48 else f"{hours / 24:.1f} d"
    sym, nm = html.escape(symbol[:32]), html.escape(name[:64])
    title = f"${sym}" + (f" — {nm}" if nm and nm != sym else "")
    return "\n".join([
        "\U0001F40C <b>SLOW GRADUATION</b>",
        "",
        title if sym else "<i>unnamed</i>",
        "",
        f"<code>Time on curve   {age}</code>",
        "<code>Median token    0.3 h</code>",
        "",
        "<b>Contract</b>",
        f"<code>{mint}</code>",
        "",
        "<i>Kein Kaufsignal. Chart, Holder und Liquidität selbst prüfen.</i>",
    ])


# --------------------------------------------------------------------- app

class App:
    def __init__(self, cfg: dict, state: State | None = None):
        self.cfg = cfg
        self.state = state or State(DATA_DIR)
        self.tg = Telegram(cfg["tg_token"])
        self.rpc = Rpc(rpc_url_for(cfg), self.state)
        self.min_age_h = cfg["min_age_hours"]
        self.channel = cfg["channel"]
        self.allowed = cfg["allowed_users"]

    # ---- membership / access

    def is_member(self, user_id: str) -> bool:
        if self.allowed and str(user_id) not in self.allowed:
            return False
        if not self.channel:
            return True
        r = self.tg.api("getChatMember", {"chat_id": self.channel, "user_id": user_id})
        if not r.get("ok"):
            return False
        return r["result"].get("status") in ("creator", "administrator", "member")

    # ---- broadcast

    def broadcast(self, text: str, buttons=None) -> None:
        print("\n" + re.sub(r"<[^>]+>", "", html.unescape(text)) + "\n", flush=True)
        if not self.tg.token:
            return
        now = time.time()
        sent = dropped = 0
        with self.state.lock:
            users = list(self.state.users.items())
        for uid, u in users:
            if now - u.get("checked", 0) > 21600:
                u["member"] = self.is_member(uid)
                u["checked"] = now
            if not u.get("member"):
                continue
            r = self.tg.send(uid, text, buttons)
            if not r.get("ok"):
                desc = (r.get("description") or "").lower()
                if r.get("error_code") == 403 or "blocked" in desc or "deactivated" in desc:
                    with self.state.lock:
                        self.state.users.pop(uid, None)
                    dropped += 1
            else:
                sent += 1
            time.sleep(0.04)
        with self.state.lock:
            self.state.save_users()
        log.info("broadcast: sent=%d dropped=%d users=%d", sent, dropped, len(users))

    # ---- graduation events

    def on_event(self, msg: dict, now: float | None = None) -> bool:
        """Takes one PumpPortal message. Returns True if it was queued."""
        now = now or time.time()
        if not isinstance(msg, dict):
            return False
        self.state.stats["events"] += 1
        tx_type = msg.get("txType")
        if tx_type not in (None, "migrate", "migration"):
            return False
        mint = msg.get("mint")
        if not isinstance(mint, str) or not MINT_RE.match(mint):
            return False  # e.g. the "Successfully subscribed" confirmation
        with self.state.lock:
            if mint in self.state.seen and now - self.state.seen[mint] < 3600:
                return False
            self.state.seen[mint] = now
            for k, v in list(self.state.seen.items()):
                if now - v > 7200:
                    self.state.seen.pop(k, None)
            self.state.stats["graduations"] += 1
            self.state.queue.append((mint, float(msg.get("timestamp") or now)))
        return True

    def process(self, mint: str, grad_ts: float) -> bool:
        mins = self.rpc.age_minutes(mint, grad_ts, self.min_age_h)
        if mins is None or mins < self.min_age_h * 60:
            log.info("skip %s (%s min on curve)", mint, "?" if mins is None else f"{mins:.0f}")
            return False
        sym, name = self.rpc.token_meta(mint)
        self.state.stats["alerts"] += 1
        self.state.log_alert(mint, sym, name, mins / 60)
        self.broadcast(build(mint, sym, name, mins), keyboard(mint))
        log.info("ALERT %s %s %.1fh", mint, sym, mins / 60)
        return True

    def worker(self) -> None:
        while True:
            time.sleep(2)
            with self.state.lock:
                batch, self.state.queue[:] = list(self.state.queue), []
            for mint, grad_ts in batch:
                # A graduation is only a few seconds old: wait briefly so the
                # migration transaction is visible to the RPC.
                wait = grad_ts + 5 - time.time()
                if wait > 0:
                    time.sleep(wait)
                try:
                    self.process(mint, grad_ts)
                except Exception as e:
                    log.warning("worker %s: %s", mint, type(e).__name__)

    # ---- telegram commands

    WELCOME = (
        "\U0001F4E1 <b>Pump.fun graduation scanner</b>\n\n"
        "Du bekommst eine Nachricht, wenn ein Token Stunden statt Minuten "
        "gebraucht hat, um seine Bonding-Curve zu füllen.\n\n"
        "Kein Finanzrat. Die meisten dieser Tokens gehen trotzdem auf null.\n\n"
        "/status zeigt den Zustand, /stop meldet dich ab."
    )

    def on_update(self, upd: dict) -> None:
        msg = upd.get("message") or {}
        chat = msg.get("chat") or {}
        if chat.get("type") != "private":
            return
        uid = str(chat.get("id"))
        text = (msg.get("text") or "").strip()

        if text.startswith("/start"):
            if not self.is_member(uid):
                if self.channel:
                    ch = self.channel.lstrip("@")
                    self.tg.send(uid, "\U0001F512 Tritt zuerst dem Kanal bei und sende dann nochmal /start.",
                                 [[{"text": "Kanal öffnen", "url": f"https://t.me/{ch}"}]])
                else:
                    self.tg.send(uid, f"\U0001F512 Dieser Bot ist privat. Deine ID: <code>{uid}</code>")
                return
            with self.state.lock:
                first = uid not in self.state.users
                self.state.users[uid] = {
                    "username": chat.get("username", ""),
                    "joined": self.state.users.get(uid, {}).get("joined") or int(time.time()),
                    "member": True,
                    "checked": time.time(),
                }
                self.state.save_users()
            self.tg.send(uid, self.WELCOME if first else "✅ Du bist wieder auf der Liste.")

        elif text.startswith("/stop"):
            with self.state.lock:
                if self.state.users.pop(uid, None):
                    self.state.save_users()
            self.tg.send(uid, "Abgemeldet. Mit /start kommst du zurück.")

        elif text.startswith("/status"):
            with self.state.lock:
                if uid not in self.state.users:
                    return
                s = dict(self.state.stats)
                n = len(self.state.users)
            up = (time.time() - s["started"]) / 3600
            self.tg.send(uid, (
                f"<b>QLO läuft</b> seit {up:.1f} h\n"
                f"Events: {s['events']}\nGraduierungen: {s['graduations']}\n"
                f"Alerts: {s['alerts']}\nRPC-Calls: {s['rpc']}\n"
                f"Schwelle: {self.min_age_h:g} h\nAbonnenten: {n}"
            ))

    def telegram_loop(self) -> None:
        if not self.tg.token:
            log.info("kein tg_token: Alerts erscheinen nur hier in der Konsole")
            return
        # Long polling and a webhook cannot be active at the same time.
        self.tg.api("deleteWebhook", {"drop_pending_updates": "false"})
        me = self.tg.api("getMe", {})
        if me.get("ok"):
            log.info("Telegram-Bot @%s verbunden. Schreib ihm /start.", me["result"].get("username"))
        else:
            log.error("Telegram-Token ungültig (getMe fehlgeschlagen)")
        offset = 0
        while True:
            r = self.tg.api("getUpdates", {"offset": offset, "timeout": 50,
                                           "allowed_updates": '["message"]'}, timeout=65)
            if not r.get("ok"):
                time.sleep(5)
                continue
            for upd in r.get("result", []):
                offset = max(offset, upd.get("update_id", 0) + 1)
                try:
                    self.on_update(upd)
                except Exception as e:
                    log.warning("update: %s", type(e).__name__)

    # ---- graduation stream

    async def stream(self) -> None:
        backoff = 2
        while True:
            try:
                async with websockets.connect(PUMPPORTAL_WS, open_timeout=20,
                                              ping_interval=20, ping_timeout=20) as ws:
                    await ws.send(json.dumps({"method": "subscribeMigration"}))
                    log.info("verbunden mit PumpPortal, warte auf Graduierungen ...")
                    backoff = 2
                    async for raw in ws:
                        try:
                            msg = json.loads(raw)
                        except ValueError:
                            continue
                        if self.on_event(msg):
                            log.info("Graduierung: %s", msg.get("mint"))
            except asyncio.CancelledError:
                raise
            except Exception as e:
                log.warning("Stream getrennt (%s), neuer Versuch in %ds", type(e).__name__, backoff)
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 120)

    def report_loop(self) -> None:
        while True:
            time.sleep(600)
            s = self.state.stats
            log.info("Status: events=%d graduierungen=%d alerts=%d rpc_calls=%d",
                     s["events"], s["graduations"], s["alerts"], s["rpc"])

    def run(self) -> None:
        log.info("QLO startet. Schwelle: %g h auf der Curve. RPC: %s", self.min_age_h,
                 "öffentlich (kostenlos)" if self.rpc.public else
                 ("Helius" if self.rpc.is_helius else "eigene rpc_url"))
        for target in (self.worker, self.telegram_loop, self.report_loop):
            threading.Thread(target=target, daemon=True).start()
        asyncio.run(self.stream())


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
                        datefmt="%Y-%m-%d %H:%M:%S")
    try:
        App(load_config()).run()
    except KeyboardInterrupt:
        log.info("beendet")


if __name__ == "__main__":
    main()
