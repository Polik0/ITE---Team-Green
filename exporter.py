"""
Integrace se zákaznickým REST API (Aimtec Enviserver).
Zajišťuje:
1. Přihlášení (/api/auth/login) a cachování Bearer tokenu.
2. Načtení senzorů a jejich mezí minValue/maxValue (/api/sensors).
3. Odesílání všech platných měření na POST /api/measurements (status: OK).
4. Odesílání alertů na POST /api/alerts při překročení minValue/maxValue.
"""
import asyncio
from datetime import datetime, timezone
import json
import logging
import os
import re
import time
import httpx
import database

# Konfigurace cílového API načítaná z proměnných prostředí (.env)
URI_BASE = os.getenv("AIMTEC_API_URL", "https://hvow92zgo5.execute-api.eu-central-1.amazonaws.com/enviserver").rstrip("/")
EP_LOGIN = f"{URI_BASE}/api/auth/login"
EP_SENSORS = f"{URI_BASE}/api/sensors"
EP_MEASUREMENTS = f"{URI_BASE}/api/measurements"
EP_ALERTS = f"{URI_BASE}/api/alerts"

PRIMARY_USER = "green"
TEAM_PASSWORDS = {
    "green": os.getenv("AIMTEC_PASS", ""),
}
ALL_TEAMS = ("blue", "green", "red", "white")

# Paměťová cache pro Bearer tokeny a metadata senzorů (UUID, minValue, maxValue)
_team_auth: dict[str, dict] = {}
_failed_until: dict[str, float] = {}
_lock = asyncio.Lock()


def _fmt_ts(ts_str: str) -> str:
    """Převede interní časové razítko na formát ISO-8601 s milisekundami a zónou +00:00."""
    try:
        dt = datetime.fromisoformat(ts_str.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}+00:00"
    except Exception:
        return ts_str


def _detect_metric(s: dict) -> str:
    """Podle názvu/popisu senzoru z API určí, o jakou veličinu jde (temperature/humidity/illumination)."""
    desc = json.dumps({k: v for k, v in s.items() if k != "sensorUUID"}, ensure_ascii=False).lower()
    if any(k in desc for k in ("hum", "vlhk")):
        return "humidity"
    if any(k in desc for k in ("illum", "osvet", "osvět", "light", "lux")):
        return "illumination"
    return "temperature"


def _detect_team(s: dict, fallback: str) -> str:
    """Z metadat senzoru rozpozná vlastnící tým (blue/green/red/white)."""
    desc = json.dumps({k: v for k, v in s.items() if k != "sensorUUID"}, ensure_ascii=False).lower()
    m = re.search(r"\b(blue|green|red|white)\b", desc)
    return m.group(1) if m else fallback


def _sensor_meta(s: dict) -> dict:
    """Extrahuje UUID senzoru a jeho povolené meze (minValue, maxValue) z odpovědi /api/sensors."""
    return {
        "uuid": s["sensorUUID"],
        "min": s.get("minValue"),
        "max": s.get("maxValue"),
    }


def _is_out_of_bounds(val: float | int, meta: dict) -> bool:
    """
    Zkontroluje, zda naměřená hodnota překročila limity definované v Aimtec API.
    Vrací True, pokud je hodnota pod minValue nebo nad maxValue (spouští POST /api/alerts).
    """
    min_v = meta.get("min")
    max_v = meta.get("max")
    if min_v is not None and val < min_v:
        return True
    if max_v is not None and val > max_v:
        return True
    return False


async def _fetch_sensors(client: httpx.AsyncClient, user: str, password: str) -> list[dict] | None:
    """Přihlásí se k API, získá JWT token a stáhne seznam senzorů týmu."""
    r = await client.post(EP_LOGIN, json={"username": user, "password": password})
    if r.status_code != 200 or not r.json().get("token"):
        logging.warning(f"Aimtec login '{user}' selhal ({r.status_code}): {r.text}")
        return None
    token = r.json()["token"]
    sr = await client.get(EP_SENSORS, headers={"Authorization": f"Bearer {token}"})
    if sr.status_code != 200 or not isinstance(sr.json(), list):
        logging.warning(f"Aimtec /api/sensors '{user}' selhal ({sr.status_code})")
        return None
    logging.info(f"Aimtec senzory ({user}): {sr.json()}")
    return [{"token": token, "sensor": s} for s in sr.json() if isinstance(s, dict) and s.get("sensorUUID")]


