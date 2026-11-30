/* SmartSeal+ dashboard
 *
 * One page, three views chosen by the URL hash:
 *   #/            home: a card per seal, load information, route map, camera
 *   #/seal/<id>   one seal: temperature, vibration and acceleration graphs + events
 *   #/archives    saved sessions
 *
 * The server pushes an "update" message (/api/stream) whenever the gateway
 * stores something; the page then fetches fresh data straight away.
 * Temperature limits and the offline timeout come from the gateway
 * (Gateway/rules.py) through /api/state; nothing is hard-coded here.
 */

"use strict";

const MAX_TABLE_ROWS = 1000;
const MAX_CHART_POINTS = 600;
const CAMERA_RETRY_MS = 3000;
const CAMERA_RECONNECT_MS = 9 * 60 * 1000;   // server ends a stream after 10 min

const csrfMeta = document.querySelector('meta[name="csrf-token"]');
const canDeleteArchives = csrfMeta.dataset.canDelete === "true";

let state = null;            // latest /api/state
let serverOffsetMs = 0;      // server clock - browser clock
let sealEvents = [];         // events of the seal being viewed

// =====================================================================
// Small helpers
// =====================================================================

const $ = (selector) => document.querySelector(selector);

function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
}

function badge(text, kind) {
    return el("span", `badge badge-${kind}`, text);
}

function parseTime(value) {
    const time = new Date(value).getTime();
    return Number.isFinite(time) ? time : null;
}

function serverNow() {
    return Date.now() + serverOffsetMs;
}

function formatTime(value) {
    const time = parseTime(value);
    return time === null ? "" : new Date(time).toLocaleString();
}

function formatAgo(value) {
    const time = parseTime(value);
    if (time === null) return "never";
    const seconds = Math.max(0, Math.round((serverNow() - time) / 1000));
    if (seconds < 60) return `${seconds} s ago`;
    if (seconds < 3600) return `${Math.floor(seconds / 60)} min ago`;
    return `${Math.floor(seconds / 3600)} h ${Math.floor((seconds % 3600) / 60)} min ago`;
}

async function getJSON(url) {
    const response = await fetch(url, { cache: "no-store" });
    if (!response.ok) throw new Error(`${url}: HTTP ${response.status}`);
    return response.json();
}

// Run an async refresh at most once at a time; a request that arrives while
// one is running is remembered and run once afterwards.
function coalesced(task) {
    let running = false;
    let again = false;
    return async function run() {
        if (running) { again = true; return; }
        running = true;
        try {
            do { again = false; await task(); } while (again);
        } catch (error) {
            console.error(error);
        } finally {
            running = false;
        }
    };
}

// =====================================================================
// Reading -> display (one place for each sensor)
// =====================================================================

function temperatureStatus(temperatureF) {
    if (temperatureF === null || temperatureF === undefined) return "unknown";
    if (temperatureF < state.rules.temp_low_f) return "low";
    if (temperatureF > state.rules.temp_high_f) return "high";
    return "normal";
}

function temperatureView(event) {
    const status = temperatureStatus(event.temperature_f);
    const wrap = el("span", "reading");
    if (status === "unknown") {
        wrap.append(badge("Warming up", "muted"));
        return wrap;
    }
    wrap.append(
        el("strong", "", `${event.temperature_f.toFixed(1)} °F`),
        " ",
        badge(status === "normal" ? "In range" : status === "low" ? "Too low" : "Too high",
              status === "normal" ? "ok" : "danger"),
    );
    return wrap;
}

// vibration_detected comes from the seal and is the only thing that decides "Detected".
function vibrationView(event) {
    const wrap = el("span", "reading");
    wrap.append(
        el("strong", "", `${Math.round(event.vibration_mv)} mV`),
        " ",
        event.vibration_detected ? badge("Detected", "warn") : badge("Not detected", "ok"),
    );
    return wrap;
}

// Movement is decided from the jolt, with the gateway's threshold (rules.py).
function isMovement(event) {
    return (event.jolt_mg ?? 0) >= state.rules.movement_jolt_mg;
}

