"""Finnland: nationaler AFIR-Feed von Fintraffic (afir.digitraffic.fi), offen, ohne Schlüssel.

Fintraffic sammelt die OCPI-Daten der finnischen Betreiber und veröffentlicht sie als einen
Dienst – inhaltlich OCPI 2.2.1, aber mit camelCase-Schlüsseln und auf drei Endpunkte verteilt:

    /locations/all           GeoJSON-FeatureCollection, ein OCPI-Standort je Feature
    /locations/statuses/all  Live-Status je EVSE-ID
    /tariffs/all             OCPI-Tarife (Ad-hoc-Preis), über tariffIds referenziert

Der Server verlangt einen Header "Digitraffic-User" und gzip (sonst HTTP 406).
Preise sind netto (taxIncluded = NO) mit MwSt.-Satz je Komponente – die Normalisierung
schlägt die MwSt. wie bei OCPI üblich auf.
"""
import gzip
import json
import logging
import re
from pathlib import Path

import httpx

from .ocpi import UA, feed_locations, feed_tariffs

log = logging.getLogger("scraper.fintraffic")
BASE = "https://afir.digitraffic.fi/api/charging-network/v1"
_CAMEL = re.compile(r"(?<!^)(?=[A-Z])")


def snake(obj):
    """camelCase-Schlüssel rekursiv in snake_case (maxElectricPower -> max_electric_power)."""
    if isinstance(obj, dict):
        return {_CAMEL.sub("_", k).lower(): snake(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [snake(x) for x in obj]
    return obj


def to_ocpi_location(feature: dict, statuses: dict) -> dict | None:
    p = feature.get("properties") or {}
    coords = (feature.get("geometry") or {}).get("coordinates") or []
    if len(coords) < 2:
        return None
    addr = p.get("address") or {}
    op = ((p.get("operator") or {}).get("details") or {}).get("name")
    evses = []
    for e in p.get("evses") or []:
        eid = e.get("id")
        evses.append({
            "uid": eid, "evse_id": eid, "status": statuses.get(eid),
            "connectors": [snake(c) for c in e.get("connectors") or []],
        })
    return {
        "id": p.get("id"), "name": p.get("name"),
        "address": addr.get("street"), "city": addr.get("city"), "postal_code": addr.get("postalCode"),
        "country": "FI", "country_code": "FI", "party_id": "",
        "coordinates": {"latitude": coords[1], "longitude": coords[0]},
        "operator": {"name": op} if op else None,
        "evses": evses,
    }


def to_ocpi_tariff(t: dict) -> dict:
    out = snake(t)
    out["country_code"], out["party_id"] = "FI", ""
    return out


class FintrafficSource:
    def __init__(self, name: str, base_url: str = BASE, locations_file: str | None = None,
                 statuses_file: str | None = None, tariffs_file: str | None = None, **_):
        self.name = name
        self.base = base_url.rstrip("/")
        self.files = {"locations": locations_file, "statuses": statuses_file, "tariffs": tariffs_file}

    def _get(self, client, kind: str, path: str) -> list:
        key = {"locations": "features", "statuses": "statuses", "tariffs": "tariffs"}[kind]
        if self.files[kind]:  # lokale Datei (Tests)
            p = Path(self.files[kind])
            raw = gzip.open(p, "rt", encoding="utf-8") if p.suffix == ".gz" else open(p, encoding="utf-8")
            with raw as fh:
                return json.load(fh).get(key) or []
        items, url, params, cursor = [], f"{self.base}{path}/all", None, None
        for _ in range(200):
            r = client.get(url, params=params)
            r.raise_for_status()
            body = r.json()
            items += body.get(key) or []
            nxt = (body.get("pagination") or {}).get("nextCursor")
            if not nxt or nxt == cursor:
                break
            cursor = nxt
            # /all liefert alles; falls doch ein Cursor kommt: auf die seitenweise Variante wechseln
            url, params = f"{self.base}{path}", {"limit": 500, "cursor": nxt}
        return items

    def run(self, writer):
        headers = {"Digitraffic-User": UA, "User-Agent": UA, "Accept-Encoding": "gzip",
                   "Accept": "application/json, application/geo+json"}
        with httpx.Client(headers=headers, timeout=300, follow_redirects=True) as c:
            tariffs = self._get(c, "tariffs", "/tariffs")
            try:
                statuses = {s.get("evseId"): s.get("status") for s in self._get(c, "statuses", "/locations/statuses")}
            except Exception as exc:  # Status ist nett, aber nicht nötig
                log.warning("  Status nicht geladen: %r", exc)
                statuses = {}
            features = self._get(c, "locations", "/locations")
        log.info("  Fintraffic: %d Standorte, %d Tarife, %d Status", len(features), len(tariffs), len(statuses))
        feed_tariffs(writer, self.name, (to_ocpi_tariff(t) for t in tariffs))
        feed_locations(writer, self.name, filter(None, (to_ocpi_location(f, statuses) for f in features)))
