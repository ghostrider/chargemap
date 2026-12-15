"""Schreibt die gesammelten Daten als statische JSON-Kacheln für die Webseite.

Ausgabe (Standard: web/data/):

    index.json                 Metadaten: Kachelgrösse, vorhandene Kacheln, Quellen, Stand
    tiles/<iy>_<ix>.json       Stationen + verwendete Tarife einer Kachel
    history/<iy>_<ix>.json     Preisverlauf der Tarife dieser Kachel

Kachel-ID: iy = floor(lat / TILE_DEG), ix = floor(lon / TILE_DEG).
Bei 0,25° ist eine Kachel in Mitteleuropa ca. 28 x 18 km gross.
"""
import json
import math
import shutil
from pathlib import Path

from .adapters.ocpi import best_tariff_key
from .collector import Collector, now_iso

TILE_DEG = 0.25
PRICE_FIELDS = ("energy_per_kwh", "time_per_min", "flat_per_session", "idle_per_min")
TARIFF_OUT = ("tariff_type", "currency", "energy_per_kwh", "time_per_min", "flat_per_session",
              "idle_per_min", "idle_after_min", "time_dependent", "description", "updated_at", "plus_fees")


def tile_id(lat: float, lon: float) -> str:
    return f"{math.floor(lat / TILE_DEG)}_{math.floor(lon / TILE_DEG)}"


def _write_json(path: Path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    tmp.replace(path)


def _clean(d: dict) -> dict:
    return {k: v for k, v in d.items() if v is not None and v != []}


def export(collectors: list[Collector], out_dir: Path, state_dir: Path, source_status: list[dict], demo=False,
           labels: dict | None = None):
    tiles: dict[str, dict] = {}
    providers: dict[str, dict] = {}   # Anbieter-ID -> {label, stations}
    for col in collectors:
        for sid, st in col.stations.items():
            points = []
            for e in col.evses.get(sid, []):
                conns = []
                for c in e.get("connectors") or []:
                    tk = best_tariff_key(c.get("tariff_keys") or [], col.tariffs)
                    conns.append(_clean({"std": c.get("standard"), "kw": c.get("power_kw"),
                                         "pt": c.get("power_type"), "t": tk}))
                points.append(_clean({"id": e.get("evse_id"), "s": e.get("status"),
                                      "kw": e.get("max_power_kw"), "pt": e.get("power_type"), "c": conns}))
            if not points:
                continue
            tid = tile_id(st["lat"], st["lon"])
            # Anbieter = Angebot innerhalb einer Quelle (z.B. mobilithek:evry) oder die Quelle selbst
            prov = f"{col.source}:{st['feed']}" if st.get("feed") else col.source
            pv = providers.setdefault(prov, {"id": prov, "stations": 0, "tiles": set(),
                                             "label": (labels or {}).get(prov) or st.get("feed") or col.source})
            pv["stations"] += 1
            pv["tiles"].add(tid)
            tile = tiles.setdefault(tid, {"stations": [], "tariffs": {}})
            for p in points:
                for c in p.get("c", []):
                    if c.get("t") and c["t"] not in tile["tariffs"]:
                        t = col.tariffs[c["t"]]
                        tile["tariffs"][c["t"]] = _clean({k: t.get(k) for k in TARIFF_OUT})
            tile["stations"].append(_clean({
                "id": sid, "name": st.get("name"), "addr": st.get("address"), "zip": st.get("postal_code"),
                "city": st.get("city"), "cc": st.get("country"), "lat": round(st["lat"], 6),
                "lon": round(st["lon"], 6), "op": st.get("operator"), "h24": st.get("twentyfourseven"),
                "src": st.get("source"), "prov": prov, "p": points,
            }))

    # Ausgabe neu aufbauen (alte Kacheln entfernen, die es nicht mehr gibt)
    for sub in ("tiles", "history"):
        shutil.rmtree(out_dir / sub, ignore_errors=True)
    ts = now_iso()
    hist_state = state_dir / "history"
    for tid, tile in tiles.items():
        _write_json(out_dir / "tiles" / f"{tid}.json", {"generated_at": ts, **tile})
        # Preisverlauf fortschreiben: nur bei Änderung einen neuen Eintrag
        hpath = hist_state / f"{tid}.json"
        hist = json.loads(hpath.read_text()) if hpath.exists() else {}
        for key, t in tile["tariffs"].items():
            row = [t.get(f) for f in PRICE_FIELDS]
            series = hist.setdefault(key, [])
            if not series or series[-1][1:] != row:
                series.append([ts, *row])
        hist = {k: v for k, v in hist.items() if k in tile["tariffs"]}
        _write_json(hpath, hist)
        _write_json(out_dir / "history" / f"{tid}.json", hist)

    _write_json(out_dir / "index.json", {
        "generated_at": ts,
        "tile_deg": TILE_DEG,
        "history_fields": ["seen_at", *PRICE_FIELDS],
        "tiles": {tid: len(t["stations"]) for tid, t in sorted(tiles.items())},
        "totals": {"stations": sum(len(t["stations"]) for t in tiles.values()),
                   "tariffs": len({k for t in tiles.values() for k in t["tariffs"]})},
        "sources": source_status,
        # Anbieter mit ihren Kacheln: ohne Umkreis lädt die Seite nur die Kacheln der gewählten Anbieter
        "providers": [{**p, "tiles": sorted(p["tiles"])}
                      for p in sorted(providers.values(), key=lambda p: p["label"].lower())],
        **({"demo": True} if demo else {}),
    })
    return len(tiles)