function isDetection(event) {
    return event.vibration_detected || isMovement(event);
}

function accelerometerView(event) {
    const wrap = el("span", "reading");
    wrap.append(
        el("strong", "", `${event.jolt_mg ?? "—"} mg`),
        " ",
        isMovement(event) ? badge("Movement detected", "warn") : badge("No movement", "ok"),
    );
    return wrap;
}

// ---------------- Orientation (which way gravity points) ----------------

// X/Y/Z are in milli-g. Flat, face up = (0, 0, 1000).
function orientationOf(event) {
    const x = event.accel_x_mg, y = event.accel_y_mg, z = event.accel_z_mg;
    if ([x, y, z].some((v) => v === null || v === undefined)) return null;
    const size = Math.hypot(x, y, z) || 1;
    const tilt = Math.acos(Math.max(-1, Math.min(1, z / size))) * 180 / Math.PI;
    return { x, y, z, size, tilt };
}

const VIEW_ANGLE = "rotateX(-22deg) rotateY(-32deg)";

// A small 3D box drawn the way the seal sits: its TOP face is the seal's +Z
// side. The box is turned so the direction the sensor feels as "up" (the
// measured gravity direction) points up on screen.
function orientationBox(event, sizePx) {
    const scene = el("div", "box-scene");
    scene.style.setProperty("--s", `${sizePx}px`);
    const box = el("div", "box");
    for (const [face, label] of [
        ["top", "TOP"], ["bottom", ""], ["front", "-Y"], ["back", "+Y"], ["right", "+X"], ["left", "-X"],
    ]) {
        box.append(el("div", `box-face box-${face}`, label));
    }
    scene.append(box);
    setBoxOrientation(box, event);
    return scene;
}

function setBoxOrientation(box, event) {
    const o = orientationOf(event);
    if (!o) { box.style.transform = VIEW_ANGLE; return; }
    // Turn that takes the measured "up" (in seal coordinates) onto the seal's
    // +Z axis: axis = up x Z, angle = the angle between them.
    const ux = o.x / o.size, uy = o.y / o.size, uz = o.z / o.size;
    const angle = Math.acos(Math.max(-1, Math.min(1, uz)));
    // Seal axes on screen: +X right, +Z up, +Y into the screen.
    // CSS axes: +X right, +Y down, +Z toward you.
    const cssAxis = [uy, 0, ux];
    const length = Math.hypot(...cssAxis);
    const turn = length < 1e-6
        ? (uz < 0 ? "rotateX(180deg)" : "")
        : `rotate3d(${cssAxis.map((v) => (v / length).toFixed(4)).join(",")}, ${(-angle).toFixed(4)}rad)`;
    box.style.transform = `${VIEW_ANGLE} ${turn}`;
}

function orientationBars(event) {
    const o = orientationOf(event);
    const wrap = el("div", "axis-bars");
    for (const axis of ["x", "y", "z"]) {
        const value = o ? o[axis] : 0;
        const row = el("div", "axis-row");
        const track = el("div", "axis-track");
        const fill = el("div", `axis-fill axis-${axis}`);
        const fraction = Math.max(-1, Math.min(1, value / 1000));
        fill.style.left = fraction < 0 ? `${50 + fraction * 50}%` : "50%";
        fill.style.width = `${Math.abs(fraction) * 50}%`;
        track.append(fill);
        row.append(el("span", "axis-name", axis.toUpperCase()), track,
                   el("span", "axis-value", o ? `${(value / 1000).toFixed(2)} g` : "—"));
        wrap.append(row);
    }
    return wrap;
}

function locationView(event) {
    if (event.gps_latitude === null || event.gps_longitude === null) {
        return el("span", "muted", "—");
    }
    const lat = event.gps_latitude.toFixed(5);
    const lon = event.gps_longitude.toFixed(5);
    const link = el("a", "", `${lat}, ${lon}`);
    link.href = `https://www.openstreetmap.org/?mlat=${lat}&mlon=${lon}#map=15/${lat}/${lon}`;
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    return link;
}

