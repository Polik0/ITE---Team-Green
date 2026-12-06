import network
import time
import json
import random
import ntptime
import mip
from machine import Pin, I2C, WDT
import dht
import onewire
import ds18x20

# --- KONFIGURACE SÍTĚ A TÝMU ---
WIFI_SSID = "WIFI_SSID"
WIFI_PASS = "WIFI_PASSWORD"
TEAM_NAME = "green"

# --- KONFIGURACE MQTT BROKERU ---
BROKER_IP = "147.228.124.47"
BROKER_PORT = 1883
BROKER_USER = "MQTT_USER"
BROKER_PASS = "MQTT_PASSWORD"
TOPIC = f"ite26/{TEAM_NAME}".encode("utf-8")

PUBLISH_INTERVAL = 60  # Perioda odesílání v sekundách
NTP_SERVERS = ["ntp.zcu.cz", "147.228.52.10", "147.228.57.10", "pool.ntp.org"]

# --- NASTAVENÍ PINŮ SENZORŮ ---
PIN_AM2302 = 4      # GP4
PIN_DS18B20 = 5     # GP5
PIN_I2C_SDA = 0     # GP0
PIN_I2C_SCL = 1     # GP1
BH1750_ADDR = 0x23

# Inicializace sběrnic a senzorů
am2302 = dht.DHT22(Pin(PIN_AM2302))
ds18b20 = ds18x20.DS18X20(onewire.OneWire(Pin(PIN_DS18B20)))
i2c = I2C(0, sda=Pin(PIN_I2C_SDA), scl=Pin(PIN_I2C_SCL), freq=100000)


def connect_wifi():
    """Připojí zařízení k Wi-Fi a čeká na získání IP adresy."""
    wlan = network.WLAN(network.STA_IF)
    wlan.active(True)
    if not wlan.isconnected():
        print(f"Připojuji se k Wi-Fi '{WIFI_SSID}'...")
        if WIFI_PASS:
            wlan.connect(WIFI_SSID, WIFI_PASS)
        else:
            wlan.connect(WIFI_SSID)
        timeout = 20
        while not wlan.isconnected() and timeout > 0:
            time.sleep(1)
            timeout -= 1
    if wlan.isconnected():
        print("Wi-Fi připojeno, IP:", wlan.ifconfig()[0])
        return True
    print("Chyba: Nepodařilo se připojit k Wi-Fi. Stav:", wlan.status())
    return False


def ensure_mqtt_library():
    """Zkontroluje dostupnost umqtt.simple a případně ji doinstaluje."""
    try:
        from umqtt.simple import MQTTClient
        return MQTTClient
    except ImportError:
        print("Knihovna umqtt.simple nenalezena, instaluji přes mip...")
        mip.install("umqtt.simple")
        from umqtt.simple import MQTTClient
        return MQTTClient

     
def sync_time():
    """Zkusí synchronizovat RTC hodiny s dostupným NTP serverem."""
    for host in NTP_SERVERS:
        try:
            ntptime.host = host
            ntptime.settime()
            print(f"Čas úspěšně synchronizován přes NTP ({host}).")
            return True
        except Exception as e:
            print(f"NTP server {host} nedostupný ({e})")
    return False


def get_utc_timestamp():
    """Vrátí aktuální UTC čas ve formátu '%Y-%m-%dT%H:%M:%S.%f'."""
    t = time.gmtime()
    micros = time.ticks_us() % 1_000_000
    return "{:04d}-{:02d}-{:02d}T{:02d}:{:02d}:{:02d}.{:06d}".format(
        t[0], t[1], t[2], t[3], t[4], t[5], micros
    )


def close_mqtt_safely(client):
    """Natvrdo zavře TCP socket bez odesílání MQTT DISCONNECT."""
    if client is None:
        return
    try:
        if hasattr(client, "sock") and client.sock:
            client.sock.close()
    except Exception:
        pass


