"""
Hlavní vstupní bod aplikace (Tornado HTTPS a WebSocket server).
Spouští webové rozhraní, REST API endpointy (/api/status, /health), WebSocket (/ws)
a úlohy na pozadí (MQTT odběr a opakovaný export z fronty).
"""
import os
import json
import logging
import asyncio
import tornado.web
import tornado.websocket
import tornado.httpserver
import tornado.ioloop

import database
import exporter
import mqtt_worker

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")

# Množina všech aktuálně připojených prohlížečů přes WebSocket
ws_clients = set()



def broadcast_to_websockets(data: dict):
    """Rozešle nově přijaté měření ve formátu JSON všem připojeným WebSocket klientům."""
    message = json.dumps({"type": "measurement", "data": data})
    for client in list(ws_clients):
        try:
            client.write_message(message)
        except Exception as e:
            logging.error(f"Chyba při odesílání na WebSocket: {e}")


class MainHandler(tornado.web.RequestHandler):
    """Obsluhuje hlavní stránku GET / a vrací HTML šablonu dashboardu."""
    def get(self):
        self.render("index.html")


class WebSocketHandler(tornado.websocket.WebSocketHandler):
    """Spravuje životní cyklus WebSocket spojení (/ws) pro živou aktualizaci karet."""
    def open(self):
        ws_clients.add(self)
        logging.info(f"WebSocket klient připojen. Celkem: {len(ws_clients)}")

    def on_close(self):
        ws_clients.discard(self)
        logging.info(f"WebSocket klient odpojen. Celkem: {len(ws_clients)}")

    def check_origin(self, origin):
        return True


class HealthHandler(tornado.web.RequestHandler):
    """Healthcheck endpoint GET /health pro dohledový systém ITE Monitor."""
    def get(self):
        self.write({"status": "ok"})


class ApiStatusHandler(tornado.web.RequestHandler):
    """
    REST API endpoint GET /api/status.
    Vrací poslední hodnoty všech týmů, 24h statistiky a prahové limity pro frontend.
    TIP PRO ÚPRAVU: Zde se mění limit pro OFFLINE stav (125 s) nebo teplotní alarm (25.5 °C).
    """
    def get(self):
        latest = database.get_latest_measurements()
        stats = database.get_24h_stats()
        self.write({
            "latest": latest,
            "stats_24h": stats,
            "offline_threshold_seconds": 125,
            "temp_alarm_limit": 25.5
        })

class ApiHistoryHandler(tornado.web.RequestHandler):
    """REST API endpoint GET /api/history/<team_name> pro vykreslení grafu."""
    def get(self, team_name: str):
        if team_name not in ("blue", "green", "red", "white"):
            self.set_status(400)
            self.write({"error": "Neznámý tým"})
            return
        limit = int(self.get_argument("limit", "30"))
        history = database.get_team_history(team_name, limit)
        self.write(json.dumps(history))
        self.set_header("Content-Type", "application/json")

def make_app():
    """Registruje všechny URL routy a adresář se statickými soubory (/static/)."""
    static_path = os.path.join(os.path.dirname(__file__), "static")
    return tornado.web.Application([
        (r"/", MainHandler),
        (r"/health", HealthHandler),
        (r"/ws", WebSocketHandler),
        (r"/api/status", ApiStatusHandler),
        (r"/api/history/([a-z]+)", ApiHistoryHandler),  
        (r"/static/(.*)", tornado.web.StaticFileHandler, {"path": static_path}),
    ], template_path=static_path)


async def main():
    """Inicializuje databázi, spustí HTTPS server na portu 443 a asynchronní úlohy na pozadí."""
    database.init_db()
    app = make_app()

    # Nastavení TLS certifikátů pro HTTPS
    ssl_ctx = {
        "certfile": "/home/debian/iot_project/cert.pem",
        "keyfile": "/home/debian/iot_project/key.pem",
        "ca_certs": "/home/debian/iot_project/fullchain.pem"
    }

    # Spuštění HTTPS serveru na portu 443
    server = tornado.httpserver.HTTPServer(app, ssl_options=ssl_ctx)
    server.listen(443)
    logging.info("Tornado HTTPS a WebSocket server běží na HTTPS portu 443")

    # Spuštění MQTT klienta a periodické kontroly fronty neodeslaných exportů (každých 30 s)
    asyncio.create_task(mqtt_worker.start_mqtt_listener(broadcast_to_websockets))
    tornado.ioloop.PeriodicCallback(exporter.retry_pending_exports, 30000).start()

    await asyncio.Event().wait()


if __name__ == "__main__":
    asyncio.run(main())