function photoView(event) {
    if (!event.image_path) return el("span", "muted", "—");
    const link = el("a");
    link.href = `/images/${encodeURIComponent(event.image_path)}`;
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    const image = el("img", "thumb");
    image.src = link.href;
    image.alt = `Photo for event ${event.event_number}`;
    image.loading = "lazy";
    link.append(image);
    return link;
}

function eventRow(event, { showSeal = false } = {}) {
    const row = el("tr");
    if (isDetection(event)) row.className = "detection-row";
    const cells = [
        ...(showSeal ? [String(event.seal_id ?? "")] : []),
        String(event.event_number ?? ""),
        formatTime(event.timestamp),
        temperatureView(event),
        vibrationView(event),
        accelerometerView(event),
        locationView(event),
        photoView(event),
        event.ai_analysis || "",
    ];
    for (const content of cells) {
        const cell = el("td");
        cell.append(content);
        row.append(cell);
    }
    return row;
}

// =====================================================================
// Home view
// =====================================================================

function renderSealCards() {
    const container = $("#seal-cards");
    $("#no-seals").hidden = state.seals.length > 0;

    // Cards are kept and updated in place. Seals are never removed during a
    // session; a card only goes away when the gateway starts a new session.
    const current = new Set(state.seals.map((seal) => String(seal.seal_id)));
    for (const card of container.querySelectorAll(".seal-card")) {
        if (!current.has(card.dataset.sealId)) card.remove();
    }
    for (const seal of state.seals) {
        let card = container.querySelector(`.seal-card[data-seal-id="${seal.seal_id}"]`);
        if (!card) {
            card = $("#seal-card-template").content.firstElementChild.cloneNode(true);
            card.dataset.sealId = seal.seal_id;
            card.querySelector(".seal-name").textContent = `Seal ${seal.seal_id}`;
            const more = card.querySelector(".more-link");
            more.href = `#/seal/${seal.seal_id}`;
            more.setAttribute("aria-label", `More details for seal ${seal.seal_id}`);
            container.append(card);
        }
        const latest = seal.latest;
        const online = (serverNow() - parseTime(latest.timestamp)) / 1000 <= state.rules.seal_offline_seconds;
        card.classList.toggle("offline", !online);
        const status = card.querySelector(".status-badge");
        status.textContent = online ? "Online" : "Offline";
        status.className = `badge status-badge ${online ? "badge-ok" : "badge-muted"}`;
        card.querySelector(".last-seen").textContent = `Last packet ${formatAgo(latest.timestamp)}`;
        card.querySelector(".temperature").replaceChildren(temperatureView(latest));
        card.querySelector(".vibration").replaceChildren(vibrationView(latest));
        card.querySelector(".accelerometer").replaceChildren(accelerometerView(latest));
        card.querySelector(".event-count").textContent =
            `${seal.event_count} (${seal.detection_count} with vibration/movement)`;
    }
}

function renderLoadInfo() {
    const load = state.load;
    const track = state.gps_track;
    const current = track.length ? track[track.length - 1] : null;
    const items = [
        ["Load ID", load.load_id],
        ["Cargo", load.cargo],
        ["Driver", `${load.driver_name} (${load.driver_id})`],
        ["Truck", load.truck_id],
        ["Start location", load.start_location],
        ["Destination", load.destination],
        ["Current location", current
            ? `${current.latitude.toFixed(5)}, ${current.longitude.toFixed(5)}`
            : "Waiting for GPS"],
        ["Date and time", new Date(serverNow()).toLocaleString()],
        ["Session started", state.session_start ? formatTime(state.session_start) : "—"],
    ];
    const list = $("#load-info");
    list.replaceChildren();
    for (const [label, value] of items) {
        list.append(el("dt", "", label), el("dd", "", value));
    }
}

// The map library (Leaflet) comes from unpkg.com. It is loaded in the
// background so the dashboard never waits for the internet; until it
// arrives, or if this device cannot reach unpkg.com, the route card shows
// a message instead of the map.
const LEAFLET_CSS = ["https://unpkg.com/leaflet@1.9.4/dist/leaflet.css",
                     "sha256-p4NxAoJBhIIN+hmNHrzRCf9tD/miZyoHS5obTRR9BMY="];
