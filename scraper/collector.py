"""Sammelt die normalisierten Daten einer Quelle im Speicher (statt Datenbank)."""
import gzip
import json
import time
from pathlib import Path


def now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


class Collector:
    """Gleiche Schnittstelle, die die Adapter bedienen: station(), evse(), tariff()."""

    def __init__(self, source: str):
        self.source = source
        self.ts = now_iso()
        self.stations: dict[str, dict] = {}
        self.evses: dict[str, list] = {}  # station_id -> [evse]
        self.tariffs: dict[str, dict] = {}

    # --- Adapter-Schnittstelle
    def station(self, s: dict):
        self.stations[s["id"]] = {**s, "source": self.source}

    def evse(self, e: dict):
        self.evses.setdefault(e["station_id"], []).append(e)

    def tariff(self, t: dict):
        t = {k: v for k, v in t.items() if k != "raw"}
        t.setdefault("updated_at", self.ts)
        self.tariffs[t["key"]] = t

    # --- Zähler
    @property
    def n_stations(self):
        return len(self.stations)

    @property
    def n_evses(self):
        return sum(len(v) for v in self.evses.values())

    @property
    def n_tariffs(self):
        return len(self.tariffs)

    # --- Zwischenspeicher: letzter erfolgreicher Abzug je Quelle
    def save(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        with gzip.open(tmp, "wt", encoding="utf-8") as fh:
            json.dump({"source": self.source, "ts": self.ts, "stations": self.stations,
                       "evses": self.evses, "tariffs": self.tariffs}, fh, ensure_ascii=False)
        tmp.replace(path)

    @classmethod
    def load(cls, path: Path) -> "Collector":
        with gzip.open(path, "rt", encoding="utf-8") as fh:
            d = json.load(fh)
        c = cls(d["source"])
        c.ts, c.stations, c.evses, c.tariffs = d["ts"], d["stations"], d["evses"], d["tariffs"]
        return c
