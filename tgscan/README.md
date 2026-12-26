# tgscan: Coins finden, über die deine Telegram-Gruppen reden

tgscan liest die Gruppen und Kanäle, in denen du **sowieso schon** bist. Es sucht dort nach
Solana-Contract-Adressen und zählt, in wie vielen **verschiedenen** Gruppen eine Adresse auftaucht.
Die meistgenannten Coins prüft es mit memecheck. Gute Treffer schickt es dir in deine
**„Gespeicherten Nachrichten“**.

> ⚠️ **Kein Finanzrat.** Dass viele Gruppen über einen Coin reden, heißt nicht, dass er steigt. Oft
> sind es bezahlte Shill-Gruppen, die denselben Coin gleichzeitig posten, damit Käufer kommen und
> die Insider verkaufen können. Deshalb zeigt tgscan auch, **wie viele verschiedene Leute** ihn
> posten, und prüft jeden Coin mit memecheck.

## Was tgscan darf und was nicht

- ✅ Es liest Nachrichten in Gruppen und Kanälen, in denen du bist.
- ✅ Es schreibt nur an dich selbst (Gespeicherte Nachrichten). Mit `--no-send` schreibt es gar nichts.
- ❌ Es schreibt nie in Gruppen, tritt nichts bei, öffnet keine Links und kauft nichts.
- ❌ Private Chats liest es nicht.
- 🔒 Es läuft auf **deinem eigenen Gerät**. Dein Login bleibt bei dir.

## Einrichtung (einmalig, etwa 5 Minuten)

### 1. API-Zugang bei Telegram holen (kostenlos)

1. Öffne **https://my.telegram.org** und logge dich mit deiner Telefonnummer ein. Der Code kommt in
   der Telegram-App.
2. Tippe auf **„API development tools“**.
3. Füll das Formular aus. Bei *App title* und *Short name* geht etwas beliebiges, z. B. `tgscan`.
   Bei *Platform* wählst du `Android` oder `Desktop`.
4. Du bekommst **api_id** (eine Zahl) und **api_hash** (eine lange Zeichenkette).

**Gib diese beiden Werte niemandem**, auch keinem Chatbot. Sie gehören nur in die Datei auf deinem Gerät.

### 2. Installieren

**Android (Termux):**

```bash
pkg install python git
git clone -b ccr-294d25b2-ixyp77 https://github.com/tk2890/automaton.git
cd automaton/tgscan
pip install telethon
cp config.example.json config.json
nano config.json        # api_id und api_hash eintragen, speichern mit Strg+O, Enter, Strg+X
```

**PC:** genauso, nur ohne `pkg install`. Du brauchst Python 3.9 oder neuer.

### 3. Erster Start

```bash
python tgscan.py
```

Beim ersten Start fragt tgscan nach deiner **Telefonnummer** (mit Ländervorwahl, z. B. `+41...`) und
dem **Login-Code**, den Telegram dir schickt. Hast du die Zwei-Schritt-Bestätigung an, fragt es auch nach
deinem Passwort. Danach liegt die Datei `tgscan.session` im Ordner.

> 🔒 **`tgscan.session` ist so viel wert wie dein Telegram-Login.** Wer sie hat, kann deinen Account
> benutzen. Schick sie niemandem und lade sie nirgends hoch. `.gitignore` schließt sie schon aus. Willst
> du den Zugang beenden: Telegram, Einstellungen, Geräte, die Sitzung „tgscan“ abmelden.

## Benutzung

```bash
python tgscan.py                  # letzte 6 h auswerten, dann live weiterlaufen
python tgscan.py --once           # nur auswerten, dann beenden
python tgscan.py --hours 24       # die letzten 24 h auswerten
python tgscan.py --min-groups 3   # erst ab 3 verschiedenen Gruppen melden
python tgscan.py --no-send        # nur im Terminal anzeigen, nichts verschicken
python tgscan.py --fast           # ohne Start- und Wallet-Check (schneller)
```

**Was passiert:**

1. **Verlauf:** tgscan liest die letzten Stunden aller Gruppen und zeigt eine Tabelle:

   ```
   Coin         Grp Pers  Erw   MCap    Liq     1h     6h    K/V 1h  Risiko / Flags
   POLYBEAR       3    2    5    38K    17K    -6%   -26%      10/9    0
   ```

   `Grp` steht für verschiedene Gruppen, `Pers` für verschiedene Leute, die ihn gepostet haben, und `Erw`
   für die Erwähnungen insgesamt. Die besten 10 prüft es genau (mit `--deep N` änderbar), zeigt am Ende eine Zusammenfassung und schickt dir die guten.

   Am Ende steht ein **kompaktes Ergebnis** (ein Block pro geprüftem Coin, mit Adresse). Es landet
   in deinen **Gespeicherten Nachrichten** (außer mit `--no-send`), in der Datei `ergebnis.txt` und, wenn
   die App Termux:API installiert ist, in der **Zwischenablage**. So kannst du es einfach kopieren und
   weitergeben.

