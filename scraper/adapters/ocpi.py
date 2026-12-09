"""OCPI-Adapter.

* `OcpiFileSource` – lädt komplette OCPI-Dumps (Locations + Tariffs) als (gz-)JSON,
  z.B. vom niederländischen National Access Point NDW (opendata.ndw.nu).
* `OcpiApiSource` – liest ein OCPI-2.2.1/2.3-Endpunktpaar (…/locations, …/tariffs)
  mit Token und Pagination, z.B. eines Betreibers oder eines NAP mit OCPI-Schnittstelle.
"""
import gzip
import json
import logging
import tempfile
from pathlib import Path
from typing import Iterator

import httpx

from ..tariffs import TYPE_PREFERENCE, normalize_ocpi_tariff

log = logging.getLogger(__name__)

try:
    import ijson  # Streaming-Parser für sehr grosse Dateien
except ImportError:  # pragma: no cover
    ijson = None

UA = "ladepreise-scraper/1.0 (+Preistransparenz, AFIR Art. 20)"


# --------------------------------------------------------------------------- helpers

def _power_kw(conn: dict) -> float | None:
    try:
        return _power_kw_raw(conn)
    except (TypeError, ValueError):
        return None


def _power_kw_raw(conn: dict) -> float | None:
    if conn.get("max_electric_power"):
        return round(float(conn["max_electric_power"]) / 1000.0, 1)
    v, a = conn.get("max_voltage") or conn.get("voltage"), conn.get("max_amperage") or conn.get("amperage")
    if v and a:
        pt = conn.get("power_type") or ""
        phases = 3 if pt.startswith("AC_3") else 1
        factor = 3 ** 0.5 if phases == 3 and float(v) > 300 else phases
        # AC_3_PHASE wird oft mit 230 V angegeben -> 3 * 230 * A; mit 400 V -> sqrt(3) * 400 * A
        return round(float(v) * float(a) * factor / 1000.0, 1)
    return None


def tariff_key(source: str, country: str, party: str, tid: str) -> str:
    return f"{source}:{country}:{party}:{tid}"


def map_location(source: str, loc: dict):
    """OCPI Location -> (station, [evses]). Gibt None zurück, wenn Koordinaten fehlen."""
    coords = loc.get("coordinates") or {}
    try:
        lat, lon = float(coords["latitude"]), float(coords["longitude"])
    except (KeyError, TypeError, ValueError):
        return None
    if loc.get("publish") is False:
        return None
    cc = loc.get("country_code") or loc.get("country") or ""
    party = loc.get("party_id") or ""
    sid = f"{source}:{cc}:{party}:{loc.get('id')}"
    operator = (loc.get("operator") or {}).get("name") or (loc.get("owner") or {}).get("name") or party
    station = {
        "id": sid,
        "name": loc.get("name") or loc.get("address"),
        "address": loc.get("address"),
        "postal_code": loc.get("postal_code"),
        "city": loc.get("city"),
        "country": loc.get("country") or cc,
        "lat": lat,
        "lon": lon,
        "operator": operator,
        "twentyfourseven": (loc.get("opening_times") or {}).get("twentyfourseven"),
        "updated_at": loc.get("last_updated"),
    }
    evses = []
    for ev in loc.get("evses") or []:
        if ev.get("status") == "REMOVED":
            continue
        conns, max_kw, ptype = [], None, None
        for c in ev.get("connectors") or []:
            kw = _power_kw(c)
            pt = c.get("power_type") or ""
            if pt:  # ein DC-Stecker macht den Ladepunkt zum DC-Ladepunkt
                ptype = "DC" if pt == "DC" or ptype == "DC" else "AC"
            if kw is not None:
                max_kw = max(max_kw or 0, kw)
            conns.append({
                "standard": c.get("standard"),
                "format": c.get("format"),
                "power_type": pt,
                "power_kw": kw,
                "tariff_keys": [tariff_key(source, cc, party, t) for t in (c.get("tariff_ids") or ([c["tariff_id"]] if c.get("tariff_id") else []))],
            })
        evses.append({
            "id": f"{sid}:{ev.get('uid')}",
            "station_id": sid,
            "evse_id": ev.get("evse_id"),
            "status": ev.get("status"),
            "max_power_kw": max_kw,
            "power_type": ptype,
            "connectors": conns,
            "updated_at": ev.get("last_updated"),
        })
    return station, evses


def map_tariff(source: str, t: dict) -> dict:
    n = normalize_ocpi_tariff(t)
    n["key"] = tariff_key(source, t.get("country_code") or "", t.get("party_id") or "", t.get("id"))
    n["updated_at"] = t.get("last_updated")
    return n


