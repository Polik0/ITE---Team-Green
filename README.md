# IoT Platforma pro monitoring a alertování senzorových dat (KKY/ITE)

Webová a backendová aplikace v jazyce Python pro sběr, validaci, deduplikaci, ukládání a živou vizualizaci telemetrických dat ze senzorových stanic prostřednictvím protokolu MQTT, včetně automatizovaného exportu a hlášení mimořádných stavů (alertů) do zákaznického REST API (Aimtec Enviserver).

* **Adresa běžícího webového rozhraní:** https://aether233.zcu.cz/
* **Git repozitář:** https://github.com/Polik0/ITE---Team-Green
* **Sledovaný tým:** green (dashboard v reálném čase monitoruje všechny čtyři týmy: blue, green, red, white)


## 1. ARCHITEKTURA SYSTÉMU A DATOVÝ TOK


Aplikace je navržena jako událostmi řízený asynchronní monolit postavený nad jedním event-loopem frameworku Tornado. V jediném systémovém procesu tak běží HTTPS webový server, WebSocket komunikace s prohlížeči, perzistentní MQTT klient i asynchronní fronta pro spolehlivé doručování dat do externího REST API.

Schéma zpracování dat:



```mermaid
flowchart TD
    MQTT(["MQTT Broker<br/>(147.228.124.47:1883 | ite26/#)"])
    WORKER["mqtt_worker.py<br/>(asynchronní příjem zpráv)"]
    VALID{"validator.py<br/>(kontrola JSON, typů a mezí)"}
    DROP["Odmítnutí a logování<br/>(neplatná zpráva)"]
    DB[("database.py<br/>SQLite + UNIQUE INDEX<br/>(team_name, timestamp)")]
    DUP["Ignorování duplicity<br/>(INSERT OR IGNORE)"]
    WS["server.py<br/>(WebSocket /ws broadcast)"]
    UI(["Webový dashboard<br/>(static/index.html + app.js)"])
    EXP["exporter.py<br/>(httpx.AsyncClient)"]
    QUEUE[("SQLite export_queue<br/>(opakované odeslání při výpadku)")]
    MEAS["POST /api/measurements<br/>(status: OK)"]
    LIMIT{"Překročení<br/>minValue / maxValue?"}
    ALERT["POST /api/alerts<br/>(odeslání upozornění)"]

    MQTT --> WORKER
    WORKER --> VALID
    VALID -- "Neplatná data" --> DROP
    VALID -- "Platná data" --> DB
    DB -- "Duplicitní záznam" --> DUP
    DB -- "Nový záznam" --> WS
    DB -- "Nový záznam" --> EXP
    WS --> UI
    EXP -- "Chyba / výpadek API" --> QUEUE
    QUEUE -. "PeriodicCallback (30 s)" .-> EXP
    EXP -- "Úspěšný přenos" --> MEAS
    MEAS --> LIMIT
    LIMIT -- "Ano" --> ALERT
```


Životní cyklus jedné zprávy:
1. Příjem: Klient v mqtt_worker.py přijme zprávu z topicu ite26/<tým>.
2. Validace: Zpráva projde funkcí validate_message() v validator.py. Poškozený JSON, chybějící pole, neplatné datové typy (včetně bool) nebo fyzikálně nesmyslné hodnoty jsou odmítnuty.
3. Uložení: database.py uloží záznam pomocí INSERT OR IGNORE nad unikátním indexem (team_name, timestamp). 
4. Živá aktualizace UI: Nový záznam je okamžitě rozeslán všem připojeným prohlížečům přes WebSocket (/ws).
5. Export a alertování: Souběžně exporter.py odešle platná měření na POST /api/measurements se "status": "OK". Pokud hodnota překročí limity senzoru (minValue/maxValue načtené z /api/sensors), odešle se okamžitě alert na POST /api/alerts. Při výpadku cílového API se zpráva uloží do fronty export_queue v SQLite a periodicky se opakovaně odesílá.


## 2. POPIS SOUBORŮ A KLÍČOVÝCH FUNKCÍ


Backend (Python):

* server.py - Hlavní vstupní bod aplikace, HTTPS a WebSocket server (Tornado na portu 443).
  - MainHandler (GET /): Servíruje hlavní HTML stránku dashboardu (static/index.html).
  - ApiStatusHandler (GET /api/status): Vrací poslední naměřené hodnoty všech týmů, 24hodinové statistiky a prahové hodnoty (offline_threshold_seconds: 125, temp_alarm_limit: 25.5).
  - HealthHandler (GET /health): Healthcheck endpoint pro monitoring dostupnosti služby.
  - WebSocketHandler (WS /ws) & broadcast_to_websockets(): Spravuje aktivní WebSocket klienty a okamžitě jim odesílá nová měření.
  - ApiHistoryHandler (GET /api/history/<tým>): Vrací posledních N historických měření zvoleného týmu z databáze ve formátu JSON pro vykreslení grafu.
  - main(): Inicializuje databázi, načte TLS certifikáty pro HTTPS, spustí MQTT klienta a periodický opakovaný export (PeriodicCallback každých 30 s).

