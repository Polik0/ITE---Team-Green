"""
Vstupní validační vrstva pro zprávy z MQTT brokeru.
Chrání databázi i navazující API před poškozeným JSONem, neplatnými datovými typy
a hodnotami mimo fyzikální rozsahy senzorů.
"""
from datetime import datetime
import json
import logging

# Povolené názvy týmů
VALID_TEAMS = {"blue", "green", "red", "white"}


def validate_message(raw_payload: str) -> dict | None:
    """
    Zvaliduje surový textový payload z MQTT.
    Vrací čistý slovník s normalizovanými hodnotami, nebo None pokud zpráva nesplňuje specifikaci.
    TIP PRO ÚPRAVU: Chcete-li přidat novou měřenou veličinu (např. 'pressure'), přidejte ji
    do slovníku 'result' a doplňte typovou/rozsahovou kontrolu podle vzoru 'humidity'.
    """
    try:
        data = json.loads(raw_payload)
    except (json.JSONDecodeError, TypeError):
        logging.warning("Odmítnuta zpráva: Neplatný JSON formát")
        return None

    if not isinstance(data, dict):
        return None

    # 1. Kontrola názvu týmu
    team = data.get("team_name")
    if team not in VALID_TEAMS:
        logging.warning(f"Odmítnuta zpráva: Neplatný tým '{team}'")
        return None

    # 2. Kontrola časové známky (vyžadován přesný ISO UTC formát s mikrosekundami)
    ts_str = data.get("timestamp")
    if not isinstance(ts_str, str):
        return None
    try:
        datetime.strptime(ts_str, "%Y-%m-%dT%H:%M:%S.%f")
    except ValueError:
        logging.warning(f"Odmítnuta zpráva: Neplatný formát timestampu '{ts_str}'")
        return None

    # 3. Kontrola teploty (povinná veličina, max 2 desetinná místa, rozsah -50 až 100 °C)
    # Pozn.: isinstance(x, bool) se kontroluje explicitně, protože v Pythonu je bool podtřídou int!
    temp = data.get("temperature")
    if not isinstance(temp, (int, float)) or isinstance(temp, bool):
        return None
    temp_val = float(temp)
    if abs(temp_val - round(temp_val, 2)) > 1e-4:
        logging.warning(f"Odmítnuta zpráva: Teplota má více než 2 desetinná místa ({temp_val})")
        return None
    if not (-50.0 <= temp_val <= 100.0):
        logging.warning(f"Odmítnuta zpráva: Teplota mimo fyzikální rozsah ({temp_val})")
        return None

    result = {
        "team_name": team,
        "timestamp": ts_str,
        "temperature": round(temp_val, 2),
        "humidity": None,
        "illumination": None
    }

    # 4. Volitelná vlhkost (0 až 100 %, max 1 desetinné místo)
    if "humidity" in data:
        hum = data["humidity"]
        if not isinstance(hum, (int, float)) or isinstance(hum, bool):
            return None
        hum_val = float(hum)
        if not (0.0 <= hum_val <= 100.0):
            logging.warning(f"Odmítnuta zpráva: Vlhkost mimo rozsah 0-100% ({hum_val})")
            return None
        if abs(hum_val - round(hum_val, 1)) > 1e-4:
            logging.warning(f"Odmítnuta zpráva: Vlhkost má více než 1 desetinné místo ({hum_val})")
            return None
        result["humidity"] = round(hum_val, 1)

    # 5. Volitelná intenzita osvětlení (nezáporné celé číslo >= 0)
    if "illumination" in data:
        ill = data["illumination"]
        if not isinstance(ill, int) or isinstance(ill, bool) or ill < 0:
            logging.warning(f"Odmítnuta zpráva: Neplatná hodnota osvětlení ({ill})")
            return None
        result["illumination"] = ill

    return result