def feed_tariffs(writer, source, items):
    bad = 0
    for t in items:
        try:
            writer.tariff(map_tariff(source, t))
        except Exception as exc:  # einzelner kaputter Eintrag stoppt nicht die Quelle
            bad += 1
            if bad <= 3:
                log.warning("  Tarif %s übersprungen: %r", t.get("id") if isinstance(t, dict) else "?", exc)
    if bad:
        log.warning("  %d Tarife übersprungen", bad)


def feed_locations(writer, source, items):
    bad = 0
    for loc in items:
        try:
            mapped = map_location(source, loc)
        except Exception as exc:
            bad += 1
            if bad <= 3:
                log.warning("  Standort %s übersprungen: %r", loc.get("id") if isinstance(loc, dict) else "?", exc)
            continue
        if not mapped:
            continue
        station, evses = mapped
        writer.station(station)
        for e in evses:
            writer.evse(e)
    if bad:
        log.warning("  %d Standorte übersprungen", bad)


# --------------------------------------------------------------------------- file source

def _download(url: str, dest: Path, timeout=600):
    log.info("Lade %s", url)
    with httpx.stream("GET", url, headers={"User-Agent": UA}, timeout=timeout, follow_redirects=True) as r:
        r.raise_for_status()
        with open(dest, "wb") as fh:
            for chunk in r.iter_bytes(1 << 20):
                fh.write(chunk)


def _open(path: Path):
    with open(path, "rb") as fh:
        magic = fh.read(2)
    return gzip.open(path, "rb") if magic == b"\x1f\x8b" else open(path, "rb")


def iter_json_items(path: Path) -> Iterator[dict]:
    """Iteriert Objekte aus `[...]`, `{"data": [...]}` – streamend, falls ijson vorhanden."""
    with _open(path) as fh:
        head = fh.read(4096).lstrip()
    first = head[:1]
    if ijson is not None:
        prefix = "item" if first == b"[" else "data.item"
        with _open(path) as fh:
            for obj in ijson.items(fh, prefix, use_float=True):
                yield obj
        return
    with _open(path) as fh:
        data = json.load(fh)
    if isinstance(data, dict):
        data = data.get("data") or []
    yield from data


class OcpiFileSource:
    def __init__(self, name: str, locations_url: str, tariffs_url: str | None = None, **_):
        self.name = name
        self.locations_url = locations_url
        self.tariffs_url = tariffs_url

    def _local(self, url: str, tmp: Path, fname: str) -> Path:
        if url.startswith(("http://", "https://")):
            p = tmp / fname
            _download(url, p)
            return p
        return Path(url.removeprefix("file://"))

    def run(self, writer):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            if self.tariffs_url:
                feed_tariffs(writer, self.name, iter_json_items(self._local(self.tariffs_url, tmp, "tariffs.json")))
            feed_locations(writer, self.name, iter_json_items(self._local(self.locations_url, tmp, "locations.json")))


# --------------------------------------------------------------------------- API source

class OcpiApiSource:
    """OCPI-Sender-Interface (Pull). Erwartet die Modul-URLs direkt (aus /versions/2.2.1)."""

    def __init__(self, name: str, locations_url: str, tariffs_url: str | None = None,
                 token: str | None = None, page_size: int = 500, **_):
        self.name = name
        self.locations_url = locations_url
        self.tariffs_url = tariffs_url
        self.headers = {"User-Agent": UA}
        if token:
            self.headers["Authorization"] = f"Token {token}"
        self.page_size = page_size

    def _pages(self, url: str) -> Iterator[dict]:
        params = {"limit": self.page_size, "offset": 0}
        with httpx.Client(headers=self.headers, timeout=120, follow_redirects=True) as c:
            while url:
                r = c.get(url, params=params)
                r.raise_for_status()
                body = r.json()
                items = body.get("data") if isinstance(body, dict) else body
                for it in items or []:
                    yield it
                nxt = r.links.get("next", {}).get("url")
                if nxt:
                    url, params = nxt, None
                elif params is not None and items and len(items) >= params["limit"]:
                    params["offset"] += len(items)  # Fallback, falls kein Link-Header
                else:
                    url = None

    def run(self, writer):
        if self.tariffs_url:
            feed_tariffs(writer, self.name, self._pages(self.tariffs_url))
        feed_locations(writer, self.name, self._pages(self.locations_url))


def best_tariff_key(keys: list[str], tariffs: dict) -> str | None:
    """Wählt aus mehreren Tarif-IDs eines Connectors den Ad-hoc-Tarif."""
    known = [k for k in keys if k in tariffs]
    if not known:
        return None
    return min(known, key=lambda k: TYPE_PREFERENCE.get(tariffs[k].get("tariff_type"), 5))