2. **Live:** Taucht danach eine Adresse in 2 oder mehr Gruppen auf, prüft tgscan sie sofort und
   schickt dir eine Meldung, wenn das Risiko unter 30 liegt und keine harten Warnsignale da sind
   (Rug, Bündel-Start, Bot-Handel, Mint-Recht usw.).

3. **Holder-Wachstum:** Im Live-Modus zählt tgscan alle 15 Minuten (`--recheck N`) die Holder der
   gefundenen Coins neu. Wachsen sie um mindestens 20 % (und 30 Holder), bekommst du eine Meldung
   „📈 … die Holder wachsen“. Die Zahlen bleiben in `holders.json` gespeichert, deshalb zeigt auch der
   nächste Lauf, wie sich die Holder seit dem letzten Mal entwickelt haben.

**Cluster-Check:** Hat ein Coin alle anderen Prüfungen bestanden, prüft tgscan zusätzlich, ob mehrere
Top-Holder von derselben Geldquelle stammen, so wie es eine Bubblemap zeigt. Das dauert etwa 1–2 Minuten
pro Coin. Halten verbundene Wallets zusammen über 10 %, fällt der Coin durch (`CLUSTER`). Mit
`--no-clusters` lässt du den Check weg.

**Chancen-Check:** Jede genau geprüfte Meldung enthält den Chancen-Check aus memecheck: Wie oft hätte ein
Kauf mit Stop −30 % und Ziel 2× in den letzten Tagen funktioniert, und was sagen 5.000 Simulationen?

**Volumen-Bots (`BOT_TX`):** Viele Teams lassen Volumen-Bots laufen, damit ihr Coin in den Trends auftaucht.
tgscan sortiert solche Coins nicht aus, sondern meldet sie mit dem Hinweis „⚠ Volumen-Bots aktiv“. Volumen
und Käufe sind dann wenig aussagekräftig. Ob echte Käufer kommen, siehst du am Holder-Wachstum.

**Läuft von selbst weiter:** Reißt die Verbindung ab (Handy schläft, Wechsel zwischen WLAN und Mobilfunk),
verbindet tgscan sich immer wieder neu. Stürzt es ab, startet es nach 30 Sekunden selbst neu und liest nur die
letzten Minuten nach. Alle 30 Minuten schreibt es eine Zeile „läuft noch: … neue Nachrichten“ ins Terminal.
Siehst du diese Zeilen nicht mehr, hat Android Termux beendet.

Auf dem Handy läuft das nur, solange Termux offen ist. Damit Android es nicht beendet: in Termux
`termux-wake-lock` eingeben.

### Nur bestimmte Gruppen

In `config.json`:

```json
"only_groups": ["calls", "alpha"],
"ignore_groups": ["pump signals"]
```

Es reicht ein Teil des Gruppennamens, Groß- und Kleinschreibung ist egal.

## Trading Desk (Übungsgeld, kauft nie)

Jeder genau geprüfte Coin bekommt eine Nachricht im Stil eines Gruppenchats: sechs „Bots“, die
in Wirklichkeit feste Regeln sind (gratis, ohne KI-Abo), besprechen ihn:

| Rolle | Was sie macht |
|---|---|
| 🔭 Scout | in wie vielen Gruppen, von wie vielen Leuten, Alter, MCap, Liquidität |
| 📰 Infos | Werbung (Boost), CTO, Links, Anteil des Erstellers. Ohne X- und Websuche |
| 💬 Stimmung | Erwähnungen pro Stunde, Holder-Wachstum, Käufe/Verkäufe, echte Wallets |
| 📊 Charts | Kursverlauf, Plan mit Einstieg, Stop -30 %, Ziel +100 %, Chancen-Check |
| 🛡 Risiko | PASS oder FAIL nach festen Geldregeln (siehe unten) |
| 🤨 Skeptiker | stärkstes Gegenargument, stimmt BUY, WAIT oder SKIP. Im Zweifel WAIT |
| 🎩 Chef | BUY nur wenn Risiko PASS **und** der Skeptiker nur schwache Einwände hat |

**Die Geldregeln stehen im Code, kein „Bot“ kann sie ändern:** höchstens 0,5 % des Übungskontos
Verlust pro Trade (mit 2 % Gebühren/Slippage pro Seite gerechnet), höchstens 10 % in einem Coin,
nie zweimal derselbe Coin, höchstens 5 offene Positionen, Liquidität mindestens 10K $,
Chance:Risiko mindestens 2:1.

Jede Entscheidung kommt ins **Übungs-Logbuch** `desk.json` (bleibt auf deinem Handy):

- BUY wird mit Spielgeld (Start 1000 $) eröffnet. Alle 15 Minuten prüft tgscan anhand der
  5-Minuten-Kerzen, ob zuerst Stop oder Ziel erreicht wurde, oder schließt nach 24 h. Du bekommst
  dann eine Nachricht „📒 Übungstrade …“.