* mqtt_worker.py - Asynchronní MQTT klient (aiomqtt) odebírající topic ite26/#.
  - start_mqtt_listener(): Udržuje trvalé spojení s MQTT brokerem (při výpadku se automaticky každých 5 s znovu připojuje), předává zprávy validátoru, ukládá je do SQLite a u nových záznamů spouští export i WebSocket aktualizaci.

* validator.py - Vstupní validační vrstva chránící databázi i navazující systémy před poškozenými daty.
  - validate_message(): Kontroluje validitu JSON formátu, povolený název týmu (blue, green, red, white), přesný ISO UTC formát časového razítka s mikrosekundami (%Y-%m-%dT%H:%M:%S.%f), datové typy (odmítá bool i nečíselné řetězce), počet desetinných míst a fyzikální meze (teplota -50..100 °C, vlhkost 0..100 %, osvětlení >= 0 lx).

* database.py - Databázová vrstva nad SQLite (sensor_data.db).
  - init_db(): Zapíná WAL režim, vytváří tabulky measurements a export_queue a unikátní index idx_unique_measurement nad (team_name, timestamp).
  - save_measurement(): Ukládá měření příkazem INSERT OR IGNORE (duplicity jsou ignorovány; vrací True pouze u nového záznamu).
  - get_latest_measurements() & get_24h_stats(): Vrací nejnovější hodnoty pro jednotlivé týmy a průměrnou teplotu i počet platných zpráv za posledních 24 hodin.
  - enqueue_export(), get_pending_exports(), remove_from_queue(): Spravuje perzistentní frontu pro doposlání dat při dočasném výpadku cílového API.
  - get_team_history(): Načítá posledních N záznamů (výchozí limit 30) pro konkrétní tým seřazených chronologicky pro zobrazení v grafu.

* exporter.py - Klient zákaznického REST API (Aimtec Enviserver) postavený na httpx.AsyncClient.
  - _fetch_sensors() & _get_auth(): Přihlašuje se na /api/auth/login, cachuje Bearer token (s automatickou obnovou při 401/403) a z /api/sensors dynamicky načítá sensorUUID i limity minValue a maxValue.
  - _is_out_of_bounds(): Porovnává naměřenou hodnotu s limity minValue a maxValue daného senzoru.
  - send_to_customer_api(): Odesílá všechna platná měření na POST /api/measurements se "status": "OK" a při překročení limitů senzoru okamžitě odesílá alert na POST /api/alerts.
  - process_export() & retry_pending_exports(): Při neúspěšném HTTP požadavku uloží záznam do SQLite fronty a periodicky ho zkouší odeslat znovu.

Frontend a konfigurace:
- static/index.html - Šablona webového dashboardu zobrazující stavové karty všech 4 týmů (BLUE, GREEN, RED, WHITE) a sekci s přepínáním a vykreslením historického grafu (Chart.js).
- static/style.css - Oddělené kaskádové styly pro responzivní mřížku karet, barevné rozlišení týmů, animaci teplotního alarmu i sekci grafu.
- static/app.js - Klientská logika dashboardu v čistém JavaScriptu:
  - parseUtcTimestamp(): Parsuje UTC časová razítka ze serveru (doplňuje Z) a převádí je do lokálního času prohlížeče.
  - renderCards(): Vykresluje karty týmů, vyhodnocuje stav ONLINE / OFFLINE (limit 125 s od posledního měření) a zvýrazňuje překročení teplotního limitu (25.5 °C).
  - renderChart() & initTeamSelector(): Vykresluje statický čárový graf (teplota, vlhkost, osvětlení) pomocí Chart.js a umožňuje přepínání mezi jednotlivými týmy.
  - fetchInitialStatus() & initWebSocket(): Načítá výchozí stav z /api/status a historii z /api/history/<tým>, následně aktualizuje karty i aktivní graf v reálném čase přes WS /ws (s automatickým obnovením spojení).
 
Senzorová stanice (MicroPython — Raspberry Pi Pico 2 W):
- vzysilani.py - Firmware pro mikrokontrolér Raspberry Pi Pico 2 W zajišťující pravidelné měření a odesílání dat přes MQTT na topic ite26/green (každých 60 s):
- connect_wifi() & sync_time(): Připojí desku k Wi-Fi a synchronizuje interní RTC hodiny přes NTP (ntp.zcu.cz a záložní servery) pro přesná UTC časová razítka.
- read_sensors_payload(): Vyčítá teplotu ze senzoru DS18B20 (1-Wire, GP5), vlhkost a záložní teplotu ze senzoru AM2302/DHT22 (GP4) a intenzitu osvětlení ze senzoru BH1750 (I2C0, SDA=GP0, SCL=GP1, adresa 0x23) a sestavuje validní JSON payload.
- main(): Řídí hlavní smyčku měření s využitím hardwarového Watchdog Timeru (WDT, 8 s), automatickým obnovením spojení při výpadku Wi-Fi/MQTT a bezpečným uzavíráním TCP soketu po každém odeslání.


