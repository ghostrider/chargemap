"""Erzeugt synthetische OCPI-Dumps (NDW-Format) und einen DATEX-II-Feed für Tests."""
import gzip, json, random
from pathlib import Path
random.seed(7)
out = Path(__file__).parent / "fixtures"; out.mkdir(exist_ok=True)
tariffs, locs = [], []
for i in range(40):
    ac = i % 3 != 0
    els = [{"price_components": [{"type": "ENERGY", "price": round(random.uniform(0.28, 0.55) if ac else random.uniform(0.49, 0.79), 3), "vat": 21, "step_size": 1}]}]
    if i % 4 == 0: els[0]["price_components"].append({"type": "FLAT", "price": 0.35, "vat": 21, "step_size": 1})
    if i % 5 == 0: els[0]["price_components"].append({"type": "TIME", "price": 1.2, "vat": 21, "step_size": 60})
    if i % 6 == 0: els.append({"price_components": [{"type": "PARKING_TIME", "price": 6.0, "vat": 21, "step_size": 60}], "restrictions": {"min_duration": 14400}})
    if i % 7 == 0: els.insert(0, {"price_components": [{"type": "ENERGY", "price": 0.25, "vat": 21, "step_size": 1}], "restrictions": {"start_time": "22:00", "end_time": "06:00"}})
    tariffs.append({"country_code": "NL", "party_id": "ABC", "id": f"T{i}", "currency": "EUR", "type": "AD_HOC_PAYMENT" if i % 2 else None,
                    "elements": els, "tariff_alt_text": [{"language": "en", "text": f"Ad hoc tariff {i}"}], "last_updated": "2026-12-06T10:00:00Z"})
    lat, lon = 52.0907 + random.uniform(-0.06, 0.06), 5.1214 + random.uniform(-0.09, 0.09)
    conns = [{"id": "1", "standard": "IEC_62196_T2" if ac else "IEC_62196_T2_COMBO", "format": "SOCKET" if ac else "CABLE",
              "power_type": "AC_3_PHASE" if ac else "DC", "max_voltage": 230 if ac else 920, "max_amperage": 16 if ac else 200,
              **({} if ac else {"max_electric_power": 150000}), "tariff_ids": [f"T{i}", "PROFILE_X"] if i < 38 else []}]
    locs.append({"country_code": "NL", "party_id": "ABC", "id": f"L{i}", "publish": True, "name": f"Laadpunt {i}",
                 "address": f"Straat {i}", "city": "Utrecht", "postal_code": "3511", "country": "NLD",
                 "coordinates": {"latitude": f"{lat:.6f}", "longitude": f"{lon:.6f}"}, "operator": {"name": random.choice(["Vattenfall", "Shell Recharge", "Fastned", "Allego"])},
                 "evses": [{"uid": f"E{i}-{k}", "evse_id": f"NL*ABC*E{i}{k}", "status": random.choice(["AVAILABLE", "CHARGING", "OUTOFORDER"]), "connectors": conns} for k in range(2)],
                 "last_updated": "2026-12-06T10:00:00Z"})
tariffs.append({"country_code": "NL", "party_id": "ABC", "id": "PROFILE_X", "type": "PROFILE_CHEAP", "currency": "EUR", "elements": [{"price_components": [{"type": "ENERGY", "price": 0.10}]}]})
with gzip.open(out / "tariffs.json.gz", "wt") as f: json.dump(tariffs, f)
with gzip.open(out / "locations.json.gz", "wt") as f: json.dump({"data": locs}, f)  # Variante mit data-Wrapper

print("ok", len(locs), len(tariffs))
