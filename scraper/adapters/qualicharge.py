"""Frankreich: QualiCharge-Export auf data.gouv.fr (Licence Ouverte 2.0).

Datensatz „Infrastructures de recharge pour véhicules électriques – Données ouvertes“
mit drei CSV-Dateien:

    statique   eine Zeile pro Ladepunkt (Schema IRVE statique): Station, Koordinaten, Leistung, Stecker
    dynamique  Status je Ladepunkt (etat_pdc, occupation_pdc)
    tarifs     OCPI-Tariff-Objekt (Spalte raw) + Liste der Ladepunkte (id_pdc_itinerance)

Die Ressourcen werden über die stabile data.gouv-URL /api/1/datasets/r/<resource_id> geladen.
"""
import ast
import csv
import json
import logging
import re
import sys
import tempfile
import time
from pathlib import Path

from .ocpi import _download, _open, map_tariff

log = logging.getLogger("scraper.qualicharge")
csv.field_size_limit(min(sys.maxsize, 2**31 - 1))

DATAGOUV = "https://www.data.gouv.fr/api/1/datasets/r/"
DEFAULT_RESOURCES = {
    "static": "8bb0a6e2-1016-42ba-aaee-f72f55c82e9f",
    "dynamic": "411443b1-6667-473f-8217-1c57c167408f",
    "tariffs": "95b787a1-3c50-4bad-a51c-fa90ccc6661c",
}

PLUGS = (  # Spalte im Schema IRVE -> OCPI ConnectorType
    ("prise_type_combo_ccs", "IEC_62196_T2_COMBO", "DC"),
    ("prise_type_chademo", "CHADEMO", "DC"),
    ("prise_type_2", "IEC_62196_T2", "AC"),
    ("prise_type_ef", "DOMESTIC_E", "AC"),
)


def _true(v) -> bool:
    return str(v or "").strip().lower() in ("true", "1", "oui", "yes", "t")


def _float(v):
    try:
        return float(str(v).replace(",", "."))
    except (TypeError, ValueError):
        return None


def _list(v) -> list[str]:
    """id_pdc_itinerance: JSON-/Python-Liste, Postgres-Array oder kommagetrennt."""
    if isinstance(v, list):
        return [str(x) for x in v]
    s = str(v or "").strip()
    if not s:
        return []
    if s.startswith("["):
        for parse in (json.loads, ast.literal_eval):
            try:
                return [str(x) for x in parse(s)]
            except Exception:
                pass
    s = s.strip("{}[]")
    return [x.strip().strip("'\"") for x in s.split(",") if x.strip()]


def coords(row: dict):
    """(lat, lon) aus coordonneesXY "[lon, lat]" oder separaten Spalten."""
    xy = row.get("coordonneesXY") or row.get("coordonnees_xy")
    if xy:
        nums = re.findall(r"-?\d+(?:\.\d+)?", xy)
        if len(nums) >= 2:
            lon, lat = float(nums[0]), float(nums[1])
            return lat, lon
    for la, lo in (("consolidated_latitude", "consolidated_longitude"), ("latitude", "longitude"), ("lat", "lon")):
        lat, lon = _float(row.get(la)), _float(row.get(lo))
        if lat is not None and lon is not None:
            return lat, lon
    return None


def split_address(addr: str | None):
    """'12 rue X 75001 Paris' -> (Strasse, PLZ, Ort), so gut es geht."""
    if not addr:
        return None, None, None
    m = re.search(r"\b(\d{5})\b\s*(.*)$", addr)
    if not m:
        return addr, None, None
    street = addr[:m.start()].strip(" ,")
    return street or addr, m.group(1), (m.group(2).strip(" ,") or None)


def status_of(row: dict) -> str:
    etat = (row.get("etat_pdc") or "").lower()
    occ = (row.get("occupation_pdc") or "").lower()
    if etat == "hors_service":
        return "OUTOFORDER"
    if etat == "en_service":
        return {"libre": "AVAILABLE", "occupe": "CHARGING", "reserve": "RESERVED"}.get(occ, "UNKNOWN")
    return "UNKNOWN"


def _rows(path: Path):
    with _open(path) as raw:
        text = (line.decode("utf-8-sig", "replace") for line in raw)
        first = next(text, "")
        delim = ";" if first.count(";") > first.count(",") else ","
        yield from csv.DictReader(_chain(first, text), delimiter=delim)


def _chain(first, rest):
    yield first
    yield from rest


def _ts(s: str | None) -> float | None:
    if not s:
        return None
    s = s.strip().replace(" ", "T").replace("Z", "+00:00")
    try:
        from datetime import datetime
        return datetime.fromisoformat(s).timestamp()
    except ValueError:
        return None


def active(row: dict, now: float) -> bool:
    start, end = _ts(row.get("start")), _ts(row.get("end"))
    return (start is None or start <= now) and (end is None or end > now)


