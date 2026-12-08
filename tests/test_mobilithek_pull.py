"""Simuliert den Mobilithek-Client-Pull (ETag-Kette, Snapshot + Delta) ohne Netz."""
import copy, gzip, json, sys, tempfile
from pathlib import Path
import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from scraper.adapters import datex2
from scraper.collector import Collector

FIX = Path(__file__).parent / "fixtures"
static = json.loads((FIX / "afir_static_beispiel.json").read_text())
snap = json.loads((FIX / "afir_dynamic_beispiel.json").read_text())
delta = copy.deepcopy(snap)
rp = delta["messageContainer"]["payload"][0]["aegiEnergyInfrastructureStatusPublication"]["energyInfrastructureSiteStatus"][0]["energyInfrastructureStationStatus"][0]["refillPointStatus"][0]["aegiElectricChargingPointStatus"]
rp["status"] = {"value": "available"}
rp["energyRateUpdate"][0]["energyPrice"][0]["value"] = 0.42

queues = {"111": [static], "222": [snap, delta]}
calls = []

def handler(req: httpx.Request):
    sub = req.url.params["subscriptionID"]
    assert req.headers.get("accept-encoding") == "gzip"
    calls.append((sub, req.headers.get("if-none-match"), req.headers.get("if-modified-since")))
    q = queues[sub]
    etag = req.headers.get("if-none-match")
    i = 0 if etag is None else int(etag.strip('"').split("-")[1]) + 1
    if i >= len(q):
        return httpx.Response(304)
    return httpx.Response(200, content=gzip.compress(json.dumps(q[i]).encode()), headers={"ETag": f'"{sub}-{i}"'})

orig = httpx.Client
httpx.Client = lambda **kw: orig(transport=httpx.MockTransport(handler), **{k: v for k, v in kw.items() if k != "verify"})

with tempfile.TemporaryDirectory() as td:
    src = datex2.MobilithekSource("mobilithek", [{"name": "muster", "static": 111, "dynamic": 222}], state_dir=td)
    for run in (1, 2):
        col = Collector("mobilithek"); calls.clear()
        src.run(col)
        ev = next(e for evs in col.evses.values() for e in evs if e["evse_id"] == "DE*ABC*EXXXXXXXX12345")
        t = col.tariffs[ev["connectors"][0]["tariff_keys"][0]]
        print(f"Lauf {run}: Abrufe={len(calls)} Status={ev['status']} Preis={t['energy_per_kwh']}")
        assert ev["status"] == "AVAILABLE" and t["energy_per_kwh"] == 0.42
    assert calls[0][1] == '"111-0"', calls  # zweiter Lauf setzt am gespeicherten ETag an
print("ok")

# Ein Angebot mit Fehler (z.B. Abo noch nicht freigegeben) darf die anderen nicht stoppen
def handler403(req):
    if req.url.params["subscriptionID"] == "333":
        return httpx.Response(403, text="forbidden")
    return handler(req)
httpx.Client = lambda **kw: orig(transport=httpx.MockTransport(handler403), **{k: v for k, v in kw.items() if k != "verify"})
with tempfile.TemporaryDirectory() as td:
    src = datex2.MobilithekSource("mobilithek", [{"name": "kaputt", "static": 333}, {"name": "muster", "static": 111, "dynamic": 222}], state_dir=td)
    col = Collector("mobilithek"); src.run(col)
    assert col.n_stations > 0, "gutes Angebot fehlt"
    print("Fehler-Isolation ok:", col.n_stations, "Stationen trotz kaputtem Angebot")