const LEAFLET_JS = ["https://unpkg.com/leaflet@1.9.4/dist/leaflet.js",
                    "sha256-20nQCchB9co0qIjJZRGuk2/Z9VM+kNiyxNV1lvTlZBo="];
const LEAFLET_TIMEOUT_MS = 15000;
let leafletStatus = "loading";   // "loading" | "ready" | "failed"

function loadLeaflet() {
    const settle = (status) => {
        if (leafletStatus === "ready") return;
        leafletStatus = status;
        if (state && currentView() === "home") renderRoute();
    };
    const css = document.createElement("link");
    css.rel = "stylesheet";
    [css.href, css.integrity] = LEAFLET_CSS;
    css.crossOrigin = "anonymous";
    document.head.append(css);

    const script = document.createElement("script");
    [script.src, script.integrity] = LEAFLET_JS;
    script.crossOrigin = "anonymous";
    script.async = true;
    script.onload = () => settle("ready");
    script.onerror = () => settle("failed");
    document.head.append(script);
    setTimeout(() => { if (leafletStatus === "loading") settle("failed"); }, LEAFLET_TIMEOUT_MS);
}

let routeMap = null;
let routeLayer = null;
let routeSignature = "";

function renderSpeed() {
    const latest = state.gps_track.at(-1);
    const speed = latest ? latest.speed_mph : null;
    $("#route-speed").textContent =
        speed === null || speed === undefined ? "Waiting for GPS" : `${Math.round(speed)} mph`;
}

function renderRoute() {
    renderSpeed();
    const points = state.gps_track.map((p) => [p.latitude, p.longitude]);
    const message = $("#route-empty");
    if (leafletStatus !== "ready") {
        message.hidden = false;
        message.textContent = leafletStatus === "loading"
            ? "Loading map…"
            : "Map unavailable: this device cannot reach unpkg.com (the map needs internet). "
              + (points.length
                  ? `Current position: ${points.at(-1)[0].toFixed(5)}, ${points.at(-1)[1].toFixed(5)}.`
                  : "No GPS position yet.");
        return;
    }
    message.hidden = points.length > 0;
    message.textContent = "Waiting for a GPS fix. Map tiles need internet access.";
    if (!routeMap) {
        routeMap = L.map("route-map").setView([39.5, -98.35], 4);
        // OpenStreetMap's tile servers block requests that do not say which
        // site they come from, so tiles (only) send the page's origin as the
        // Referer; the rest of the dashboard sends none.
        L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
            maxZoom: 19,
            referrerPolicy: "strict-origin-when-cross-origin",
            attribution: '&copy; <a href="https://www.openstreetmap.org/copyright" '
                + 'target="_blank" rel="noopener">OpenStreetMap</a> contributors',
        }).addTo(routeMap);
        routeLayer = L.featureGroup().addTo(routeMap);
    }
    const signature = `${points.length}:${points.at(-1)}`;
    if (signature === routeSignature) return;
    const firstDraw = routeSignature === "";
    routeSignature = signature;

    routeLayer.clearLayers();
    if (!points.length) return;
    L.polyline(points, { color: "#1769aa", weight: 4 }).addTo(routeLayer);
    L.circleMarker(points[0], { radius: 6, color: "#15803d", fillOpacity: 1 })
        .bindTooltip("Start").addTo(routeLayer);
    L.circleMarker(points.at(-1), { radius: 8, color: "#c2410c", fillOpacity: 1 })
        .bindTooltip("Current position").addTo(routeLayer);
    if (firstDraw || points.length < 3) {
        routeMap.fitBounds(routeLayer.getBounds(), { padding: [24, 24], maxZoom: 14 });
    }
}

// Camera: one continuous MJPEG stream (/camera/stream) played by the <img>.
// It is closed when you leave the home page, retried if it fails, and
// reopened before the server ends it.
let cameraTimer = null;
let cameraActive = false;

