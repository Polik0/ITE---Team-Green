"""
Databázová vrstva aplikace nad SQLite (sensor_data.db).
Zajišťuje ukládání měření, deduplikaci pomocí unikátního indexu,
výpočet 24hodinových statistik a perzistentní frontu pro neodeslané exporty.
"""
import sqlite3
import json

DB_FILE = "sensor_data.db"


def init_db():
    """
    Inicializuje databázové schéma při startu aplikace:
    - zapne WAL režim (souběžné čtení z webu i zápis z MQTT bez zamykání),
    - vytvoří tabulku 'measurements' a unikátní index (team_name, timestamp),
    - vytvoří frontu 'export_queue' pro opakované odeslání při výpadku Aimtec API.
    """
    with sqlite3.connect(DB_FILE) as conn:
        cursor = conn.cursor()
        # Nastavení WAL režimu pro bezpečné současné čtení a zápis
        cursor.execute("PRAGMA journal_mode=WAL;")

        # Hlavní tabulka pro naměřené hodnoty ze senzorů
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS measurements (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                team_name TEXT NOT NULL,
                timestamp TEXT NOT NULL,
                temperature REAL NOT NULL,
                humidity REAL,
                illumination INTEGER,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP
            )
        """)

        # Odstranění případných historických duplicit před vytvořením unikátního indexu
        cursor.execute("""
            DELETE FROM measurements
            WHERE id NOT IN (
                SELECT MIN(id)
                FROM measurements
                GROUP BY team_name, timestamp
            )
        """)

        # Unikátní index zabraňující uložení dvou zpráv se stejným týmem a časem
        cursor.execute("""
            CREATE UNIQUE INDEX IF NOT EXISTS idx_unique_measurement
            ON measurements(team_name, timestamp)
        """)

        # Fronta pro neodeslané REST API exporty (store-and-forward při výpadku sítě)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS export_queue (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                payload TEXT NOT NULL,
                retries INTEGER DEFAULT 0
            )
        """)
        conn.commit()


def save_measurement(msg: dict) -> bool:
    """
    Uloží validované měření do tabulky 'measurements'.
    Díky 'INSERT OR IGNORE' se duplicitní záznam tiše přeskočí.
    Vrací True pouze pokud byl vložen nový záznam (False = duplicita).
    """
    with sqlite3.connect(DB_FILE) as conn:
        cursor = conn.cursor()
        cursor.execute("""
            INSERT OR IGNORE INTO measurements (team_name, timestamp, temperature, humidity, illumination)
            VALUES (?, ?, ?, ?, ?)
        """, (msg["team_name"], msg["timestamp"], msg["temperature"], msg["humidity"], msg["illumination"]))
        conn.commit()
        return cursor.rowcount == 1


def get_latest_measurements() -> dict:
    """
    Vrátí nejnovější naměřený záznam pro každý ze 4 sledovaných týmů.
    Používá se v endpointu GET /api/status pro vykreslení karet na dashboardu.
    """
    teams = ["blue", "green", "red", "white"]
    results = {}
    with sqlite3.connect(DB_FILE) as conn:
        conn.row_factory = sqlite3.Row
        cursor = conn.cursor()
        for team in teams:
            cursor.execute("""
                SELECT team_name, timestamp, temperature, humidity, illumination, created_at
                FROM measurements
                WHERE team_name = ?
                ORDER BY id DESC LIMIT 1
            """, (team,))
            row = cursor.fetchone()
            results[team] = dict(row) if row else None
    return results


def get_24h_stats() -> dict:
    """
    Spočítá agregační statistiky (průměrnou teplotu a počet platných zpráv)
    za posledních 24 hodin pro každý tým.
    TIP PRO ÚPRAVU: Chcete-li přidat např. MIN/MAX teplotu nebo jiný časový interval
    (např. '-1 hours'), upravte SELECT a klauzuli WHERE níže.
    """
    results = {}
    with sqlite3.connect(DB_FILE) as conn:
        conn.row_factory = sqlite3.Row
        cursor = conn.cursor()
        cursor.execute("""
            SELECT
                team_name,
                AVG(temperature) as avg_temp,
                COUNT(id) as count
            FROM measurements
            WHERE created_at >= datetime('now', '-24 hours')
            GROUP BY team_name
        """)
        rows = cursor.fetchall()
        for row in rows:
            results[row["team_name"]] = {
                "avg_temperature": round(row["avg_temp"], 2) if row["avg_temp"] else 0,
                "count": row["count"]
            }
    return results


def enqueue_export(payload: dict):
    """Uloží neodeslaný záznam ve formátu JSON do fronty k pozdějšímu doposlání."""
    with sqlite3.connect(DB_FILE) as conn:
        cursor = conn.cursor()
        cursor.execute("INSERT INTO export_queue (payload) VALUES (?)", (json.dumps(payload),))
        conn.commit()


def get_pending_exports(limit: int = 50) -> list[dict]:
    """Načte nejstarší čekající položky z fronty exportů (FIFO podle id ASC)."""
    with sqlite3.connect(DB_FILE) as conn:
        conn.row_factory = sqlite3.Row
        cursor = conn.cursor()
        cursor.execute("SELECT id, payload FROM export_queue ORDER BY id ASC LIMIT ?", (limit,))
        return [dict(row) for row in cursor.fetchall()]


def remove_from_queue(queue_id: int):
    """Odstraní úspěšně odeslanou položku z fronty exportů."""
    with sqlite3.connect(DB_FILE) as conn:
        cursor = conn.cursor()
        cursor.execute("DELETE FROM export_queue WHERE id = ?", (queue_id,))
        conn.commit()
        
def get_team_history(team_name: str, limit: int = 30) -> list[dict]:
    """Vrátí posledních N měření pro konkrétní tým seřazených chronologicky (od nejstaršího)."""
    with sqlite3.connect(DB_FILE) as conn:
        conn.row_factory = sqlite3.Row
        cursor = conn.cursor()
        cursor.execute("""
            SELECT timestamp, temperature, humidity, illumination
            FROM (
                SELECT id, timestamp, temperature, humidity, illumination
                FROM measurements
                WHERE team_name = ?
                ORDER BY id DESC
                LIMIT ?
            )
            ORDER BY id ASC
        """, (team_name, limit))
        return [dict(row) for row in cursor.fetchall()]
