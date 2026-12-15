"""DATEX II V3 – deutsches AFIR-Recharging-Profil 01-00-00 (Mobilithek).

Pro Betreiber gibt es zwei Angebote:
  * statisch  (aegiEnergyInfrastructureTablePublication): Standorte, Ladepunkte, Ad-hoc-Tarife
  * dynamisch (aegiEnergyInfrastructureStatusPublication): Status und Preis-Updates, Snapshot + Deltas

Referenz: https://github.com/MobilithekDE/AFIR-DATEX-II-Recharging-Profil
Praxiswissen zu Abweichungen der Betreiber: https://github.com/Roidekrefeld/ladesaeulenwache
(Koordinaten auf verschiedenen Ebenen, EVSE-ID in idG oder externalIdentifier, Preise am
Ladepunkt oder an der Station, netto/brutto unterschiedlich, verschiedene Verpackungen).

Zwei Quellentypen:
  * `datex2`      – einzelne Dateien/URLs (Tests, eigene Abzüge)
  * `mobilithek`  – Client-Pull an der Mobilithek mit Maschinenzertifikat und ETag-Kette
"""
import gzip
import io
import json
import logging
import re
import ssl
import time
import xml.etree.ElementTree as ET
from pathlib import Path

import certifi
import httpx

log = logging.getLogger(__name__)

MOBILITHEK_PULL = "https://mobilithek.info:8443/mobilithek/api/v1.0/subscription"
EPOCH = "Thu, 01 Jan 1970 00:00:00 GMT"

STATUS_MAP = {  # DATEX II -> OCPI-ähnlich (so zeigt es die Webseite an)
    "available": "AVAILABLE", "charging": "CHARGING", "occupied": "CHARGING", "inuse": "CHARGING",
    "blocked": "BLOCKED", "reserved": "RESERVED", "outoforder": "OUTOFORDER", "outofservice": "OUTOFORDER",
    "faulted": "OUTOFORDER", "inoperative": "INOPERATIVE", "notavailable": "INOPERATIVE",
    "removed": "REMOVED", "planned": "PLANNED", "unknown": "UNKNOWN",
}
CONNECTOR_MAP = {
    "iec62196T2": "IEC_62196_T2", "iec62196T2COMBO": "IEC_62196_T2_COMBO", "chademo": "CHADEMO",
    "domesticF": "DOMESTIC_F", "iec62196T1": "IEC_62196_T1", "iec62196T1COMBO": "IEC_62196_T1_COMBO",
    "teslaConnectorEurope": "TESLA_S", "mcs": "MCS",
}
EVSE_RE = re.compile(r"^[A-Z]{2}[*-]?[A-Za-z0-9]{3}[*-]?[Ee]")


# --------------------------------------------------------------------------- helpers

def as_list(v):
    if v is None:
        return []
    return v if isinstance(v, list) else [v]


def val(v):
    """{"value": "x"} -> "x"; "x" -> "x" (JSON- und XML-Varianten)."""
    if isinstance(v, dict):
        return v.get("value", v.get("extendedValueG"))
    return v


def text(ml, prefer=("de", "en")):
    """Multilingual {"values":[{"lang","value"}]} -> str."""
    if ml is None:
        return None
    if isinstance(ml, str):
        return ml
    raw = ml.get("values") if isinstance(ml, dict) else ml
    if isinstance(raw, dict) and "value" in raw and "lang" not in raw:   # XML: <values><value lang="pt">…
        raw = raw["value"]
    vals = [x if isinstance(x, dict) else {"value": x} for x in as_list(raw)]
    vals = [x for x in vals if isinstance(x.get("value"), str) and x.get("value")]
    for lang in prefer:
        for x in vals:
            if x.get("lang") == lang:
                return x["value"]
    return vals[0]["value"] if vals else None


