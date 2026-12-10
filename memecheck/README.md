# memecheck: Risiko-Check für Solana-Memecoins

Prüft auf Knopfdruck, ob ein Memecoin typische Warnsignale zeigt: Bot-Volumen, Rugpull, dünne
Liquidität, ein bereits gelaufener Pump, Nachahmer-Tokens, Rechte des Erstellers und
Holder-Konzentration.

> ⚠️ **Kein Finanzrat.** memecheck findet **Warnsignale**. Pumps vorhersagen kann es nicht. Auch ein
> Token ohne Flags kann jederzeit auf null fallen. Deshalb gibt es nie ein grünes Urteil.
>
> 🔒 memecheck braucht **keine Wallet, keinen Private Key und keine Seed-Phrase**.

## Installation

Du brauchst nur Python 3.9 oder neuer. Es gibt keine Zusatzpakete, deshalb läuft es auch in
**Termux auf Android**.

```bash
git clone -b ccr-294d25b2-ixyp77 https://github.com/tk2890/automaton.git
cd automaton/memecheck
```

Termux: vorher `pkg install python git`.

## Benutzung

```bash
python memecheck.py                 # aktuelle Solana-Trends scannen
python memecheck.py <TOKEN-ADRESSE> # einen Token im Detail prüfen
python memecheck.py <ADR1> <ADR2>   # mehrere Tokens prüfen
python memecheck.py --watch 10      # alle 10 Minuten neu scannen
python memecheck.py --all           # auch etablierte Coins (RAY, JLP ...) zeigen
python memecheck.py --json          # Ausgabe als JSON
```

### Neue und beworbene Coins (`--new`)

```bash
python memecheck.py --new
```

Zeigt neue Pools, frisch bezahlte DexScreener-Profile, Boosts und Community-Takeovers (CTO). Für jeden
Coin siehst du:
- **Werbung:** `Profil` (bezahltes Profil), `Boost N` (bezahlte Boosts), `CTO` (Community-Takeover)
- **X:** eigener Account (`@name`), `X-Community` oder `Tweet von @jemand`. Ein fremder Tweet wird
  als `BORROWED_X` markiert: Der Ersteller hängt sich an einen bekannten Tweet an. Dieser Account
  wirbt **nicht** für den Coin.
- Am Ende steht, wie viele der bezahlt beworbenen Coins unter 6 Stunden schon Rugpulls sind.

### Selbst nachschauen: Kommentare und X im Browser (`--open`)

```bash
python memecheck.py --new --open        # Top 3 beworbene Kandidaten öffnen
python memecheck.py --open 5            # Top 5 aus dem Trend-Scan öffnen
python memecheck.py <TOKEN-ADRESSE> --open
```

Öffnet für jeden Coin vier Tabs: die **Pump.fun-Seite mit den Kommentaren**, die **X-Live-Suche nach der
Contract-Adresse** (wer den Coin wirklich postet), die **X-Suche nach `$SYMBOL`** und den
**DexScreener-Chart**. Du liest dort selbst, eingeloggt mit deinem eigenen Account. Auf Android (Termux)
geht das über `termux-open-url` (`pkg install termux-api` plus die App „Termux:API“). Ohne Browser gibt
memecheck die Links aus. Mit `--watch` wird jeder Coin nur einmal geöffnet.

Tipp: Die Suche nach der Contract-Adresse ist aussagekräftiger als die nach `$SYMBOL`, weil viele
Tokens dasselbe Symbol haben.

Wie viel auf X oder Telegram über einen Coin geredet wird, misst memecheck nicht. Die frühere
öffentliche Pump.fun-Schnittstelle für Kommentare verlangt inzwischen eine Anmeldung.

Die Token-Adresse (Mint) findest du auf DexScreener oder Pump.fun. Bei Pump.fun-Tokens endet sie meist
auf `pump`.

### Holder-Check und echte Wallets: kostenlos, ohne Key

memecheck fragt dafür den **öffentlichen Solana-Zugang** ab (`api.mainnet-beta.solana.com`). Du brauchst
keinen Account. Bei der Einzelprüfung (`python memecheck.py <TOKEN-ADRESSE>`) prüft es automatisch:

- **Rechte des Erstellers:** Kann er neue Tokens drucken (`MINT_AUTH`) oder Wallets einfrieren (`FREEZE`)?
- **Echte Wallets:** eine Stichprobe der letzten 60 Trades. Wie viele verschiedene Wallets stecken
  dahinter, wie viele Käufer und wie viele Verkäufer? Handeln immer dieselben wenigen Wallets, gibt es
  `BOT_WALLETS`. Transaktionen, bei denen eine Wallet in einem Rutsch kauft und wieder verkauft
  (Arbitrage-Bots), zählen nicht als Trades.