## 3. ZÁVISLOSTI A KONFIGURACE


Závislosti:
* Operační systém Linux (Debian / Ubuntu)
* Python 3.10+
* Knihovny uvedené v requirements.txt (tornado, aiomqtt, httpx)
* SQLite 3 (součást standardní knihovny Pythonu)

Konfigurace (proměnné prostředí):
Hesla a přístupové údaje nejsou uloženy v Git repozitáři — aplikaci se předávají přes proměnné prostředí uložené na serveru v souboru .env (vyloučeném z verzování v .gitignore) a načítané direktivou EnvironmentFile v systemd:

* MQTT_HOST       - Adresa MQTT brokeru (výchozí: 147.228.124.47)
* MQTT_PORT       - Port MQTT brokeru (výchozí: 1883)
* MQTT_USER       - Přihlašovací jméno k brokeru (student)
* MQTT_PASS       - Heslo k brokeru (<nastavit_v_.env>)
* AIMTEC_API_URL  - Základní URL zákaznického API (https://hvow92zgo5.execute-api.eu-central-1.amazonaws.com/enviserver)
* AIMTEC_USER     - Uživatelský účet týmu v Aimtec API (green)
* AIMTEC_PASS     - Heslo týmu do Aimtec API (<nastavit_v_.env>)
* PORT            - Port webového serveru (443)

Konfigurace senzorové stanice (vysilani_mereni.py):
Přístupové údaje k Wi-Fi a MQTT brokeru nejsou součástí repozitáře (v kódu jsou nahrazeny zástupnými hodnotami). Před nahráním do mikrokontroléru je nutné v horní části skriptu nastavit:
- WIFI_SSID, WIFI_PASS - Název a heslo bezdrátové sítě
- BROKER_USER, BROKER_PASS - Přihlašovací údaje k MQTT brokeru

## 4. SPUŠTĚNÍ A NASAZENÍ


Lokální spuštění:
  python3 -m venv venv
  source venv/bin/activate
  pip install -r requirements.txt

  export MQTT_USER="student"
  export MQTT_PASS="<heslo>"
  export AIMTEC_PASS="<heslo>"

  python server.py

Produkční nasazení jako systemd služba (Linux VM):
1. Umístěte zdrojové kódy projektu do /home/debian/iot_project a vytvořte virtuální prostředí venv.
2. Uložte proměnné prostředí do /home/debian/iot_project/.env s oprávněním chmod 600.
3. Nainstalujte a povolte službu:
   sudo cp iot-platform.service /etc/systemd/system/
   sudo systemctl daemon-reload
   sudo systemctl enable --now iot-platform
4. Ověření běhu a provozních logů:
   systemctl status iot-platform
   journalctl -u iot-platform -f


## 5. ROZDĚLENÍ ODPOVĚDNOSTI V TÝMU


* <Polina Polkovnychenko 1> - Firmware senzorové stanice v MicroPythonu (čtení senzorů DS18B20, AM2302, BH1750 a MQTT odesílání), webový dashboard a vizualizace grafů pro jednotlivé týmy (vysilani_mereni.py, static/index.html, static/style.css, static/app.js).
* <Tomáš Hrabák 2> - Příjem dat z MQTT, validace vstupních zpráv a databázová vrstva. Integrace se zákaznickým Aimtec REST API, správa autentizace a alertování (exporter.py, mqtt_worker.py, validator.py, database.py, iot-platform.service).
* Server.py se týká obou částí, takže za něj bereme zodpovědnost oba.


## 6. ŘEŠENÉ PROBLÉMY BĚHEM VÝVOJE


1. Chybný stav OFFLINE na dashboardu kvůli rozdílu časových zón (UTC vs. CET):
   * Problém: Časová razítka z MQTT brokeru jsou v UTC, ale neobsahují koncové Z. Prohlížeč v static/app.js je proto interpretoval jako lokální středoevropský čas (+1 h), což způsobilo zdánlivé stáří každé zprávy ~3600 sekund a zobrazení všech týmů jako OFFLINE. Současně byl původní limit 180 s delší než testovací hranice 130 s.
   * Řešení: Do static/app.js byla přidána funkce parseUtcTimestamp(), která časovým řetězcům bez zóny doplní Z před převodem na Date, práh offline stavu byl sjednocen na 125 s (čtený z /api/status) a kontrola na frontendu běží každou sekundu.
2. Přerušovaná čára osvětlení a zkreslené měřítko v grafu:
  * Problém: Některé týmy neposílají hodnotu osvětlení (illumination) v každé zprávě (hodnota null) nebo posílají nízké hodnoty (1 lx), což způsobovalo rozpad čáry v Chart.js a roztažení osy 0–1 přes celou výšku grafu.
  * Řešení: V konfiguraci datasetu v static/app.js bylo zapnuto propojení mezer (spanGaps: true) a nastaven doporučený rozsah osy (min: 0, suggestedMax: 100).
