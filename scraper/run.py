"""Scraper: Quellen abrufen -> statische JSON-Dateien für die Webseite schreiben.

    python -m scraper.run                         # alle aktivierten Quellen
    python -m scraper.run --source ndw            # nur eine Quelle (andere aus Zwischenspeicher)
    python -m scraper.run --out web/data --state state

`state/` enthält den letzten erfolgreichen Abzug je Quelle und den Preisverlauf.
Fällt eine Quelle aus, werden ihre letzten guten Daten weiter veröffentlicht.
"""
import argparse
import logging
import os
import tomllib
from pathlib import Path

from .adapters.datex2 import DatexIISource, DatexXmlStreamSource, MobilithekSource
from .adapters.ocpi import OcpiApiSource, OcpiFileSource
from .adapters.fintraffic import FintrafficSource
from .adapters.qualicharge import QualiChargeSource
from .collector import Collector, now_iso
from .export import export

ADAPTERS = {"ocpi_file": OcpiFileSource, "ocpi_api": OcpiApiSource, "datex2": DatexIISource,
            "mobilithek": MobilithekSource, "qualicharge": QualiChargeSource, "datex2_xml": DatexXmlStreamSource,
            "fintraffic": FintrafficSource}
log = logging.getLogger("scraper")


def expand_env(v):
    if isinstance(v, str) and v.startswith("env:"):
        return os.environ.get(v[4:])
    if isinstance(v, dict):
        return {k: expand_env(x) for k, x in v.items()}
    if isinstance(v, list):
        return [expand_env(x) for x in v]
    return v


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default="sources.toml")
    ap.add_argument("--labels", default="labels.toml", help="Anzeigenamen der Anbieter")
    ap.add_argument("--out", default="web/data", help="Zielordner der JSON-Dateien")
    ap.add_argument("--state", default="state", help="Zwischenspeicher + Preisverlauf")
    ap.add_argument("--source", action="append", help="nur diese Quelle(n) neu abrufen")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)  # keine Zeile pro HTTP-Anfrage

    with open(args.config, "rb") as fh:
        cfg = tomllib.load(fh)
    out, state = Path(args.out), Path(args.state)

    collectors, status = [], []
    for src in cfg.get("source", []):
        name = src["name"]
        if not src.get("enabled", True):
            continue
        cache = state / "sources" / f"{name}.json.gz"
        col, ok, err = None, False, None
        if not args.source or name in args.source:
            log.info("Quelle %s (%s) …", name, src["type"])
            try:
                params = {k: expand_env(v) for k, v in src.items() if k not in ("type", "enabled")}
                params["state_dir"] = str(state)
                col = Collector(name)
                ADAPTERS[src["type"]](**params).run(col)
                col.save(cache)
                ok = True
                log.info("  ok: %d Stationen, %d Ladepunkte, %d Tarife", col.n_stations, col.n_evses, col.n_tariffs)
            except Exception as exc:  # eine kaputte Quelle stoppt die anderen nicht
                err = f"{type(exc).__name__}: {exc}"[:300]
                log.exception("  Fehler: %s", err)
                col = None
        if col is None and cache.exists():
            col = Collector.load(cache)
            log.info("  verwende Zwischenspeicher vom %s", col.ts)
        if col is not None:
            collectors.append(col)
        status.append({"name": name, "ok": ok, "data_from": col.ts if col else None,
                       "stations": col.n_stations if col else 0, "tariffs": col.n_tariffs if col else 0,
                       "error": err, "checked_at": now_iso()})

    labels = {}   # Anzeigenamen der Anbieter, getrennt von sources.toml (konfliktfreie Merges)
    if Path(args.labels).exists():
        with open(args.labels, "rb") as fh:
            labels = tomllib.load(fh)
    n = export(collectors, out, state, status, demo=bool(cfg.get("demo")), labels=labels)
    log.info("%d Kacheln nach %s geschrieben", n, out)


if __name__ == "__main__":
    main()
