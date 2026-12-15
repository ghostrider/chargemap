# Ladepreise – Ad-hoc-Tarife an Ladesäulen im Umkreis

Statische Webseite plus Scraper. Seit 14.04.2025 müssen Betreiber öffentlicher Ladepunkte
in der EU (AFIR, Verordnung (EU) 2023/1804, Art. 20) Standort, Verfügbarkeit und **Ad-hoc-Preis**
kostenlos über den Nationalen Zugangspunkt (NAP) ihres Landes bereitstellen. Seit 14.04.2026 ist dafür DATEX II Pflicht.
Dieses Projekt sammelt diese Daten, rechnet sie auf vergleichbare Kennzahlen um
(€/kWh, €/min, Startgebühr, Blockiergebühr) und zeigt sie auf einer Karte an.

Es gibt **keine Datenbank und keinen Server**: Der Scraper schreibt JSON-Dateien nach `web/data/`,
und die Seite in `web/` lädt per JavaScript nur die Kacheln, die den gewählten Umkreis abdecken.

```
sources.toml          Welche Quellen abgerufen werden
scraper/              Python: Adapter (OCPI, DATEX II), Normalisierung, JSON-Export
web/                  Die komplette statische Seite (index.html, app.js, style.css)
web/data/             ← vom Scraper erzeugt, wird mit ausgeliefert
state/                Zwischenspeicher je Quelle + Preisverlauf (nicht ausliefern)
.github/workflows/    Optional: stündlich automatisch aktualisieren auf GitHub Pages
```

## Schnellstart (lokal)

```bash
pip install -r requirements.txt
python -m scraper.run                 # lädt die Quellen, schreibt web/data/
python -m http.server -d web 8000     # Vorschau: http://localhost:8000
```

Wichtig: `index.html` direkt per Doppelklick (`file://`) zu öffnen funktioniert nicht, weil
Browser dort keine `fetch`-Aufrufe erlauben. Für die Vorschau braucht es einen beliebigen statischen Webserver.

## Ausliefern

Den Ordner `web/` so wie er ist auf einen beliebigen statischen Host kopieren (GitHub Pages, Netlify,
S3, nginx, Webspace). Zum Aktualisieren den Scraper erneut laufen lassen und `web/` noch einmal hochladen.
Den Ordner `state/` lokal behalten: Dort liegt der Preisverlauf.

**Variante A – lokal erzeugen, dann pushen:** `python -m scraper.run`, danach `web/` committen und pushen.
Unter *Settings → Pages* als Quelle den Branch und den Ordner `/web` wählen. Hinweis: Jeder Lauf ändert viele
Dateien, das Git-Repo wächst dadurch mit der Zeit.

**Variante B – GitHub Actions (empfohlen):** Unter *Settings → Pages → Source* „GitHub Actions“ wählen.
Der Workflow `.github/workflows/update.yml` läuft dann stündlich: Er ruft die Quellen ab und veröffentlicht `web/`,
ohne die Daten ins Repo zu committen. Der Preisverlauf bleibt über den Actions-Cache erhalten.
GitHub pausiert geplante Workflows in Repos, die 60 Tage lang keine Aktivität hatten.

## Datenformat

`web/data/index.json`
```json
{ "generated_at": "…", "tile_deg": 0.25,
  "tiles": { "208_20": 1834, … },          // Kachel-ID -> Anzahl Stationen
  "totals": {…}, "sources": [ {"name": "ndw", "ok": true, "data_from": "…"} ] }
```
Kachel-ID = `floor(lat/0.25)_floor(lon/0.25)` (in Mitteleuropa ca. 28 × 18 km).

`web/data/tiles/<id>.json` – Stationen und die verwendeten Tarife:
```json
{ "tariffs": { "ndw:NL:ABC:T1": { "currency": "EUR", "energy_per_kwh": 0.459, "time_per_min": 0.02,
                                  "flat_per_session": 0.35, "idle_per_min": 0.12, "idle_after_min": 240,
                                  "time_dependent": true, "tariff_type": "AD_HOC_PAYMENT", … } },
  "stations": [ { "id": "…", "name": "…", "lat": 52.09, "lon": 5.12, "op": "Betreiber", "src": "ndw",
                  "p": [ { "id": "NL*ABC*E1", "s": "AVAILABLE", "kw": 150, "pt": "DC",
                           "c": [ { "std": "IEC_62196_T2_COMBO", "kw": 150, "t": "ndw:NL:ABC:T1" } ] } ] } ] }
```
`web/data/history/<id>.json` – Preisverlauf je Tarif: `[[seen_at, €/kWh, €/min, Start, Blockieren/min], …]`.
Ein neuer Eintrag entsteht nur, wenn sich ein Preis tatsächlich ändert.

Alle Preise sind **inkl. MwSt.** (OCPI: `price` ist ohne MwSt., `vat` in Prozent).

## Quellen