def num(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def payloads(doc: dict) -> list[dict]:
    raw = doc.get("payload")
    if raw is None:
        raw = (doc.get("messageContainer") or {}).get("payload")
    return [p for p in as_list(raw) if isinstance(p, dict)]


def coordinates(ref):
    if not isinstance(ref, dict):
        return None
    cands = []
    for k in ("locPointLocation", "locAreaLocation", "pointByCoordinates", "locLinearLocation"):
        node = ref.get(k)
        if isinstance(node, dict):
            cands += [node.get("coordinatesForDisplay"),
                      (node.get("pointByCoordinates") or {}).get("pointCoordinates"),
                      node.get("pointCoordinates")]
    cands.append(ref.get("coordinatesForDisplay"))
    cands.append((ref.get("pointByCoordinates") or {}).get("pointCoordinates") if isinstance(ref.get("pointByCoordinates"), dict) else None)
    for c in cands:
        if not isinstance(c, dict):
            continue
        lat, lon = num(c.get("latitude")), num(c.get("longitude"))
        if lat is None or lon is None or (lat == 0 and lon == 0):
            continue
        if -90 <= lat <= 90 and -180 <= lon <= 180:
            return lat, lon
    return None


def _find_address(o, depth=0):
    """Sucht das erste address-Objekt (mit Postleitzahl, Ort oder Adresszeilen) im Teilbaum."""
    if depth > 6 or not isinstance(o, dict):
        return None
    adr = o.get("address")
    if isinstance(adr, dict) and any(k in adr for k in ("postcode", "city", "addressLine")):
        return adr
    for v in o.values():
        for x in as_list(v):
            r = _find_address(x, depth + 1)
            if r:
                return r
    return None


def address(ref):
    if not isinstance(ref, dict):
        return {}
    cands = [((ref.get(k) or {}).get("locLocationExtensionG") or {}).get("FacilityLocation") or {}
             for k in ("locPointLocation", "locAreaLocation")]
    cands.append({"address": _find_address(ref)})
    for ext in cands:
        adr = ext.get("address")
        if isinstance(adr, dict):
            lines = sorted(as_list(adr.get("addressLine")), key=lambda x: x.get("order", 0) if isinstance(x, dict) else 0)
            street = " ".join(filter(None, (text(l.get("text")) for l in lines if isinstance(l, dict))))
            return {"address": street or None, "postal_code": adr.get("postcode"),
                    "city": text(adr.get("city")), "country": adr.get("countryCode")}
    return {}


def evse_id(point):
    if isinstance(point.get("idG"), str) and EVSE_RE.match(point["idG"]):
        return point["idG"]
    for e in as_list(point.get("externalIdentifier")):
        if not isinstance(e, dict):
            continue
        ident = e.get("identifier")
        if ident and ((e.get("typeOfIdentifier") or {}).get("extendedValueG") == "evseId" or EVSE_RE.match(str(ident))):
            return ident
    return point.get("idG")


def operator_name(node):
    org = (node.get("operator") or {})
    org = org.get("afacAnOrganisation") or org
    return text(org.get("name")) or text(org.get("legalName"))


# --------------------------------------------------------------------------- Tarife

def rate_index(doc) -> dict:
    """Alle energyRate-Objekte im Dokument nach idG (für energyRateByReference)."""
    idx = {}

    def walk(o):
        if isinstance(o, dict):
            for r in as_list(o.get("energyRate")):
                if isinstance(r, dict) and r.get("idG"):
                    idx[r["idG"]] = r
            for v in o.values():
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)
    walk(doc)
    return idx


def adhoc_rates(node, idx) -> list[dict]:
    """Ad-hoc-Raten direkt an diesem Knoten (nicht tiefer)."""
    out = []
    for energy in as_list(node.get("electricEnergy")):
        if not isinstance(energy, dict):
            continue
        rates = [r for r in as_list(energy.get("energyRate")) if isinstance(r, dict)]
        rates += [idx[r["idG"]] for r in as_list(energy.get("energyRateByReference"))
                  if isinstance(r, dict) and r.get("idG") in idx]
        for r in rates:
            if str(val(r.get("ratePolicy")) or "").lower() == "adhoc":
                out.append(r)
    return out