- **Start-Check:** memecheck geht zu den allerersten Transaktionen zurück. Haben beim Start mehrere
  Wallets im selben Block gekauft (`BUNDLED`, `SNIPED`)? Wer ist der Ersteller, wie viel hat er beim Start
  gekauft, und wie viel hält er heute noch (`DEV_HOLDS`)? Bei Coins mit über 25.000 Transaktionen ist der
  Start nicht mehr erreichbar, das wird dann angezeigt.
- **Holder:** Wie viele Wallets halten den Coin, und wie viel halten die Top 10 (ohne Pool)? Der
  öffentliche Solana-Zugang sperrt diese Abfrage oft. memecheck nimmt dann die kostenlosen Holder-Daten
  von GeckoTerminal und rechnet den Anteil des Pools heraus (geschätzt aus der Liquidität). Bei Coins
  auf der Bonding-Curve geht das nicht, weil die Curve selbst einer der Top-Holder ist.

- **Cluster (wie eine Bubblemap):** Für die 25 größten Holder schaut memecheck nach, wer ihnen ihr
  erstes SOL geschickt hat. Hängen mehrere an derselben Quelle, direkt oder über eine Zwischen-Wallet
  mit nur wenigen Transaktionen, gehören sie wahrscheinlich derselben Person oder demselben Team. Halten
  sie zusammen über 10 %, gibt es `CLUSTER`. Eine Börse als gemeinsame Quelle zählt nur, wenn die Wallets
  innerhalb von 30 Minuten finanziert wurden, sonst wären alle Binance-Kunden ein Cluster. Das dauert
  etwa 1–2 Minuten. Mit `--no-clusters` lässt du es weg. Die vollständige Liste der Holder gibt es
  kostenlos nur für Coins auf dem neueren Token-Programm (alle neuen Pump.fun-Coins). Bei älteren Coins
  kann die Abfrage abgelehnt werden, dann steht „Cluster-Check: nicht möglich“ da.

Eine Einzelprüfung dauert etwa 30 Sekunden, weil der öffentliche Zugang langsam abgefragt werden muss.
Beim Scan zählt `--wallets` die Wallets auch für alle Tokens (25er-Stichprobe). Das dauert mehrere
Minuten.

**Optional schneller und vollständiger:**
- `SOLANA_RPC_URL=https://...`: ein eigener RPC-Zugang (z. B. ein Gratis-Plan bei einem RPC-Anbieter)
- `HELIUS_KEY=...`: Helius mit vollständiger Wallet-Zählung der letzten Stunde
- `BITQUERY_TOKEN=...`: Bitquery, alle Trades der letzten Stunde in einer Abfrage

Mit `--no-chain` lässt du Rechte und Holder aus, mit `--no-wallets` die Wallet-Zählung.

### Chancen-Check: Was wäre, wenn ich jetzt kaufe?

Bei jeder Einzelprüfung rechnet memecheck durch, wie ein Kauf **jetzt** mit Stop-Loss −30 % und Ziel +100 %
(2×) in den nächsten 24 Stunden ausgehen würde. Grundlage sind die echten 5-Minuten-Kerzen des Coins von
GeckoTerminal (bis zu etwa 3 Tage, je nach Handel):

- **Vergangenheit:** Jede vergangene Kerze wird als Einstieg genommen. Was kam zuerst, Ziel oder Stop?
- **Simulationen:** Die nächsten Stunden werden 5.000-mal aus den eigenen Kursbewegungen des Coins neu
  zusammengewürfelt (immer 30-Minuten-Blöcke, damit Trends zusammenbleiben).
- **Einschätzung:** „eher günstig“ nur, wenn **beide** Methoden im Schnitt über +10 % liegen. Widersprechen
  sie sich, steht „unklar“ da. Berührt eine Kerze Ziel und Stop, zählt der Stop.

```bash
python memecheck.py <ADRESSE> --stop 25 --target 50 --hours 12   # eigene Werte
python memecheck.py <ADRESSE> --no-sim                            # ohne Chancen-Check
```

Das ist **Statistik aus den letzten Tagen, keine Vorhersage**. Ein Coin, der gerade gepumpt hat, sieht in der
Simulation oft besser aus, als er ist, weil der Pump immer wieder neu gemischt wird. Ist der Coin jünger als
etwa 6 Stunden, gibt es zu wenig Daten.

## Die Flags