| Quelle | Land | Zugang | Status |
|---|---|---|---|
| NDW `opendata.ndw.nu` (OCPI Locations + Tariffs) | NL | offen, ohne Anmeldung | standardmässig aktiv |
| QualiCharge auf data.gouv.fr (3 CSV, Tarife im OCPI-Format) | FR | offen, ohne Anmeldung (Licence Ouverte 2.0); Preise vor allem für Schnelllader | `type = "qualicharge"`, aktiv |
| Fintraffic `afir.digitraffic.fi` (OCPI in camelCase, 3 Endpunkte) | FI | offen, ohne Anmeldung | `type = "fintraffic"`, aktiv |
| Mobi.E `pgm.mobie.pt` (DATEX II AFIR, XML, gestreamt) | PT | offen, ohne Anmeldung; Preise nur Betreiberanteil | `type = "datex2_xml"`, aktiv |
| Mobilithek (DATEX II, AFIR-Recharging-Profil, JSON) | DE | Organisation + Abo je Angebot + Maschinenzertifikat | `type = "mobilithek"` |
| einzelne DATEX-II-Dateien/URLs (JSON oder XML) | alle | – | `type = "datex2"` |
| beliebiger OCPI-2.2.1/2.3-Endpunkt | alle | meist Token | `type = "ocpi_api"` |

Neue Quelle: einen Block in `sources.toml` ergänzen. Zugangsdaten als `env:NAME` angeben und als
Umgebungsvariable bzw. GitHub-Secret setzen, nie direkt in die Datei schreiben.

### Mobilithek einrichten (Deutschland)

1. **Konto und Organisation:** Konto auf mobilithek.info anlegen und unter *Organisation registrieren*
   eine Organisation beantragen. Die Mobilithek prüft und schaltet sie frei.
2. **Maschinenzertifikat:** Unter *Meine Organisation → Maschinenkonten* ein Maschinenkonto anlegen und
   „Zertifikat beantragen“ wählen. Die `.p12`-Datei kommt per E-Mail, das Passwort per SMS. Der Scraper liest
   die `.p12` direkt, eine Umwandlung ist nicht nötig.
3. **Abonnieren:** Unter *Datenangebote → Tank- und Ladestationen* nach „AFIR recharging“ suchen.
   Je Betreiber gibt es ein statisches (`…-stat-…`) und ein dynamisches (`…-dyn-…`) Angebot. Beide abonnieren.
   Der Betreiber muss das Abo freigeben.
4. **Eintragen:** Die Abonnement-IDs aus *Meine Abonnements* in `sources.toml` unter `offers` eintragen
   und `enabled = true` setzen:
   ```toml
   offers = [ { name = "evry", static = 1234567890, dynamic = 1234567891 } ]
   ```
5. **Lokal:** `MOBILITHEK_P12=zertifikat.p12 MOBILITHEK_P12_PASSWORD=… python -m scraper.run`
   **GitHub Actions:** Zwei Repository-Secrets anlegen (*Settings → Secrets and variables → Actions*):
   `MOBILITHEK_P12_BASE64` mit dem Inhalt von `base64 -i zertifikat.p12` (macOS) bzw. `base64 -w0 zertifikat.p12` (Linux)
   und `MOBILITHEK_P12_PASSWORD` mit dem Passwort aus der SMS.

Der Scraper holt Daten per Client-Pull (`https://mobilithek.info:8443/mobilithek/api/v1.0/subscription?subscriptionID=…`)
über die ETag-Kette: Beim ersten Mal ab dem ältesten Paket im Puffer, danach nur noch neue Pakete.
Beim statischen Angebot gilt das jeweils letzte Paket. Beim dynamischen werden Snapshot und Deltas
zusammengeführt. ETags, letzter statischer Abzug und der aufgelaufene Status liegen in `state/mobilithek/`.

**Wie Preise aus DATEX II gelesen werden.** Massgeblich ist nur die Rate mit `ratePolicy = adHoc`, gesucht wird
von innen nach aussen (Ladepunkt → Station → Standort). Preise mit Zeitfenster (`overallPeriod`) zählen
nicht als Grundpreis, die Seite markiert sie aber als „zeitabhängig“. Ein Minutenpreis ab Minute X gilt als
Blockiergebühr. Ein kWh-Preis ab Minute X ist ein Staffelpreis und wird ignoriert. Melden ein Betreiber
mehrere widersprüchliche Grundpreise, zeigt die Seite keinen an. Netto-Preise mit `taxRate` rechnet der
Scraper auf brutto hoch. Fehlt die Angabe zur Steuer, steht ein Hinweis beim Tarif. Viele dieser Regeln
stammen aus den Erfahrungen der [Offenen Ladesäulen-Wache](https://github.com/Roidekrefeld/ladesaeulenwache)
mit echten Mobilithek-Daten.

**Hinweise zu den Daten**
- Hat ein Tarif zeitabhängige Elemente (z.B. Nachttarif), zeigt die Seite den Grundtarif mit einem Hinweis an.
- Die Kostenschätzung ignoriert Abrechnungsschritte (`step_size`) und Blockiergebühren.
- Die Ortssuche nutzt Nominatim (OpenStreetMap). Für viel Verkehr einen eigenen Geocoder eintragen.

## Tests

```bash
python tests/make_fixtures.py                 # synthetische NDW-/OCPI-Daten
python -m scraper.run --config tests/sources.test.toml --out /tmp/data --state /tmp/state
python tests/test_mobilithek_pull.py          # Mobilithek-Pull gegen simulierten Server
```
`tests/fixtures/afir_*_beispiel.json` sind die offiziellen Beispieldateien aus dem
[Profil-Repository der Mobilithek](https://github.com/MobilithekDE/AFIR-DATEX-II-Recharging-Profil).