// Stream the camera only on the home page during a session (the gateway
// runs the camera), and only after the page has finished loading.
function updateCamera() {
    const wanted = currentView() === "home" && Boolean(state?.gateway?.running);
    if (wanted && !cameraActive) {
        if (document.readyState === "complete") startCamera();
        else window.addEventListener("load", updateCamera, { once: true });
    } else if (!wanted && cameraActive) {
        stopCamera();
    }
}

function startCamera() {
    clearTimeout(cameraTimer);
    if (currentView() !== "home") return;
    cameraActive = true;
    const image = $("#camera-feed");
    image.onload = () => {
        image.hidden = false;
        $("#camera-empty").hidden = true;
    };
    image.onerror = () => {
        image.hidden = true;
        $("#camera-empty").hidden = false;
        clearTimeout(cameraTimer);
        cameraTimer = setTimeout(startCamera, CAMERA_RETRY_MS);
    };
    image.src = `/camera/stream?t=${Date.now()}`;
    cameraTimer = setTimeout(startCamera, CAMERA_RECONNECT_MS);
}

function stopCamera() {
    cameraActive = false;
    clearTimeout(cameraTimer);
    const image = $("#camera-feed");
    image.onerror = null;
    image.removeAttribute("src");   // closes the stream
}

const refreshHome = coalesced(async () => {
    const fresh = await getJSON("/api/state");
    serverOffsetMs = parseTime(fresh.server_time) - Date.now();
    state = fresh;
    if (currentView() === "home") {
        renderSession();
        if (state.gateway.running) {
            renderSealCards();
            renderLoadInfo();
            renderRoute();
        }
    }
});

// ---------------- Gateway session (start / stop) ----------------

let pendingSession = null;     // "start" | "stop" while waiting for the gateway
let pendingSince = 0;

function renderSession() {
    const gateway = state.gateway;
    const running = gateway.running;
    if (pendingSession && (running === (pendingSession === "start") || Date.now() - pendingSince > 90000)) {
        pendingSession = null;             // the gateway did it (or gave up)
    }
    $("#no-session").hidden = running;
    $("#session-content").hidden = !running;
    updateCamera();

    if (running) {
        $("#session-since").textContent = formatTime(gateway.started_at);
        const stop = $("#stop-session");
        stop.hidden = !state.signed_in;
        stop.disabled = pendingSession === "stop";
        stop.textContent = pendingSession === "stop" ? "Stopping and archiving…" : "Stop session";
        if (routeMap) setTimeout(() => routeMap.invalidateSize(), 0);
        return;
    }

    const archived = $("#session-archived");
    archived.hidden = !gateway.stopped_at;
    archived.textContent = gateway.last_archive
        ? `Gateway session archived: ${gateway.last_archive} (${formatTime(gateway.stopped_at)}).`
        : `Gateway session stopped ${formatTime(gateway.stopped_at)}; it had no events to archive.`;
    const error = $("#session-error");
    error.hidden = !gateway.message;
    error.textContent = gateway.message || "";

    const start = $("#start-session");
    start.hidden = !state.signed_in;
    $("#start-signin").hidden = state.signed_in;
    start.disabled = pendingSession === "start";
    start.textContent = pendingSession === "start" ? "Starting…" : "Start session";
}

async function requestSession(action) {
    if (action === "stop" &&
        !confirm("Stop the gateway session? Its events will be archived.")) {
        return;
    }
    const response = await fetch(`/api/session/${action}`, {
        method: "POST",
        headers: { "X-CSRF-Token": csrfMeta.content },
    });
    if (!response.ok) {
        alert(response.status === 401 ? "Sign in first." : "Could not reach the gateway.");
        return;
    }
    pendingSession = action;
    pendingSince = Date.now();
    renderSession();
}

// =====================================================================
// Seal detail view
// =====================================================================

