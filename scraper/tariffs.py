"""Normalisierung von OCPI-Tarifen (2.1.1 / 2.2.1 / 2.3.0) auf vergleichbare Kennzahlen.

Ein OCPI-Tarif besteht aus Elementen mit Preis-Komponenten (ENERGY, TIME, FLAT,
PARKING_TIME) und optionalen Einschränkungen (Uhrzeit, Dauer, kWh, ...).
Für die Übersicht reduzieren wir das auf:

    energy_per_kwh   Preis pro kWh
    time_per_min     Zeitpreis pro Minute während des Ladens
    flat_per_session Startgebühr pro Ladevorgang
    idle_per_min     Blockier-/Parkgebühr pro Minute
    idle_after_min   ...ab dieser Minute

Alle Preise inkl. MwSt. (OCPI: `price` ist exkl. MwSt., `vat` in Prozent;
fehlt `vat`, fällt laut Spezifikation keine MwSt. an).
"""
import json

# OCPI 2.2.1 TariffType – für Ad-hoc-Laden bevorzugt in dieser Reihenfolge
TYPE_PREFERENCE = {"AD_HOC_PAYMENT": 0, None: 1, "REGULAR": 2,
                   "PROFILE_CHEAP": 3, "PROFILE_FAST": 3, "PROFILE_GREEN": 3}

TIME_RESTRICTIONS = ("start_time", "end_time", "start_date", "end_date", "day_of_week")


def _incl_vat(pc: dict, tax_included: bool = False) -> float | None:
    price = pc.get("price")
    if price is None:
        return None
    # OCPI 2.3: optional price_incl_vat / Objekt {excl_vat, incl_vat}
    if isinstance(price, dict):
        if price.get("incl_vat") is not None:
            return float(price["incl_vat"])
        price = price.get("excl_vat")
        if price is None:
            return None
    try:
        if tax_included:  # OCPI 2.3 tax_included=YES: Preis enthält die MwSt. schon
            return round(float(price), 5)
        vat = float(pc.get("vat") or 0)
        return round(float(price) * (1 + vat / 100.0), 5)
    except (TypeError, ValueError):
        return None


def pick_text(texts, prefer=("de", "en")) -> str | None:
    if not texts:
        return None
    if isinstance(texts, str):
        return texts
    by_lang = {(t.get("language") or "").lower(): t.get("text") for t in texts if isinstance(t, dict)}
    for lang in prefer:
        if by_lang.get(lang):
            return by_lang[lang]
    return next((v for v in by_lang.values() if v), None)


def normalize_ocpi_tariff(t: dict) -> dict:
    out = {
        "tariff_type": t.get("type"),
        "currency": t.get("currency"),
        "energy_per_kwh": None,
        "time_per_min": None,
        "flat_per_session": None,
        "idle_per_min": None,
        "idle_after_min": None,
        "time_dependent": False,
        "description": pick_text(t.get("tariff_alt_text")),
    }
    elements = t.get("elements") or []
    ti = t.get("tax_included")
    tax_inc = ti is True or (isinstance(ti, str) and ti.upper() in ("YES", "TRUE"))

    def is_base(el):
        r = el.get("restrictions") or {}
        return not r

    base = [el for el in elements if is_base(el)]
    if not base and elements:
        # Kein uneingeschränktes Element: das erste nehmen und als zeitabhängig markieren
        base = [elements[0]]
    for el in elements:
        r = el.get("restrictions") or {}
        if any(k in r for k in TIME_RESTRICTIONS):
            out["time_dependent"] = True

    for el in base:
        for pc in el.get("price_components") or []:
            p = _incl_vat(pc, tax_inc)
            if p is None:
                continue
            typ = pc.get("type")
            if typ == "ENERGY" and out["energy_per_kwh"] is None:
                out["energy_per_kwh"] = p
            elif typ == "TIME" and out["time_per_min"] is None:
                out["time_per_min"] = round(p / 60.0, 5)  # OCPI: pro Stunde
            elif typ == "FLAT" and out["flat_per_session"] is None:
                out["flat_per_session"] = p
            elif typ == "PARKING_TIME" and out["idle_per_min"] is None:
                out["idle_per_min"] = round(p / 60.0, 5)

    # Blockiergebühr: TIME/PARKING_TIME mit min_duration-Einschränkung
    if out["idle_per_min"] is None:
        for el in elements:
            r = el.get("restrictions") or {}
            if not r.get("min_duration"):
                continue
            for pc in el.get("price_components") or []:
                if pc.get("type") in ("TIME", "PARKING_TIME"):
                    p = _incl_vat(pc, tax_inc)
                    if p:
                        out["idle_per_min"] = round(p / 60.0, 5)
                        try:
                            out["idle_after_min"] = round(float(r["min_duration"]) / 60.0, 1)
                        except (TypeError, ValueError):
                            pass
                        break
            if out["idle_per_min"] is not None:
                break

    out["raw"] = json.dumps(t, ensure_ascii=False)[:20000]
    return out

