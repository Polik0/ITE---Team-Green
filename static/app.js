/**
 * Klientský skript webového dashboardu.
 * Načítá výchozí data z /api/status, udržuje živé WebSocket spojení (/ws)
 * a každou sekundu vyhodnocuje stav ONLINE / OFFLINE pro všechny 4 týmy.
 */

const TEAMS = ['blue', 'green', 'red', 'white'];
let offLimitSec = 125; // Limit stáří poslední zprávy v sekundách (pod hranicí 130 s pro test výpadku)
let alarmTemp = 25.5;  // Prahová hodnota pro zobrazení teplotního varování na kartě

let state = {
    latest: {},
    stats_24h: {}
};

/**
 * Převede UTC časové razítko ze serveru (bez koncového 'Z') na objekt Date
 * v lokální časové zóně prohlížeče, aby nevznikal posun o +1/+2 hodiny.
 */
function parseUtcTimestamp(ts) {
    if (!ts) return null;
    const normalized = String(ts).trim().replace(' ', 'T');
    const hasZone = /([zZ]|[+-]\d{2}:?\d{2})$/.test(normalized);
    return new Date(hasZone ? normalized : `${normalized}Z`);
}

/**
 * Vykreslí stavové karty všech týmů do mřížky #sensor-grid.
 * TIP PRO ÚPRAVU: Zde se mění HTML šablona karty (např. přidání další metriky nebo barvy alarmu).
 */
function renderCards() {
    const grid = document.getElementById('sensor-grid');
    grid.innerHTML = '';

    TEAMS.forEach(team => {
        const data = state.latest[team];
        const stats = state.stats_24h[team] || { avg_temperature: 0, count: 0 };

        let isOnline = false;
        let lastTimeStr = 'Žádná data';
        let tempDisplay = '-- °C';
        let isAlarm = false;

        if (data) {
            const lastMsgDate = parseUtcTimestamp(data.timestamp);
            const now = new Date();
            const diffSec = (now - lastMsgDate) / 1000;

            isOnline = diffSec <= offLimitSec;
            lastTimeStr = lastMsgDate.toLocaleTimeString('cs-CZ');
            tempDisplay = `${data.temperature} °C`;

            if (data.temperature > alarmTemp) {
                isAlarm = true;
            }
        }

        const card = document.createElement('div');
        card.className = `card ${team}`;
        card.innerHTML = `
            <span class="status-badge ${isOnline ? 'online' : 'offline'}">
                ${isOnline ? 'ONLINE' : 'OFFLINE'}
            </span>
            <h3>Tým ${team.toUpperCase()}</h3>
            <div class="temp-value ${isAlarm ? 'alarm' : ''}">${tempDisplay}</div>
            ${isAlarm ? '<div style="color:red; font-weight:bold;">⚠️ Překročena teplota!</div>' : ''}

            <div class="meta-info">
                <strong>Vlhkost:</strong> ${data && data.humidity !== null ? data.humidity + ' %' : 'N/A'}<br>
                <strong>Osvětlení:</strong> ${data && data.illumination !== null ? data.illumination + ' lx' : 'N/A'}<br>
                <strong>Poslední měření:</strong> ${lastTimeStr}
            </div>

            <div class="stats-box">
                <strong>Statistika (24h):</strong><br>
                Průměr: ${stats.avg_temperature} °C<br>
                Platných zpráv: ${stats.count}
            </div>
        `;
        grid.appendChild(card);
    });
}

/** Načte počáteční stav a limity z REST endpointu GET /api/status po otevření stránky. */
async function fetchInitialStatus() {
    try {
        const res = await fetch('/api/status');
        const json = await res.json();
        state.latest = json.latest || {};
        state.stats_24h = json.stats_24h || {};
        if (typeof json.offline_threshold_seconds === 'number') {
            offLimitSec = json.offline_threshold_seconds;
        }
        if (typeof json.temp_alarm_limit === 'number') {
            alarmTemp = json.temp_alarm_limit;
        }
        renderCards();
    } catch (e) {
        console.error("Chyba při načítání stavu:", e);
    }
}

/** Otevře WebSocket spojení (/ws) pro příjem nových měření v reálném čase s auto-reconnectem. */
function initWebSocket() {
    const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
    const ws = new WebSocket(`${protocol}//${window.location.host}/ws`);

    ws.onmessage = (event) => {
        const msg = JSON.parse(event.data);
        if (msg.type === 'measurement') {
            const d = msg.data;
            state.latest[d.team_name] = d;

            if (!state.stats_24h[d.team_name]) {
                state.stats_24h[d.team_name] = { avg_temperature: d.temperature, count: 1 };
            } else {
                state.stats_24h[d.team_name].count += 1;
            }

            renderCards();
        }
    };

    ws.onclose = () => {
        setTimeout(initWebSocket, 3000);
    };
}

// Periodická kontrola stavu OFFLINE každou sekundu (aby přechod nastal přesně po 125 s)
setInterval(renderCards, 1000);

// Inicializace po načtení stránky
fetchInitialStatus();
initWebSocket();