// lines: [{ points: [{t, v, mark}], color, label }]
function drawChart(canvas, lines, { limits = [] } = {}) {
    // Draw at the screen's pixel density; remember the logical height once.
    const height = Number(canvas.dataset.height || canvas.getAttribute("height"));
    canvas.dataset.height = height;
    canvas.style.width = "100%";
    canvas.style.height = `${height}px`;
    const width = canvas.clientWidth || 600;
    const ratio = window.devicePixelRatio || 1;
    canvas.width = width * ratio;
    canvas.height = height * ratio;
    const ctx = canvas.getContext("2d");
    ctx.setTransform(ratio, 0, 0, ratio, 0, 0);

    const pad = { left: 52, right: 12, top: 12, bottom: 28 };
    const plotW = width - pad.left - pad.right;
    const plotH = height - pad.top - pad.bottom;

    ctx.font = "12px system-ui, sans-serif";
    ctx.fillStyle = "#5b6770";
    lines = lines.map((line) => {
        let points = line.points;
        if (points.length > MAX_CHART_POINTS) {
            const step = (points.length - 1) / (MAX_CHART_POINTS - 1);
            points = Array.from({ length: MAX_CHART_POINTS }, (_, i) => points[Math.round(i * step)]);
        }
        return { ...line, points };
    });
    const all = lines.flatMap((line) => line.points);
    if (all.length === 0) {
        ctx.fillText("No readings yet", pad.left, pad.top + 20);
        return;
    }
    const times = all.map((p) => p.t);
    const values = all.map((p) => p.v).concat(limits.map((l) => l.value));
    let tMin = Math.min(...times);
    let tMax = Math.max(...times);
    if (tMax === tMin) { tMin -= 1000; tMax += 1000; }
    let vMin = Math.min(...values);
    let vMax = Math.max(...values);
    const margin = (vMax - vMin) * 0.1 || 1;
    const neverNegative = vMin >= 0;
    vMin -= margin; vMax += margin;
    if (neverNegative) vMin = Math.max(0, vMin);   // e.g. jolt cannot go below 0

    const x = (t) => pad.left + ((t - tMin) / (tMax - tMin)) * plotW;
    const y = (v) => pad.top + (1 - (v - vMin) / (vMax - vMin)) * plotH;

    // Grid and axis labels.
    ctx.strokeStyle = "#e3e8eb";
    ctx.lineWidth = 1;
    for (let i = 0; i <= 4; i += 1) {
        const value = vMin + ((vMax - vMin) * i) / 4;
        const yy = y(value);
        ctx.beginPath(); ctx.moveTo(pad.left, yy); ctx.lineTo(width - pad.right, yy); ctx.stroke();
        ctx.fillText(`${value.toFixed(value >= 100 ? 0 : 1)}`, 4, yy + 4);
    }
    ctx.fillText(new Date(tMin).toLocaleTimeString(), pad.left, height - 8);
    const endLabel = new Date(tMax).toLocaleTimeString();
    ctx.fillText(endLabel, width - pad.right - ctx.measureText(endLabel).width, height - 8);

    // Limit lines (e.g. temperature range).
    for (const limit of limits) {
        ctx.strokeStyle = "#be123c";
        ctx.setLineDash([6, 4]);
        ctx.beginPath(); ctx.moveTo(pad.left, y(limit.value)); ctx.lineTo(width - pad.right, y(limit.value)); ctx.stroke();
        ctx.setLineDash([]);
        ctx.fillStyle = "#be123c";
        ctx.fillText(limit.label, width - pad.right - ctx.measureText(limit.label).width, y(limit.value) - 4);
        ctx.fillStyle = "#5b6770";
    }

    // Data lines; detection points marked; a legend when lines have labels.
    let legendX = pad.left + 4;
    for (const line of lines) {
        ctx.strokeStyle = line.color;
        ctx.lineWidth = 2;
        ctx.beginPath();
        line.points.forEach((p, i) => (i ? ctx.lineTo(x(p.t), y(p.v)) : ctx.moveTo(x(p.t), y(p.v))));
        ctx.stroke();
        ctx.fillStyle = "#c2410c";
        for (const p of line.points) {
            if (p.mark) { ctx.beginPath(); ctx.arc(x(p.t), y(p.v), 3.5, 0, Math.PI * 2); ctx.fill(); }
        }
        if (line.label) {
            ctx.fillStyle = line.color;
            ctx.fillRect(legendX, pad.top + 2, 10, 10);
            ctx.fillStyle = "#1d2a33";
            ctx.fillText(line.label, legendX + 14, pad.top + 11);
            legendX += 24 + ctx.measureText(line.label).width;
        }
    }
}