def tariff_from_prices(prices: list, currency=None) -> dict | None:
    """energyPrice-Liste -> unsere Kennzahlen. Im Zweifel lieber nichts als etwas Geratenes."""
    t = {"currency": currency, "energy_per_kwh": None, "time_per_min": None, "flat_per_session": None,
         "idle_per_min": None, "idle_after_min": None, "time_dependent": False, "vat": None,
         "tariff_type": "AD_HOC_PAYMENT"}
    kwh_values = set()
    for p in prices:
        if not isinstance(p, dict):
            continue
        ptype, v = val(p.get("priceType")), num(val(p.get("value")))
        if v is None:
            continue
        if p.get("overallPeriod"):          # zeitlich begrenzter Preis ≠ Grundpreis
            t["time_dependent"] = True
            continue
        tax_incl, tax_rate = p.get("taxIncluded"), num(p.get("taxRate"))
        if tax_incl is False and tax_rate:
            v = round(v * (1 + tax_rate / 100), 5)
            t["vat"] = "incl"
        elif tax_incl is True:
            t["vat"] = "incl"
        elif tax_incl is False:
            t["vat"] = "excl"
        from_min = num((p.get("timeBasedApplicability") or {}).get("fromMinute"))
        if ptype == "pricePerKWh" and v > 0:
            if from_min:                      # Staffelpreis, nicht der Startpreis
                continue
            kwh_values.add(round(v, 5))
        elif ptype in ("flatRate", "basePrice") and v > 0 and t["flat_per_session"] is None:
            t["flat_per_session"] = v
        elif ptype == "pricePerMinute" and v > 0:
            if from_min:                      # ab Minute X -> Blockiergebühr
                if t["idle_per_min"] is None:
                    t["idle_per_min"], t["idle_after_min"] = v, from_min
            elif t["time_per_min"] is None:
                t["time_per_min"] = v
        elif ptype == "free":
            kwh_values.add(0.0)
    if len(kwh_values) == 1:
        t["energy_per_kwh"] = kwh_values.pop()
    elif len(kwh_values) > 1:                 # widersprüchlich -> nichts behaupten
        t["description"] = "Mehrere Grundpreise gemeldet: " + ", ".join(f"{x:.2f}" for x in sorted(kwh_values))
    if all(t[k] is None for k in ("energy_per_kwh", "time_per_min", "flat_per_session", "idle_per_min")):
        return None
    if t["vat"] is None:
        t["description"] = ((t.get("description") or "") + " MwSt.-Angabe fehlt (in DE i.d.R. brutto).").strip()
    return t


def tariff_from_rates(rates: list[dict]) -> dict | None:
    for r in rates:
        cur = next(iter(as_list(r.get("applicableCurrency"))), None)
        t = tariff_from_prices(as_list(r.get("energyPrice")), cur)
        if t:
            name = text(r.get("rateName"))
            if name:
                t["description"] = f"{name}. {t.get('description') or ''}".strip()
            t["updated_at"] = r.get("lastUpdated")
            t["_rate_id"] = r.get("idG")
            return t
    return None


# --------------------------------------------------------------------------- statisch