async def _get_auth(client: httpx.AsyncClient, team: str, refresh: bool = False) -> dict | str | None:
    """
    Vrátí platný token a mapu senzorů pro daný tým z cache, nebo provede nové přihlášení.
    Vrací 'SKIP' pro týmy, ke kterým nemáme přihlašovací údaje.
    """
    async with _lock:
        if not refresh and _team_auth.get(team, {}).get("sensors"):
            return _team_auth[team]
        if not refresh and _failed_until.get(team, 0) > time.monotonic():
            return None
        try:
            if refresh or PRIMARY_USER not in _team_auth:
                items = await _fetch_sensors(client, PRIMARY_USER, TEAM_PASSWORDS[PRIMARY_USER])
                if items:
                    for it in items:
                        owner = _detect_team(it["sensor"], PRIMARY_USER)
                        entry = _team_auth.setdefault(owner, {"token": it["token"], "sensors": {}})
                        entry["token"] = it["token"]
                        entry["sensors"][_detect_metric(it["sensor"])] = _sensor_meta(it["sensor"])
            if _team_auth.get(team, {}).get("sensors"):
                _failed_until.pop(team, None)
                return _team_auth[team]
            if team != PRIMARY_USER and team in TEAM_PASSWORDS:
                items = await _fetch_sensors(client, team, TEAM_PASSWORDS[team])
                if items:
                    entry = {
                        "token": items[0]["token"],
                        "sensors": {_detect_metric(i["sensor"]): _sensor_meta(i["sensor"]) for i in items},
                    }
                    _team_auth[team] = entry
                    _failed_until.pop(team, None)
                    return entry
            if team not in TEAM_PASSWORDS:
                return "SKIP"
            _failed_until[team] = time.monotonic() + 60
        except Exception as e:
            logging.error(f"Aimtec auth chyba ({team}): {e}")
            _failed_until[team] = time.monotonic() + 30
        return None


async def _post_with_retry(client: httpx.AsyncClient, url: str, body: dict, auth: dict, team: str) -> tuple[bool, dict | None]:
    """Odešle HTTP POST požadavek s Bearer tokenem; při expiraci tokenu (401/403) ho obnoví a zkusí znovu."""
    headers = {"Content-Type": "application/json", "Authorization": f"Bearer {auth['token']}"}
    resp = await client.post(url, json=body, headers=headers)
    if resp.status_code in (401, 403):
        new_auth = await _get_auth(client, team, refresh=True)
        if not new_auth or new_auth == "SKIP":
            return False, None
        auth = new_auth
        headers["Authorization"] = f"Bearer {auth['token']}"
        resp = await client.post(url, json=body, headers=headers)
    if resp.status_code in (200, 201):
        return True, auth
    logging.warning(f"Aimtec POST {url} selhal ({resp.status_code}) [{team}]: {resp.text}")
    return False, auth


async def send_to_customer_api(payload: dict) -> bool:
    """
    Hlavní exportní funkce pro jedno měření:
    - Každou dostupnou veličinu odešle na POST /api/measurements se 'status': 'OK'.
    - Pokud hodnota překročí minValue/maxValue senzoru, odešle i alert na POST /api/alerts.
    """
    team = payload.get("team_name")
    if team not in ALL_TEAMS:
        return True
    async with httpx.AsyncClient(timeout=10.0) as client:
        auth = await _get_auth(client, team)
        if auth == "SKIP":
            return True
        if not auth:
            return False
        ts = _fmt_ts(payload["timestamp"])
        items = []
        for m in ("temperature", "humidity", "illumination"):
            val = payload.get(m)
            meta = auth["sensors"].get(m)
            if val is not None and meta:
                items.append({
                    "body": {
                        "sensorUUID": meta["uuid"],
                        "timestamp": ts,
                        "value": val,
                        "status": "OK",
                    },
                    "alert": _is_out_of_bounds(val, meta),
                })
        if not items:
            return False
        for item in items:
            body = item["body"]
            try:
                ok, auth = await _post_with_retry(client, EP_MEASUREMENTS, body, auth, team)
                if not ok or not auth:
                    return False
                logging.info(f"Aimtec measurement OK [{team}] ({body['sensorUUID']}): {body['value']} [OK]")

                # Při překročení minValue/maxValue odeslat upozornění přes /api/alerts
                if item["alert"]:
                    alert_body = {
                        "sensorUUID": body["sensorUUID"],
                        "value": body["value"],
                        "timestamp": body["timestamp"],
                    }
                    alert_ok, auth = await _post_with_retry(client, EP_ALERTS, alert_body, auth, team)
                    if not alert_ok:
                        return False
                    logging.info(f"Aimtec ALERT OK [{team}] ({body['sensorUUID']}): {body['value']}")
            except Exception as e:
                logging.error(f"Aimtec odeslání chyba [{team}]: {e}")
                return False
    return True


async def process_export(payload: dict):
    """Pokusí se odeslat měření do Aimtec API; při neúspěchu jej uloží do lokální SQLite fronty."""
    if not await send_to_customer_api(payload):
        database.enqueue_export(payload)


async def retry_pending_exports():
    """Periodicky prochází čekající položky v SQLite frontě a zkouší je znovu odeslat."""
    for item in database.get_pending_exports():
        if await send_to_customer_api(json.loads(item["payload"])):
            database.remove_from_queue(item["id"])