function renderSealCharts() {
    const chronological = [...sealEvents].reverse();
    const series = (pick, mark) => chronological
        .filter((e) => pick(e) !== null && pick(e) !== undefined)
        .map((e) => ({ t: parseTime(e.timestamp), v: pick(e), mark: mark ? mark(e) : false }))
        .filter((p) => p.t !== null);

    drawChart($("#chart-temperature"), [{ points: series((e) => e.temperature_f), color: "#1769aa" }], {
        limits: [
            { value: state.rules.temp_low_f, label: `${state.rules.temp_low_f} °F min` },
            { value: state.rules.temp_high_f, label: `${state.rules.temp_high_f} °F max` },
        ],
    });
    drawChart($("#chart-vibration"), [{
        points: series((e) => e.vibration_mv, (e) => e.vibration_detected), color: "#7e22ce",
    }]);
    drawChart($("#chart-jolt"), [{
        points: series((e) => e.jolt_mg, isMovement), color: "#c2410c",
    }], {
        limits: [{ value: state.rules.movement_jolt_mg, label: "movement" }],
    });
}

function renderSealOrientation(sealId) {
    const seal = state.seals.find((s) => s.seal_id === sealId);
    const holder = $("#seal-orientation");
    if (!seal) { holder.replaceChildren(); return; }
    if (!holder.querySelector(".box")) {
        holder.replaceChildren(orientationBox(seal.latest, 90), el("div", "orientation-details"));
    }
    setBoxOrientation(holder.querySelector(".box"), seal.latest);
    const o = orientationOf(seal.latest);
    holder.querySelector(".orientation-details").replaceChildren(
        el("p", "orientation-tilt", o ? `Tilted ${Math.round(o.tilt)}° from lying flat` : "No orientation yet"),
        orientationBars(seal.latest),
        el("p", "muted", "Which way gravity points for the seal. Flat, face up: X 0, Y 0, Z 1 g."),
    );
}

function renderSealSummary(sealId) {
    const seal = state.seals.find((s) => s.seal_id === sealId);
    const summary = $("#seal-summary");
    summary.replaceChildren();
    if (!seal) {
        summary.append(el("p", "empty", "This seal has not sent anything this session."));
        return;
    }
    const online = (serverNow() - parseTime(seal.latest.timestamp)) / 1000 <= state.rules.seal_offline_seconds;
    summary.append(
        badge(online ? "Online" : "Offline", online ? "ok" : "muted"),
        el("span", "", `Last packet ${formatAgo(seal.latest.timestamp)}`),
        temperatureView(seal.latest),
        vibrationView(seal.latest),
        accelerometerView(seal.latest),
    );
}

function renderSealTable() {
    const onlyDetections = $("#only-detections").checked;
    const rows = sealEvents.filter((e) => !onlyDetections || isDetection(e));
    const body = $("#seal-events");
    body.replaceChildren(...rows.slice(0, MAX_TABLE_ROWS).map((e) => eventRow(e)));
    const note = $("#seal-events-note");
    note.hidden = rows.length > 0 && rows.length <= MAX_TABLE_ROWS;
    note.textContent = rows.length === 0
        ? "No events to show."
        : `Showing the newest ${MAX_TABLE_ROWS} of ${rows.length} events.`;
}

const refreshSeal = coalesced(async () => {
    const sealId = currentSealId();
    if (sealId === null) return;
    const [fresh, events] = await Promise.all([
        getJSON("/api/state"),
        getJSON(`/api/seals/${sealId}/events`),
    ]);
    if (currentSealId() !== sealId) return;
    serverOffsetMs = parseTime(fresh.server_time) - Date.now();
    state = fresh;
    sealEvents = events;
    $("#seal-title").textContent = `Seal ${sealId}`;
    renderSealSummary(sealId);
    renderSealOrientation(sealId);
    renderSealCharts();
    renderSealTable();
});