def parse_static(doc: dict, source: str, country="DE"):
    """Liefert (station, evses, {tariff_key: tariff}) je DATEX-Station."""
    idx = rate_index(doc)
    for pl in payloads(doc):
        pub = pl.get("aegiEnergyInfrastructureTablePublication") or (pl if "energyInfrastructureTable" in pl else {})
        for table in as_list(pub.get("energyInfrastructureTable")):
            for site in as_list((table or {}).get("energyInfrastructureSite")):
                if not isinstance(site, dict):
                    continue
                site_coord = coordinates(site.get("locationReference")) or coordinates(site.get("entrance"))
                site_adr = address(site.get("locationReference")) or address(site.get("entrance"))
                site_tariff = tariff_from_rates(adhoc_rates(site, idx))
                for st in as_list(site.get("energyInfrastructureStation")):
                    if not isinstance(st, dict):
                        continue
                    coord = coordinates(st.get("locationReference")) or site_coord
                    if not coord:
                        continue
                    adr = address(st.get("locationReference")) or site_adr
                    st_tariff = tariff_from_rates(adhoc_rates(st, idx)) or site_tariff
                    sid = f"{source}:{site.get('idG')}:{st.get('idG')}"
                    op = operator_name(st) or operator_name(site)
                    station = {
                        "id": sid, "lat": coord[0], "lon": coord[1], "operator": op,
                        "name": text(st.get("description")) or text(site.get("name")) or op or adr.get("address"),
                        "address": adr.get("address"), "postal_code": adr.get("postal_code"),
                        "city": adr.get("city"), "country": adr.get("country") or country,
                        "updated_at": st.get("lastUpdated") or site.get("lastUpdated"),
                    }
                    evses, tariffs = [], {}
                    for rp in as_list(st.get("refillPoint")):
                        if not isinstance(rp, dict):
                            continue
                        point = rp.get("aegiElectricChargingPoint") or rp
                        pid = point.get("idG")
                        if not pid:
                            continue
                        tariff = tariff_from_rates(adhoc_rates(point, idx)) or st_tariff
                        tkey = None
                        if tariff:
                            tkey = f"{source}:rp:{pid}"
                            tariffs[tkey] = {**tariff, "key": tkey}
                        cur = str(val(point.get("currentType")) or "").lower()
                        ptype = "DC" if cur == "dc" else ("AC" if cur.startswith("ac") else None)
                        conns, max_kw = [], None
                        for c in as_list(point.get("connector")):
                            if not isinstance(c, dict):
                                continue
                            w = num(c.get("maxPowerAtSocket"))
                            kw = round(w / 1000, 1) if w else None
                            if kw:
                                max_kw = max(max_kw or 0, kw)
                            ct = val(c.get("connectorType"))
                            conns.append({"standard": CONNECTOR_MAP.get(ct, ct), "power_kw": kw,
                                          "power_type": ptype, "tariff_keys": [tkey] if tkey else []})
                        if max_kw is None:
                            powers = [num(x) for x in as_list(point.get("availableChargingPower"))]
                            powers = [p for p in powers if p]
                            max_kw = round(max(powers) / 1000, 1) if powers else None
                        if ptype is None and conns:
                            ptype = "DC" if any(c["standard"] in ("IEC_62196_T2_COMBO", "CHADEMO", "MCS") for c in conns) else "AC"
                            for c in conns:
                                c["power_type"] = ptype
                        evses.append({"id": f"{sid}:{pid}", "station_id": sid, "evse_id": evse_id(point),
                                      "ref": pid, "status": None, "max_power_kw": max_kw,
                                      "power_type": ptype, "connectors": conns})
                    if evses:
                        yield station, evses, tariffs


# --------------------------------------------------------------------------- dynamisch

def parse_dynamic(doc: dict) -> dict:
    """{ladepunkt-idG: {"status": ..., "prices": [...], "rate_id": ..., "ts": ...}}"""
    out = {}
    for pl in payloads(doc):
        pub = pl.get("aegiEnergyInfrastructureStatusPublication") or (pl if "energyInfrastructureSiteStatus" in pl else {})
        for ss in as_list(pub.get("energyInfrastructureSiteStatus")):
            for sts in as_list((ss or {}).get("energyInfrastructureStationStatus")):
                for rps in as_list((sts or {}).get("refillPointStatus")):
                    if not isinstance(rps, dict):
                        continue
                    p = rps.get("aegiElectricChargingPointStatus") or rps
                    ref = (p.get("reference") or {}).get("idG")
                    if not ref:
                        continue
                    entry = {"ts": p.get("lastUpdated")}
                    status = val(p.get("status"))
                    if status:
                        entry["status"] = STATUS_MAP.get(str(status).lower(), "UNKNOWN")
                    for upd in as_list(p.get("energyRateUpdate")):
                        if isinstance(upd, dict) and upd.get("energyPrice"):
                            entry["prices"] = as_list(upd["energyPrice"])
                            entry["rate_id"] = (upd.get("energyRateReference") or {}).get("idG")
                            entry["currency"] = next(iter(as_list(upd.get("applicableCurrency"))), None)
                    mix = mix_rates(p)
                    if mix:
                        entry["mix"] = mix
                    out[ref] = {**out.get(ref, {}), **entry}
    return out


