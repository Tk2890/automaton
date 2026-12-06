# QLO, Version ohne Domain

Ein Scanner für Pump.fun-Graduierungen. Er meldet dir per Telegram Tokens, die **Stunden statt Minuten**
gebraucht haben, um ihre Bonding-Curve zu füllen.

Die Idee stammt aus [gustaffsonKotte/qlo](https://github.com/gustaffsonKotte/qlo) (MIT-Lizenz). Ein
schneller Fill in 3 Minuten kommt meist von Bots, ein langsamer über 6 Stunden eher von echten Käufern.
Laut dem Original-Autor haben sich langsame Graduierungen über 97.146 Fälle hinweg 1,5× häufiger
verdoppelt als schnelle. **Diese Zahl ist nicht unabhängig geprüft.**

> ⚠️ **Kein Finanzrat.** Das ist ein Filter, keine Kristallkugel. Auch die meisten langsamen Tokens
> gehen auf null. Investiere nur, was du komplett verlieren kannst.
>
> 🔒 QLO braucht **keine Wallet, keinen Private Key und keine Seed-Phrase**. Es liest nur öffentliche
> Daten. Wenn ein Tool so etwas von dir verlangt: Finger weg.

## Was diese Version anders macht

| | Original | Diese Version |
|---|---|---|
| Server | VPS mit Domain, HTTPS, nginx | jeder Rechner mit Internet (PC, Raspberry Pi, VPS) |
| Graduierungen | Helius-Webhook (Anrufe von außen) | PumpPortal-WebSocket (QLO verbindet sich selbst) |
| Telegram | Webhook | Long Polling (QLO fragt selbst ab) |
| Offene Ports | ja | **keine** |
| Kosten | Helius-Account nötig | **kostenlos**, kein Account außer Telegram (öffentlicher Solana-Zugang) |
| Zugriff | jeder mit Kanal-Mitgliedschaft | zusätzlich eine Liste erlaubter Nutzer (`allowed_users`) |
| Sonstiges | | Token-Namen werden escaped, damit kein HTML eingeschleust werden kann, Alerts werden in `data/alerts.csv` protokolliert, `/status`-Befehl, Tests |

## Einrichtung (etwa 10 Minuten)

### 1. Telegram-Bot anlegen (kostenlos)

Mehr brauchst du nicht. Die Blockchain-Daten holt QLO über den kostenlosen öffentlichen Solana-Zugang.

1. In Telegram [@BotFather](https://t.me/BotFather) öffnen und `/newbot` senden.
2. Name und Benutzername wählen, dann den Token kopieren (sieht so aus: `123456:ABC-...`).
3. Deine eigene Telegram-ID holst du dir bei [@userinfobot](https://t.me/userinfobot).

> Der Bot-Token gehört nur in deine `config.json` auf deinem Rechner. Schick sie niemandem und
> committe sie nicht. `config.json` ist bereits in `.gitignore`.

### 2. Installieren

Linux, macOS oder Raspberry Pi:

```bash
git clone -b ccr-294d25b2-ixyp77 https://github.com/tk2890/automaton.git
cd automaton/qlo
python3 -m venv venv
./venv/bin/pip install -r requirements.txt
cp config.example.json config.json
```

Windows (PowerShell):

```powershell
git clone -b ccr-294d25b2-ixyp77 https://github.com/tk2890/automaton.git
cd automaton\qlo
py -m venv venv
.\venv\Scripts\pip install -r requirements.txt
copy config.example.json config.json
```

### 3. `config.json` ausfüllen

```json
{
  "tg_token": "123456:ABC-dein-bot-token",
  "allowed_users": [123456789],
  "channel": "",
  "min_age_hours": 6,
  "helius_key": "",
  "rpc_url": ""
}
```

| Feld | Bedeutung |
|---|---|
| `tg_token` | Optional. Leer lassen, dann erscheinen die Alerts nur in der Konsole. |
| `allowed_users` | Deine Telegram-ID(s). Nur diese Personen bekommen Alerts. `[]` heißt: jeder, der den Bot findet. |
| `channel` | Optional. Wenn gesetzt, bekommen nur Mitglieder dieses Kanals Alerts. Der Bot muss dort Admin sein. |
| `min_age_hours` | Mindestzeit auf der Curve. Höher: weniger, strengere Alerts. Standard ist `6`. |
| `helius_key` | Optional. Leer lassen, dann nutzt QLO den kostenlosen öffentlichen Solana-Zugang. |
| `rpc_url` | Optional. Ein eigener Solana-RPC-Zugang, der Vorrang vor allem anderen hat. |

### 4. Starten

```bash
./venv/bin/python qlo.py          # Windows: .\venv\Scripts\python qlo.py
```

Danach öffnest du deinen Bot in Telegram und sendest `/start`. Fertig.

In der Konsole siehst du dann etwa Folgendes:

```
QLO startet. Schwelle: 6 h auf der Curve.
Telegram-Bot @dein_bot verbunden. Schreib ihm /start.
verbunden mit PumpPortal, warte auf Graduierungen ...
Graduierung: 7xKX...pump
skip 7xKX...pump (4 min on curve)
```

Die meisten Graduierungen werden übersprungen, das ist normal. Ein Alert kommt nur, wenn ein Token
mindestens `min_age_hours` auf der Curve war. An ruhigen Tagen kann das Stunden dauern.

### 5. Dauerhaft laufen lassen (optional)

- **Linux oder Raspberry Pi:** Passe in `qlo.service` den Benutzer und die Pfade an. Dann:
  `sudo cp qlo.service /etc/systemd/system/ && sudo systemctl enable --now qlo`.
  Die Logs siehst du mit `journalctl -u qlo -f`.
- **Windows:** In der Aufgabenplanung eine Aufgabe „Bei Anmeldung“ anlegen, die
  `venv\Scripts\pythonw.exe qlo.py` im Ordner `qlo` startet.
- **PC:** Läuft nur, solange der Rechner an ist und nicht schläft.

## Telegram-Befehle

| Befehl | |
|---|---|
| `/start` | Alerts abonnieren |
| `/status` | Laufzeit, Graduierungen, Alerts, RPC-Calls |
| `/stop` | Alerts abbestellen |

## Kosten

**Keine.** PumpPortal, der öffentliche Solana-Zugang, DexScreener (für Namen älterer Tokens) und
Telegram sind kostenlos.

Der öffentliche Zugang begrenzt die Zahl der Anfragen. QLO fragt deshalb gemächlich ab und wartet
automatisch, wenn es zu viele werden. Pro Graduierung fallen meist nur 1 bis 3 Anfragen an. Sollte
es trotzdem eng werden, trägst du einen `helius_key` oder eine eigene `rpc_url` ein.

## Tests

```bash
./venv/bin/python -m unittest test_qlo
```

Die Tests laufen komplett offline mit simuliertem Solana-Zugang und Telegram.

## Bekannte Grenzen

- **PumpPortal** ist ein Drittanbieter. Wenn sein Migrations-Stream ausfällt oder das Format ändert,
  kommen keine Graduierungen mehr an. QLO verbindet sich automatisch neu und schreibt Warnungen ins Log.
- Wie im Original gibt es **keine** Prüfung der Liquidität, der Holder oder einer echten Migration.
  Prüfe jeden Alert selbst, zum Beispiel mit [QuantumOrb](https://quantumorb.app) und auf DexScreener.
- Die Zeit auf der Curve wird ab der ersten Transaktion des Mint-Kontos gemessen, genau wie im Original.
