"""
Asynchronní MQTT klient (aiomqtt).
Odebírá zprávy ze všech senzorových stanic na topicu 'ite26/#',
spouští jejich validaci, uložení do databáze, export do Aimtec API a živý přenos na web.
"""
import os
import asyncio
import logging
import aiomqtt
import validator
import database
import exporter

# Konfigurace připojení k MQTT brokeru (heslo se čte z .env)
MQTT_BROKER = os.getenv("MQTT_HOST", "147.228.124.47")
MQTT_PORT = int(os.getenv("MQTT_PORT", "1883"))
MQTT_USER = os.getenv("MQTT_USER", "student")
MQTT_PASS = os.getenv("MQTT_PASS", "")
MQTT_TOPIC = "ite26/#"


async def start_mqtt_listener(websocket_broadcast_callback):
    """
    Nekonečná asynchronní smyčka pro příjem MQTT zpráv s automatickým obnovením spojení.
    Parametr websocket_broadcast_callback je funkce ze server.py, která rozešle nová data do prohlížečů.
    """
    while True:
        try:
            logging.info(f"Připojování k MQTT Brokeru {MQTT_BROKER}...")
            async with aiomqtt.Client(
                hostname=MQTT_BROKER,
                port=MQTT_PORT,
                username=MQTT_USER,
                password=MQTT_PASS
            ) as client:
                await client.subscribe(MQTT_TOPIC)
                logging.info(f"Přihlášeno k odběru: {MQTT_TOPIC}")

                async for message in client.messages:
                    raw_payload = message.payload.decode("utf-8", errors="ignore")

                    # Krok 1: Validace formátu, typů a fyzikálních rozsahů
                    validated_data = validator.validate_message(raw_payload)

                    if validated_data:
                        # Krok 2: Uložení do SQLite (vrací False pro opakovanou identickou zprávu)
                        is_new = database.save_measurement(validated_data)
                        if not is_new:
                            logging.info(f"Ignorována duplicitní zpráva [{validated_data['team_name']}]: {validated_data['timestamp']}")
                            continue

                        # Krok 3: Asynchronní odeslání do zákaznického API (Aimtec)
                        asyncio.create_task(exporter.process_export(validated_data))

                        # Krok 4: Okamžitá aktualizace webového dashboardu přes WebSocket
                        websocket_broadcast_callback(validated_data)

        except aiomqtt.MqttError as e:
            logging.error(f"MQTT Chyba spojení: {e}. Opakovaný pokus za 5 sekund...")
            await asyncio.sleep(5)
        except Exception as e:
            logging.error(f"Neočekávaná chyba v MQTT workeru: {e}")
            await asyncio.sleep(5)