def read_sensors_payload():
    """Přečte reálná data ze senzorů a sestaví JSON zprávu dle specifikace."""
    temp_ds = None
    temp_am = None
    humidity = None
    illumination = None

    # 1. Čtení DS18B20
    try:
        roms = ds18b20.scan()
        if roms:
            ds18b20.convert_temp()
            time.sleep_ms(750)
            temp_ds = ds18b20.read_temp(roms[0])
    except Exception as e:
        print("DS18B20: Chyba čtení:", e)

    # 2. Čtení AM2302
    try:
        am2302.measure()
        temp_am = am2302.temperature()
        hum_val = am2302.humidity()
        if 0.0 <= hum_val <= 100.0:
            humidity = round(hum_val, 1)
    except Exception as e:
        print("AM2302: Chyba čtení:", e)

    # 3. Čtení BH1750
    try:
        if BH1750_ADDR in i2c.scan():
            i2c.writeto(BH1750_ADDR, b'\x10')
            time.sleep_ms(180)
            raw_data = i2c.readfrom(BH1750_ADDR, 2)
            lux = ((raw_data[0] << 8) | raw_data[1]) / 1.2
            illumination = int(round(lux))
    except Exception as e:
        print("BH1750: Chyba čtení:", e)

    final_temp = None
    if temp_ds is not None:
        final_temp = round(temp_ds, 2)
    elif temp_am is not None:
        final_temp = round(temp_am, 2)

    if final_temp is None:
        print("KRITICKÁ CHYBA: Žádný teplotní senzor nevrátil hodnotu.")
        return None

    data = {
        "team_name": TEAM_NAME,
        "timestamp": get_utc_timestamp(),
        "temperature": final_temp
    }
    if humidity is not None:
        data["humidity"] = humidity
    if illumination is not None:
        data["illumination"] = illumination

    return json.dumps(data)


def main():
    while not connect_wifi():
        time.sleep(5)

    MQTTClient = ensure_mqtt_library()
    sync_time()

    # Hardwarový watchdog (max 8388 ms na RP2350/Pico 2):
    # Pokud se síťový stack zasekne déle než 8 s, deska se sama čistě restartuje.
    wdt = WDT(timeout=8000)

    mqtt_client = None
    last_ntp_sync = time.ticks_ms()

    while True:
        loop_start = time.ticks_ms()
        wdt.feed()

        try:
            # 1. Kontrola Wi-Fi
            wlan = network.WLAN(network.STA_IF)
            if not wlan.isconnected():
                print("Výpadek Wi-Fi, zkouším obnovit...")
                close_mqtt_safely(mqtt_client)
                mqtt_client = None
                if not connect_wifi():
                    time.sleep(5)
                    continue
                sync_time()

            wdt.feed()

            # 2. Hodinová resynchronizace NTP
            if time.ticks_diff(time.ticks_ms(), last_ntp_sync) > 3_600_000:
                if sync_time():
                    last_ntp_sync = time.ticks_ms()

            # 3. Připojení k MQTT brokeru (nové CLIENT_ID + krátký socket_timeout)
            if mqtt_client is None:
                client_id = f"pico2w_{TEAM_NAME}_{random.randint(10000, 99999)}".encode("utf-8")
                mqtt_client = MQTTClient(
                    client_id=client_id,
                    server=BROKER_IP,
                    port=BROKER_PORT,
                    user=BROKER_USER,
                    password=BROKER_PASS,
                    keepalive=60,
                    socket_timeout=5
                )
                mqtt_client.connect()
                print(f"Připojeno k MQTT brokeru {BROKER_IP}:{BROKER_PORT} ({client_id.decode()})")

            wdt.feed()

            # 4. Čtení senzorů a publikování
            payload = read_sensors_payload()
            wdt.feed()

            if payload is not None:
                mqtt_client.publish(TOPIC, payload.encode("utf-8"))
                print(f"[{TOPIC.decode()}] Odesláno: {payload}")

            # 5. Čisté odpojení po odeslání (prevence polomrtvých TCP relací během 60s pauzy)
            close_mqtt_safely(mqtt_client)
            mqtt_client = None

        except Exception as e:
            print("Chyba během komunikace (MQTT/Síť):", e)
            close_mqtt_safely(mqtt_client)
            mqtt_client = None
            for _ in range(5):
                wdt.feed()
                time.sleep(1)
            continue

        while time.ticks_diff(time.ticks_ms(), loop_start) < (PUBLISH_INTERVAL * 1000):
            wdt.feed()
            time.sleep_ms(500)


if __name__ == "__main__":
    main()