| Flag | Punkte | Bedeutung |
|---|---|---|
| `RUG` | 60 | Kurs eingebrochen (1h ≤ −70 % oder 6h ≤ −85 %) oder Liquidität weg |
| `MINT_AUTH` | 40 | Der Ersteller kann neue Tokens drucken *(Einzelprüfung)* |
| `FREEZE` | 40 | Der Ersteller kann Wallets einfrieren *(Einzelprüfung)* |
| `WASH` | 30 | 24h-Volumen größer als das 20-Fache der Marktkapitalisierung: Bot- bzw. Wash-Trading |
| `BOTSPAM` | 30 | Mehr als 2.000 Trades pro Stunde mit unter 5 $ pro Trade: Bots pushen das Ranking |
| `TOP10` | 25 | Top-10-Wallets halten über 30 % (ohne Pool) *(Einzelprüfung, wenn der Zugang es erlaubt)* |
| `THIN_LIQ` | 20 | Liquidität unter 5 % der Marktkapitalisierung |
| `DUMPING` | 20 | 1h ≤ −20 % oder 6h ≤ −40 % |
| `LATE` | 15 | Über +300 % in 24 h: der Pump ist vermutlich schon gelaufen |
| `COPYCAT` | 15 | Mehrere Tokens mit gleichem Namen |
| `BOT_WALLETS` | 25 | Immer dieselben wenigen Wallets handeln: Bot-Farm statt echter Käufer *(Einzelprüfung)* |
| `BOT_TX` | 10 | Über 300 Transaktionen pro Stunde, aber in der Stichprobe kaum echte Wallet-Käufe oder -Verkäufe: Volumen-Bots sind aktiv. Das ist oft bezahltes Marketing für die Trends und nicht automatisch Betrug, aber Volumen und Käufe/Verkäufe sagen dann wenig über echtes Interesse aus. Achte stattdessen darauf, ob die Holder mehr werden *(Einzelprüfung)* |
| `FEW_HOLDERS` | 15 | Über 20 K $ Volumen, aber weniger als 15 Wallets *(nur mit Helius oder Bitquery)* |
| `BORROWED_X` | 10 | Profil verlinkt den Tweet eines fremden Accounts statt eines eigenen (`--new`) |
| `CLUSTER` | 25 | Mehrere Top-Holder wurden von derselben Quelle mit SOL versorgt und halten zusammen über 10 %: ein verstecktes Paket, das auf einmal verkauft werden kann *(Einzelprüfung)* |
| `BUNDLED` | 25 | Beim Start kauften 3+ fremde Wallets im selben Block: gebündelter Start *(Einzelprüfung)* |
| `DEV_HOLDS` | 20 | Der Ersteller hält noch über 5 % aller Tokens *(Einzelprüfung)* |
| `DEV_EXITED` | 20 | Der Ersteller hat seine Start-Tokens (mindestens 0,5 %) schon zu über 90 % verkauft, und der Coin ist jünger als 2 Tage. Entfällt bei Community-Takeovers *(Einzelprüfung)* |
| `SNIPED` | 5 | 1–2 fremde Wallets kauften schon im Startblock mit *(Einzelprüfung)* |
| `SELLERS` | 10 | Deutlich mehr Verkäufe als Käufe in der letzten Stunde |
| `NEW` | 10 | Jünger als 2 Stunden |
| `TINY` | 10 | Unter 5.000 $ Volumen in 24 h |
| `CURVE` | 10 | Noch auf der Bonding-Curve, Liquidität unbekannt |
| `BOOSTED` | 5 | Bezahlte Werbung auf DexScreener |
| `NO_SOCIALS` | 5 | Keine Socials oder Website hinterlegt |
| `CTO` | 0 | Community-Takeover auf DexScreener: Die Community führt den Coin weiter. Ein ausgestiegener Ersteller ist hier normal, deshalb kein `DEV_EXITED` |

Die Punkte werden addiert (maximal 100): **ab 60 🔴 HOCH**, **ab 30 🟠 ERHÖHT**, sonst 🟡 NORMAL.

Die Liste „Momentum mit wenigen Warnsignalen“ zeigt Tokens mit unter 30 Punkten, über 10.000 $ Volumen
in der letzten Stunde und steigendem Kurs. Das ist ein **Startpunkt für eigene Recherche, keine
Kaufempfehlung**.

## Datenquellen

- [GeckoTerminal](https://www.geckoterminal.com): Solana-Trend-Pools der letzten Stunde
- [DexScreener](https://dexscreener.com): Marktdaten und Boosts (bezahlte Werbung)
- Öffentlicher Solana-Zugang (kostenlos): Rechte des Erstellers, Holder, Wallet-Stichprobe
- Optional: eigener RPC, [Helius](https://helius.dev) oder [Bitquery](https://bitquery.io) für mehr Tempo bzw. vollständigere Zahlen

Alle Zahlen sind Momentaufnahmen und können in Minuten veraltet sein.

## Tests

```bash
python -m unittest test_memecheck
```

Die Tests laufen komplett offline mit simulierten Daten.