// =====================================================================
// Archives view
// =====================================================================

async function loadArchiveList() {
    if (!state) {
        state = await getJSON("/api/state");   // rules (e.g. movement threshold)
    }
    const select = $("#archive-select");
    const previous = select.value;
    const names = await getJSON("/api/archives");
    select.replaceChildren(...names.map((name) => new Option(name.replace(/^SmartSeal_Events_|\.csv$/g, ""), name)));
    if (names.includes(previous)) select.value = previous;
    $("#archive-empty").hidden = names.length > 0;
    $("#delete-archive").disabled = !canDeleteArchives || names.length === 0;
    await showArchive();
}

async function showArchive() {
    const name = $("#archive-select").value;
    const body = $("#archive-events");
    if (!name) { body.replaceChildren(); return; }
    const events = await getJSON(`/api/archives/${encodeURIComponent(name)}`);
    body.replaceChildren(...events.slice(-MAX_TABLE_ROWS).reverse().map((e) => eventRow(e, { showSeal: true })));
}

async function deleteArchive() {
    const name = $("#archive-select").value;
    if (!name || !confirm(`Delete archive ${name}? This cannot be undone.`)) return;
    const response = await fetch(`/api/archives/${encodeURIComponent(name)}`, {
        method: "DELETE",
        headers: { "X-CSRF-Token": csrfMeta.content },
    });
    if (!response.ok) alert("Could not delete the archive.");
    await loadArchiveList();
}

// =====================================================================
// Routing and live updates
// =====================================================================

function currentView() {
    const hash = location.hash || "#/";
    if (hash.startsWith("#/seal/")) return "seal";
    if (hash === "#/archives") return "archives";
    return "home";
}

function currentSealId() {
    const match = /^#\/seal\/(\d+)$/.exec(location.hash);
    return match ? Number(match[1]) : null;
}

function refreshCurrentView() {
    const view = currentView();
    if (view === "home") return refreshHome();
    if (view === "seal") return refreshSeal();
    return undefined;   // archives do not change while you look at them
}

function showView() {
    const view = currentView();
    for (const section of document.querySelectorAll(".view")) {
        section.hidden = section.id !== `view-${view}`;
    }
    if (view === "home") {
        updateCamera();
        setTimeout(() => routeMap?.invalidateSize(), 0);
    } else {
        stopCamera();
        if (view === "archives") loadArchiveList().catch(console.error);
        else sealEvents = [];
    }
    refreshCurrentView();
}

function connectLiveUpdates() {
    const status = $("#connection-status");
    const source = new EventSource("/api/stream");
    source.addEventListener("update", () => {
        status.textContent = "Live";
        status.className = "connection live";
        refreshCurrentView();
    });
    source.onerror = () => {
        status.textContent = "Reconnecting…";
        status.className = "connection lost";
    };
}

window.addEventListener("hashchange", () => { window.scrollTo(0, 0); showView(); });
window.addEventListener("resize", () => { if (currentView() === "seal" && state) renderSealCharts(); });
$("#only-detections").addEventListener("change", renderSealTable);
$("#archive-select").addEventListener("change", () => showArchive().catch(console.error));
$("#delete-archive").addEventListener("click", () => deleteArchive().catch(console.error));
$("#start-session").addEventListener("click", () => requestSession("start").catch(console.error));
$("#stop-session").addEventListener("click", () => requestSession("stop").catch(console.error));

// Keep "x s ago", online/offline and the clock current between packets.
setInterval(() => {
    if (!state) return;
    if (currentView() === "home" && state.gateway.running) { renderSealCards(); renderLoadInfo(); }
    if (currentView() === "seal") renderSealSummary(currentSealId());
}, 1000);

loadLeaflet();
showView();
connectLiveUpdates();