class QualiChargeSource:
    def __init__(self, name: str, static_url: str | None = None, dynamic_url: str | None = None,
                 tariffs_url: str | None = None, **_):
        self.name = name
        self.urls = {
            "static": static_url or DATAGOUV + DEFAULT_RESOURCES["static"],
            "dynamic": dynamic_url or DATAGOUV + DEFAULT_RESOURCES["dynamic"],
            "tariffs": tariffs_url or DATAGOUV + DEFAULT_RESOURCES["tariffs"],
        }

    def _local(self, kind: str, tmp: Path) -> Path:
        url = self.urls[kind]
        if url.startswith(("http://", "https://")):
            p = tmp / f"{kind}.csv"
            _download(url, p)
            return p
        return Path(url.removeprefix("file://"))

    # ------------------------------------------------------------------ Tarife
    def tariffs(self, writer, path: Path) -> dict[str, list[str]]:
        """Schreibt die gültigen Tarife; gibt pdc -> [tariff_key] zurück."""
        now, by_pdc, bad = time.time(), {}, 0
        for row in _rows(path):
            if not active(row, now):
                continue
            try:
                raw = row.get("raw")
                t = json.loads(raw) if isinstance(raw, str) else raw
                if not isinstance(t, dict):
                    raise ValueError("raw ist kein Objekt")
                t.setdefault("id", row.get("id"))
                n = map_tariff(self.name, t)
            except Exception as exc:
                bad += 1
                if bad <= 3:
                    log.warning("  Tarif %s übersprungen: %r", row.get("id"), exc)
                continue
            writer.tariff(n)
            for pdc in _list(row.get("id_pdc_itinerance")):
                by_pdc.setdefault(pdc, []).append(n["key"])
        if bad:
            log.warning("  %d Tarife übersprungen", bad)
        return by_pdc

    # ------------------------------------------------------------------ Status
    @staticmethod
    def statuses(path: Path) -> dict[str, tuple[str, str | None]]:
        out = {}
        for row in _rows(path):
            pdc = row.get("id_pdc_itinerance")
            if pdc:
                out[pdc] = (status_of(row), row.get("horodatage"))
        return out

    # ------------------------------------------------------------------ Stationen
    def stations(self, writer, path: Path, tariffs_by_pdc: dict, status: dict):
        stations, evses, bad = {}, [], 0
        for row in _rows(path):
            try:
                pdc = (row.get("id_pdc_itinerance") or "").strip()
                if not pdc:
                    continue
                c = coords(row)
                if not c or not (-90 <= c[0] <= 90 and -180 <= c[1] <= 180):
                    continue
                st_key = (row.get("id_station_itinerance") or "").strip() or f"{c[0]:.5f},{c[1]:.5f}"
                sid = f"{self.name}:FR:{st_key}"
                if sid not in stations:
                    street, plz, city = split_address(row.get("adresse_station"))
                    stations[sid] = {
                        "id": sid,
                        "name": row.get("nom_station") or street,
                        "address": street,
                        "postal_code": row.get("consolidated_code_postal") or plz,
                        "city": row.get("consolidated_commune") or city,
                        "country": "FR",
                        "lat": c[0], "lon": c[1],
                        "operator": row.get("nom_enseigne") or row.get("nom_operateur") or row.get("nom_amenageur"),
                        "twentyfourseven": (row.get("horaires") or "").strip() == "24/7" or None,
                        "updated_at": row.get("date_maj"),
                    }
                kw = _float(row.get("puissance_nominale"))
                if kw and kw > 1000:  # vereinzelt in W statt kW
                    kw = round(kw / 1000.0, 1)
                plugs = [(std, pt) for col, std, pt in PLUGS if _true(row.get(col))]
                ptype = "DC" if any(pt == "DC" for _, pt in plugs) else ("AC" if plugs else None)
                tks = tariffs_by_pdc.get(pdc, [])
                conns = [{"standard": std, "format": None, "power_type": pt, "power_kw": kw, "tariff_keys": tks}
                         for std, pt in plugs] or [{"standard": None, "format": None, "power_type": ptype,
                                                    "power_kw": kw, "tariff_keys": tks}]
                st, ts = status.get(pdc, ("UNKNOWN", None))
                evses.append({
                    "id": f"{sid}:{pdc}", "station_id": sid, "evse_id": pdc, "status": st,
                    "max_power_kw": kw, "power_type": ptype, "connectors": conns,
                    "updated_at": ts or row.get("date_maj"),
                })
            except Exception as exc:
                bad += 1
                if bad <= 3:
                    log.warning("  Ladepunkt %s übersprungen: %r", row.get("id_pdc_itinerance"), exc)
        seen = set()
        for s in stations.values():
            writer.station(s)
        for e in evses:  # doppelte Ladepunkte (mehrfach gemeldet) nur einmal
            if e["id"] in seen:
                continue
            seen.add(e["id"])
            writer.evse(e)
        if bad:
            log.warning("  %d Ladepunkte übersprungen", bad)
        with_t = sum(1 for e in evses if any(c["tariff_keys"] for c in e["connectors"]))
        log.info("  QualiCharge: %d Stationen, %d Ladepunkte, davon %d mit Tarif", len(stations), len(seen), with_t)

    def run(self, writer):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            by_pdc = self.tariffs(writer, self._local("tariffs", tmp))
            try:
                status = self.statuses(self._local("dynamic", tmp))
            except Exception as exc:  # Status ist nett, aber nicht nötig
                log.warning("  Dynamische Daten nicht geladen: %r", exc)
                status = {}
            self.stations(writer, self._local("static", tmp), by_pdc, status)