- WAIT und SKIP werden genauso verfolgt („was wäre wenn“), so siehst du, ob der Skeptiker recht hatte.
- Einmal am Tag ab 20 Uhr kommt der Logbuch-Bericht: Trefferquote, Ø Gewinn/Verlust, Erwartung pro
  Trade, längste Verlustserie und der Vergleich mit einfach SOL halten.

Logbuch jederzeit ansehen (Telegram muss dafür nicht laufen):

```bash
cd ~/automaton/tgscan
python desk.py --update
```

**Dashboard:** Mit dem Abendbericht kommt auch die Datei `desk.html` in deine Saved Messages.
Antippen, und sie öffnet sich im Browser: Kontoverlauf, „Hatte der Desk recht?“ (was WAIT und SKIP
gebracht hätten), Verteilung der Ergebnisse, Hürde, offene Trades und das ganze Logbuch.
Jederzeit selbst erzeugen und öffnen:

```bash
cd ~/automaton/tgscan
python desk.py --update --html
```

Die Datei funktioniert offline und bleibt auf deinem Handy.

Die Hürde, bevor man überhaupt an echtes Geld denkt: mindestens 50 Übungstrades, Erwartung über 0
und besser als SOL halten. Die meisten Strategien schaffen das nicht, auch das ist eine wichtige
Erkenntnis. Optionen: `--no-desk` (alter Bericht), `--desk-money 500` (Startbetrag, nur beim ersten
Start), `--desk-report-hour 18`.

## Signal-Check: wie gut ist ein Signal-Kanal wirklich?

`sigcheck.py` liest alle Signale eines Kanals, in dem du bist, zum Beispiel

```
Sell NOW XAUUSD @ 3783
SL @ 3848
TP @ 3629
```

und prüft jedes gegen die **echten Minutenkurse** (Dukascopy, BTC/ETH von Binance, für die letzten Stunden Yahoo
Finance). Gerechnet wird nicht mit den Erfolgsmeldungen des Kanals, sondern mit den echten Kursen:

- Einstieg zum echten Kurs der Minute, in der das Signal kam, mit Spread
- was zuerst kam: SL oder TP. Berühren beide dieselbe Minute, zählt der SL
- wie weit der Trade vorher ins Plus und ins Minus gelaufen ist (in R und Pips)
- „close“ oder „SL auf Einstieg“ vom Kanal werden zur richtigen Zeit übernommen
- „Lot verdoppelt“ wird gezählt, aber nicht mitgerechnet
- Ergebnis in R (1 R = geplantes Risiko bis zum SL) und als Rechnung: was wäre aus 1000 $ mit 1 %
  Risiko pro Signal seit dem ersten Signal geworden, mit größtem Rückgang und längster Verlustserie
- Vergleich: wie viele Stops hat der Kanal selbst zugegeben, wie oft „TP hit“ gemeldet

Danach läuft es **live** weiter: Jedes neue Signal wird sofort als Übungstrade gestartet, du bekommst
eine Nachricht in deine Saved Messages, später eine zweite mit dem Ergebnis, und einmal am Tag ab
20 Uhr den Gesamtbericht.

Starten, in einer **eigenen** Termux-Sitzung (tgscan kann weiterlaufen):

```bash
cd ~/automaton && git pull
cd tgscan && python sigcheck.py FEROFX
```

Beim ersten Mal fragt es nach Telefonnummer und Login-Code (wie bei tgscan), weil es einen eigenen
Login benutzt. Der Code kommt in Telegram, eingeben nur hier im Terminal, niemandem schicken.
Das erste Auswerten des Verlaufs dauert ein paar Minuten (Kursdaten werden geladen und gespeichert),
danach geht es schnell. Ergebnisse: `sigcheck.txt`, Details pro Signal in `sigcheck.csv`.

Optionen: `--once` (nur Verlauf), `--risk 2`, `--money 5000`, `--recheck` (alles neu rechnen).

Grenzen: Gelöschte oder nachträglich geänderte Signale sieht das Skript nicht, Kommissionen sind
nicht eingerechnet, Signale nur als Bild kann es nicht lesen.

## Worauf du bei den Meldungen achten solltest

- **Viele Gruppen, aber nur 1–2 Leute (`Pers`)?** Das ist typisch für Shilling: Einer postet denselben
  Coin überall.
- **Gruppen nennen ihn zuerst, und der Kurs ist schon +300 % (`LATE`)?** Dann bist du vermutlich der
  Ausstieg für die Frühen.
- **Wann wurde er zuerst gepostet?** Steht in der Meldung („Zuerst … in …“). Gruppen, die öfter früh dran
  sind, sind wertvoller.

## Tests

```bash
python -m unittest test_tgscan
```

Die Tests laufen offline, ohne Telegram.
