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

### Echte Wallets statt Transaktionen (Bitquery, optional)

Transaktionen sagen wenig, weil ein Bot tausende davon machen kann. Mit einem kostenlosen
[Bitquery](https://account.bitquery.io)-Token zählt memecheck die **einzelnen Wallets**, die in der letzten
Stunde gehandelt haben, getrennt nach Käufern und Verkäufern.

```bash
BITQUERY_TOKEN=dein-token python memecheck.py --new
```

Den Token bekommst du unter account.bitquery.io → Applications → Access Token.

- Spalte `Wall1h`: Anzahl der Wallets in der letzten Stunde
- `BOT_WALLETS`: mindestens 200 Trades, aber über 15 Trades pro Wallet, also eine Bot-Farm
- `FEW_HOLDERS`: über 20 K $ Volumen, aber weniger als 15 Wallets

Ohne Token läuft alles wie bisher. Mit `--no-bitquery` schaltest du es ab.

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

### Mit Holder-Check (empfohlen)

Mit einem kostenlosen [Helius](https://dashboard.helius.dev)-Key prüft memecheck bei der Einzelprüfung
zusätzlich, ob der Ersteller neue Tokens drucken oder Wallets einfrieren kann und wie viel die
Top-10-Wallets halten. Der Liquiditätspool wird dabei herausgerechnet.

```bash
HELIUS_KEY=dein-key python memecheck.py <TOKEN-ADRESSE>
```

Wenn du [qlo](../qlo) eingerichtet hast, wird der Key automatisch aus `../qlo/config.json` gelesen.
Beim Trend-Scan ist der Holder-Check absichtlich aus, damit keine Helius-Credits verbraucht werden.

## Die Flags

| Flag | Punkte | Bedeutung |
|---|---|---|
| `RUG` | 60 | Kurs eingebrochen (1h ≤ −70 % oder 6h ≤ −85 %) oder Liquidität weg |
| `MINT_AUTH` | 40 | Der Ersteller kann neue Tokens drucken *(nur mit Helius)* |
| `FREEZE` | 40 | Der Ersteller kann Wallets einfrieren *(nur mit Helius)* |
| `WASH` | 30 | 24h-Volumen größer als das 20-Fache der Marktkapitalisierung: Bot- bzw. Wash-Trading |
| `BOTSPAM` | 30 | Mehr als 2.000 Trades pro Stunde mit unter 5 $ pro Trade: Bots pushen das Ranking |
| `TOP10` | 25 | Top-10-Wallets halten über 30 % (ohne Pool) *(nur mit Helius)* |
| `THIN_LIQ` | 20 | Liquidität unter 5 % der Marktkapitalisierung |
| `DUMPING` | 20 | 1h ≤ −20 % oder 6h ≤ −40 % |
| `LATE` | 15 | Über +300 % in 24 h: der Pump ist vermutlich schon gelaufen |
| `COPYCAT` | 15 | Mehrere Tokens mit gleichem Namen |
| `SELLERS` | 10 | Deutlich mehr Verkäufe als Käufe in der letzten Stunde |
| `NEW` | 10 | Jünger als 2 Stunden |
| `TINY` | 10 | Unter 5.000 $ Volumen in 24 h |
| `CURVE` | 10 | Noch auf der Bonding-Curve, Liquidität unbekannt |
| `BOOSTED` | 5 | Bezahlte Werbung auf DexScreener |
| `NO_SOCIALS` | 5 | Keine Socials oder Website hinterlegt |

Die Punkte werden addiert (maximal 100): **ab 60 🔴 HOCH**, **ab 30 🟠 ERHÖHT**, sonst 🟡 NORMAL.

Die Liste „Momentum mit wenigen Warnsignalen“ zeigt Tokens mit unter 30 Punkten, über 10.000 $ Volumen
in der letzten Stunde und steigendem Kurs. Das ist ein **Startpunkt für eigene Recherche, keine
Kaufempfehlung**.

## Datenquellen

- [GeckoTerminal](https://www.geckoterminal.com): Solana-Trend-Pools der letzten Stunde
- [DexScreener](https://dexscreener.com): Marktdaten und Boosts (bezahlte Werbung)
- [Helius](https://helius.dev) (optional): Rechte des Erstellers und Holder

Alle Zahlen sind Momentaufnahmen und können in Minuten veraltet sein.

## Tests

```bash
python -m unittest test_memecheck
```

Die Tests laufen komplett offline mit simulierten Daten.