def mix_rates(point) -> list[tuple]:
    """Portugal (Mobi.E): je Preisdimension ein electricEnergyMixOverride mit pricingPolicy + Betrag."""
    out = []
    for ov in as_list(point.get("electricEnergyMixOverride")):
        for r in as_list((ov or {}).get("rates") if isinstance(ov, dict) else None):
            if not isinstance(r, dict):
                continue
            pol = r.get("energyPricingPolicy") or {}
            out.append((str(val(pol.get("pricingPolicy")) or ""), num(val(pol.get("minimumDeliveryFee"))),
                        next(iter(as_list(r.get("applicableCurrency"))), None)))
    return out


MOBIE_NOTE = ("Nur der Preis des Betreibers (OPC) laut Mobi.E; in Portugal kommen meist Mobi.E-Gebühr, "
              "Netzentgelt (TAR), Stromsteuer und MwSt. dazu.")


def tariff_from_mix(mix: list[tuple]) -> dict | None:
    """0,00 heisst hier „nicht veröffentlicht“, nicht „gratis“ – sonst wäre jeder Ladepunkt ohne Preis der billigste."""
    t = {"currency": next((c for _, _, c in mix if c), "EUR"), "energy_per_kwh": None, "time_per_min": None,
         "flat_per_session": None, "idle_per_min": None, "idle_after_min": None, "time_dependent": False,
         "vat": "excl", "tariff_type": "AD_HOC_PAYMENT", "description": MOBIE_NOTE, "plus_fees": True}
    for pol, fee, _ in mix:
        if not fee or fee <= 0:
            continue
        pol = pol.lower()
        if pol == "priceperdeliveryunit" and t["energy_per_kwh"] is None:
            t["energy_per_kwh"] = fee
        elif pol in ("priceperchargingtime", "priceperminute") and t["time_per_min"] is None:
            t["time_per_min"] = fee
        elif pol in ("flatrate", "baseprice") and t["flat_per_session"] is None:
            t["flat_per_session"] = fee
    if all(t[k] is None for k in ("energy_per_kwh", "time_per_min", "flat_per_session")):
        return None
    return t


def apply_dynamic(writer, static_items, dyn: dict, source: str):
    for station, evses, tariffs in static_items:
        writer.station(station)
        for ev in evses:
            d = dyn.get(ev["ref"])
            if d:
                if d.get("status"):
                    ev["status"] = d["status"]
                if d.get("mix") and not d.get("prices"):
                    t = tariff_from_mix(d["mix"])
                    if t:
                        tkey = f"{source}:rp:{ev['ref']}"
                        tariffs[tkey] = {**t, "key": tkey, "updated_at": d.get("ts")}
                        for c in ev["connectors"]:
                            c["tariff_keys"] = [tkey]
                if d.get("prices"):
                    base = next((tariffs[k] for c in ev["connectors"] for k in c["tariff_keys"] if k in tariffs), {})
                    # Nur übernehmen, wenn das Update die Ad-hoc-Rate betrifft (oder keine Referenz hat)
                    if not d.get("rate_id") or not base.get("_rate_id") or d["rate_id"] == base.get("_rate_id"):
                        t = tariff_from_prices(d["prices"], d.get("currency") or base.get("currency"))
                        if t:
                            tkey = f"{source}:rp:{ev['ref']}"
                            tariffs[tkey] = {**t, "key": tkey, "updated_at": d.get("ts")}
                            for c in ev["connectors"]:
                                c["tariff_keys"] = [tkey]
            if ev.get("status") == "REMOVED":
                continue
            writer.evse({k: v for k, v in ev.items() if k != "ref"})
        for t in tariffs.values():
            writer.tariff({k: v for k, v in t.items() if not k.startswith("_")})


