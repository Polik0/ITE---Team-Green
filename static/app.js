/**
 * Klientský skript webového dashboardu.
 * Načítá výchozí data z /api/status a historii z /api/history/<team>,
 * udržuje živé WebSocket spojení (/ws), vyhodnocuje stav ONLINE / OFFLINE
 * pro všechny 4 týmy a vykresluje jednoduché grafy.
 */

const TEAMS = ['blue', 'green', 'red', 'white'];
const MAX_HISTORY_POINTS = 30;

let offLimitSec = 125;
let alarmTemp = 25.5;
let selectedTeam = 'blue';
let teamChart = null;

let state = {
    latest: {},
    stats_24h: {},
    history: {
        blue: [],
        green: [],
        red: [],
        white: []
    }
};

function parseUtcTimestamp(ts) {
    if (!ts) return null;
    const normalized = String(ts).trim().replace(' ', 'T');
    const hasZone = /([zZ]|[+-]\d{2}:?\d{2})$/.test(normalized);
    return new Date(hasZone ? normalized : `${normalized}Z`);
}

function addHistoryPoint(team, measurement) {
    if (!state.history[team] || !measurement) return;

    const list = state.history[team];
    const last = list[list.length - 1];
    if (last && last.timestamp === measurement.timestamp) return;

    list.push({
        timestamp: measurement.timestamp,
        temperature: measurement.temperature,
        humidity: measurement.humidity,
        illumination: measurement.illumination
    });

    if (list.length > MAX_HISTORY_POINTS) {
        list.shift();
    }
}

function renderCards() {
    const grid = document.getElementById('sensor-grid');
    if (!grid) return;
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
            ${isAlarm ? '<div class="alarm-text">⚠️ Překročena teplota!</div>' : ''}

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

/** Vykreslí jednoduchý, statický čárový graf pro zvolený tým */
function renderChart() {
    const canvas = document.getElementById('teamChart');
    if (!canvas) return;

    const points = state.history[selectedTeam] || [];
    const labels = points.map(p => {
        const d = parseUtcTimestamp(p.timestamp);
        return d ? d.toLocaleTimeString('cs-CZ') : '';
    });
    const temps = points.map(p => p.temperature);
    const hums = points.map(p => p.humidity);
    const illums = points.map(p => p.illumination);

    if (teamChart) {
        teamChart.data.labels = labels;
        teamChart.data.datasets[0].data = temps;
        teamChart.data.datasets[1].data = hums;
        teamChart.data.datasets[2].data = illums;
        teamChart.update('none');
        return;
    }

    teamChart = new Chart(canvas.getContext('2d'), {
        type: 'line',
        data: {
            labels: labels,
            datasets: [
                {
                    label: 'Teplota (°C)',
                    data: temps,
                    borderColor: '#dc3545',
                    backgroundColor: '#dc3545',
                    borderWidth: 2,
                    pointRadius: 2,
                    fill: false,
                    tension: 0,
                    yAxisID: 'yTemp'
                },
                {
                    label: 'Vlhkost (%)',
                    data: hums,
                    borderColor: '#007bff',
                    backgroundColor: '#007bff',
                    borderWidth: 2,
                    pointRadius: 2,
                    fill: false,
                    tension: 0,
                    yAxisID: 'yHum'
                },
                {
                    label: 'Osvětlení (lx)',
                    data: illums,
                    borderColor: '#f39c12',
                    backgroundColor: '#f39c12',
                    borderWidth: 2,
                    pointRadius: 2,
                    fill: false,
                    tension: 0,
                    spanGaps: true, 
                    yAxisID: 'yIllum'
                }
            ]
        },
        options: {
            responsive: true,
            maintainAspectRatio: false,
            animation: false,
            events: [], // Vypne veškerou interaktivitu (hover, tooltipy, klikání)
            plugins: {
                tooltip: { enabled: false },
                legend: {
                    onClick: null // Zakáže klikání na položky v legendě
                }
            },
            scales: {
                yTemp: {
                    type: 'linear',
                    position: 'left',
                    title: { display: true, text: 'Teplota (°C)' }
                },
                yHum: {
                    type: 'linear',
                    position: 'right',
                    min: 0,
                    max: 100,
                    grid: { drawOnChartArea: false },
                    title: { display: true, text: 'Vlhkost (%)' }
                },
                yIllum: {
                    type: 'linear',
                    position: 'right',
                    min: 0,
                    suggestedMax: 100, 
                    grid: { drawOnChartArea: false },
                    title: { display: true, text: 'Osvětlení (lx)' }
                }
            }
        }
    });
}

function initTeamSelector() {
    const buttons = document.querySelectorAll('.team-btn');
    buttons.forEach(btn => {
        btn.addEventListener('click', () => {
            buttons.forEach(b => b.classList.remove('active'));
            btn.classList.add('active');
            selectedTeam = btn.dataset.team;
            renderChart();
        });
    });
}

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

        await Promise.all(TEAMS.map(async (team) => {
            try {
                const histRes = await fetch(`/api/history/${team}?limit=${MAX_HISTORY_POINTS}`);
                if (histRes.ok) {
                    const points = await histRes.json();
                    if (Array.isArray(points) && points.length > 0) {
                        state.history[team] = points;
                        return;
                    }
                }
            } catch (err) {
                console.warn(`Historie pro tým ${team} není dostupná:`, err);
            }

            if (state.latest[team]) {
                addHistoryPoint(team, state.latest[team]);
            }
        }));

        renderCards();
        renderChart();
    } catch (e) {
        console.error("Chyba při načítání stavu:", e);
    }
}

function initWebSocket() {
    const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
    const ws = new WebSocket(`${protocol}//${window.location.host}/ws`);

    ws.onmessage = (event) => {
        const msg = JSON.parse(event.data);
        if (msg.type === 'measurement') {
            const d = msg.data;
            state.latest[d.team_name] = d;
            addHistoryPoint(d.team_name, d);

            if (!state.stats_24h[d.team_name]) {
                state.stats_24h[d.team_name] = { avg_temperature: d.temperature, count: 1 };
            } else {
                state.stats_24h[d.team_name].count += 1;
            }

            renderCards();
            if (d.team_name === selectedTeam) {
                renderChart();
            }
        }
    };

    ws.onclose = () => {
        setTimeout(initWebSocket, 3000);
    };
}

setInterval(renderCards, 1000);

initTeamSelector();
fetchInitialStatus();
initWebSocket();