# --------------------------------------------------------------------------- Laden

def _xml_to_dict(el):
    """Minimaler XML->JSON-Umbau, damit auch XML-Abzüge mit demselben Code gelesen werden."""
    local = lambda t: t.rsplit("}", 1)[-1]
    d = {}
    for k, v in el.attrib.items():
        k = local(k)
        if k == "type":
            continue
        d["idG" if k == "id" else "versionG" if k == "version" else k] = v
    children = list(el)
    if not children:
        txt = (el.text or "").strip()
        return {"value": txt, **d} if d else txt
    for c in children:
        k = local(c.tag)
        v = _xml_to_dict(c)
        if k in d:
            d[k] = as_list(d[k]) + [v]
        else:
            d[k] = v
    return d


def load_doc(data: bytes) -> dict:
    if data[:2] == b"\x1f\x8b":
        data = gzip.decompress(data)
    s = data.lstrip()
    if s[:1] == b"<":
        root = ET.parse(io.BytesIO(data)).getroot()
        return {"payload": _xml_to_dict(root)} if root.tag.endswith("payload") else _xml_to_dict(root)
    return json.loads(data)


def _read(url, client=None):
    if url.startswith(("http://", "https://")):
        r = (client or httpx).get(url, timeout=300)
        r.raise_for_status()
        return r.content
    return Path(url.removeprefix("file://")).read_bytes()


class DatexIISource:
    """Ein statisches und optional ein dynamisches Dokument (Datei oder URL)."""

    def __init__(self, name, static_url, dynamic_url=None, country="DE", **_):
        self.name, self.static_url, self.dynamic_url, self.country = name, static_url, dynamic_url, country

    def run(self, writer):
        static = list(parse_static(load_doc(_read(self.static_url)), self.name, self.country))
        dyn = parse_dynamic(load_doc(_read(self.dynamic_url))) if self.dynamic_url else {}
        apply_dynamic(writer, static, dyn, self.name)


class DatexXmlStreamSource:
    """Grosse DATEX-II-XML-Dateien (z. B. Portugal/Mobi.E, ~190 MB) stückweise lesen:
    je energyInfrastructureSite bzw. energyInfrastructureSiteStatus ein Teilbaum, danach Speicher freigeben."""

    def __init__(self, name, static_url, dynamic_url=None, country="DE", headers=None, **_):
        self.name, self.static_url, self.dynamic_url, self.country = name, static_url, dynamic_url, country
        self.headers = headers or {}

    def _fetch(self, url, tmp: Path, kind: str) -> Path:
        if not url.startswith(("http://", "https://")):
            return Path(url.removeprefix("file://"))
        dest = tmp / f"{kind}.xml"
        with httpx.stream("GET", url, timeout=600, follow_redirects=True,
                          headers={"User-Agent": "Ladepreise (github.com/ghostrider/chargemap)", **self.headers}) as r:
            r.raise_for_status()
            with open(dest, "wb") as fh:
                for chunk in r.iter_bytes(1 << 20):
                    fh.write(chunk)
        log.info("  %s: %.0f MB geladen", kind, dest.stat().st_size / 1e6)
        return dest

    @staticmethod
    def _iter(path: Path, tag: str):
        with open(path, "rb") as fh:
            opener = gzip.open if fh.read(2) == b"\x1f\x8b" else open
        with opener(path, "rb") as fh:
            for _, el in ET.iterparse(fh, events=("end",)):
                if el.tag.rsplit("}", 1)[-1] == tag:
                    yield _xml_to_dict(el)
                    el.clear()

    def run(self, writer):
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            spath = self._fetch(self.static_url, tmp, "statisch")
            static = []
            for site in self._iter(spath, "energyInfrastructureSite"):
                doc = {"payload": {"energyInfrastructureTable": {"energyInfrastructureSite": site}}}
                static += list(parse_static(doc, self.name, self.country))
            dyn = {}
            if self.dynamic_url:
                try:
                    dpath = self._fetch(self.dynamic_url, tmp, "dynamisch")
                    for ss in self._iter(dpath, "energyInfrastructureSiteStatus"):
                        dyn.update(parse_dynamic({"payload": {"energyInfrastructureSiteStatus": ss}}))
                except Exception as exc:  # Status/Preis-Datei fehlt -> Standorte trotzdem zeigen
                    log.warning("  Dynamische Datei nicht geladen: %r", exc)
            log.info("  %d Stationen, %d Ladepunkte mit Status/Preis", len(static), len(dyn))
            apply_dynamic(writer, static, dyn, self.name)


# --------------------------------------------------------------------------- Mobilithek-Pull

def load_p12(ctx: ssl.SSLContext, path=None, b64=None, password=None):
    """Lädt ein PKCS#12-Zertifikat in den SSL-Kontext (über kurzlebige PEM-Dateien mit Rechten 600)."""
    import base64
    import os
    import tempfile
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.serialization import pkcs12

    data = Path(path).read_bytes() if path else base64.b64decode(b64)
    key, cert, extra = pkcs12.load_key_and_certificates(data, password.encode() if password else None)
    chain = cert.public_bytes(serialization.Encoding.PEM) + b"".join(
        c.public_bytes(serialization.Encoding.PEM) for c in (extra or []))
    key_pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                serialization.NoEncryption())
    with tempfile.TemporaryDirectory() as td:
        cp, kp = Path(td) / "c.pem", Path(td) / "k.pem"
        for f, b in ((cp, chain), (kp, key_pem)):
            f.touch(mode=0o600)
            f.write_bytes(b)
        ctx.load_cert_chain(str(cp), str(kp))
    log.info("  Zertifikat geladen: %s, gültig bis %s", cert.subject.rfc4514_string(),
             cert.not_valid_after_utc.date())


class MobilithekSource:
    """Client-Pull an der Mobilithek (TSSB 6.2.1) mit ETag-Kette.

    Je Betreiber zwei Abonnements (statisch + dynamisch). Erster Abruf mit
    If-Modified-Since 1970 liefert das älteste Paket im Puffer, danach je
    If-None-Match das nächste, bis 304/204 kommt. Statisch: das letzte Paket
    ist der aktuelle Stand. Dynamisch: Snapshot + Deltas werden aufaddiert.
    Stand (ETag, letzter statischer Abzug, aufgelaufene Dynamik) liegt in state/.
    """

    def __init__(self, name, offers, cert=None, key=None, cert_password=None, p12=None, p12_base64=None,
                 base_url=MOBILITHEK_PULL, state_dir="state", max_packages=2000,
                 max_seconds=90, long_poll_seconds=15, **_):
        self.name, self.offers, self.base = name, offers, base_url
        self.max_seconds = float(max_seconds)          # Zeitbudget je Abo und Lauf
        self.long_poll_seconds = float(long_poll_seconds)  # hält der Server so lange, sind wir aktuell
        # certifi statt System-Store: unter Windows fehlt dort sonst die Telekom-Root der Mobilithek
        self.ssl = ssl.create_default_context(cafile=certifi.where())
        if p12 or p12_base64:   # .p12 direkt aus der Mobilithek (Datei oder Base64 aus einem Secret)
            load_p12(self.ssl, p12, p12_base64, cert_password)
        elif cert:              # oder PEM: Zertifikat(+Kette) und privater Schlüssel
            self.ssl.load_cert_chain(cert, key, cert_password)
        else:
            log.warning("  Kein Mobilithek-Zertifikat gesetzt (MOBILITHEK_P12_BASE64 / MOBILITHEK_P12 leer) "
                        "– Abrufe werden abgelehnt")
        self.state = Path(state_dir) / "mobilithek"
        self.max_packages = int(max_packages)

    def _pull(self, client, sub_id, kind):
        """Generator über neue Pakete eines Abos; merkt sich den ETag."""
        sp = self.state / f"{sub_id}.etag.json"
        st = json.loads(sp.read_text()) if sp.exists() else {}
        t0, n = time.monotonic(), 0
        for _ in range(self.max_packages):
            if time.monotonic() - t0 > self.max_seconds:
                log.info("  %s: Zeitbudget erreicht nach %d Paketen, Rest im nächsten Lauf", sub_id, n)
                break
            h = {"Accept-Encoding": "gzip"}
            if st.get("etag"):
                h["If-None-Match"] = st["etag"]
            else:
                h["If-Modified-Since"] = st.get("last_modified") or EPOCH
            t_req = time.monotonic()
            r = client.get(self.base, params={"subscriptionID": sub_id}, headers=h)
            waited = time.monotonic() - t_req
            if r.status_code in (204, 304):
                break
            if r.status_code == 404 and st.get("etag"):
                log.warning("  %s: ETag unbekannt (Puffer abgelaufen) – starte neu", sub_id)
                st = {}
                continue
            if r.status_code >= 400:
                body = " ".join(r.text.split())[:200]
                raise RuntimeError(f"HTTP {r.status_code} für Abo {sub_id}: {body}")
            st = {"etag": r.headers.get("ETag"), "last_modified": r.headers.get("Last-Modified")}
            yield load_doc(r.content)
            n += 1
            sp.parent.mkdir(parents=True, exist_ok=True)
            sp.write_text(json.dumps(st))
            if not st["etag"]:   # ohne ETag (Legacy) nur ein Paket je Lauf
                break
            if waited > self.long_poll_seconds:
                # Server hat auf neue Daten gewartet (Long-Poll): wir sind auf aktuellem Stand
                break

    def run(self, writer):
        self.state.mkdir(parents=True, exist_ok=True)
        with httpx.Client(verify=self.ssl, timeout=300) as client:
            ok = 0
            for offer in self.offers:
                oname = offer.get("name") or str(offer["static"])
                try:
                    self._run_offer(client, writer, offer, oname)
                    ok += 1
                except Exception as exc:  # ein Betreiber stoppt nicht die anderen
                    log.error("  %s: %s: %s", oname, type(exc).__name__, exc)
            if self.offers and not ok:
                raise RuntimeError("kein Mobilithek-Angebot konnte abgerufen werden")

    def _run_offer(self, client, writer, offer, oname):
        src = f"{self.name}:{oname}"
        # statisch: letztes Paket gewinnt, auf Platte behalten
        spath = self.state / f"{offer['static']}.static.json.gz"
        for doc in self._pull(client, offer["static"], "static"):
            with gzip.open(spath, "wt", encoding="utf-8") as fh:
                json.dump(doc, fh)
        if not spath.exists():
            log.warning("  %s: noch kein statischer Abzug", oname)
            return
        with gzip.open(spath, "rt", encoding="utf-8") as fh:
            static = list(parse_static(json.load(fh), src))
        for station, _, _ in static:   # Anbieter-Filter in der Webseite
            station["feed"] = oname
        # dynamisch: Snapshot + Deltas zusammenführen
        dyn = {}
        if offer.get("dynamic"):
            dpath = self.state / f"{offer['dynamic']}.dyn.json"
            dyn = json.loads(dpath.read_text()) if dpath.exists() else {}
            try:
                for doc in self._pull(client, offer["dynamic"], "dynamic"):
                    for ref, entry in parse_dynamic(doc).items():
                        dyn[ref] = {**dyn.get(ref, {}), **entry}
            except Exception as exc:  # ohne Dynamik trotzdem die statischen Preise zeigen
                log.warning("  %s: dynamische Daten nicht abrufbar: %s", oname, exc)
            dpath.write_text(json.dumps(dyn))
        apply_dynamic(writer, static, dyn, src)
        log.info("  %s: %d Stationen, %d Status", oname, len(static), len(dyn))
