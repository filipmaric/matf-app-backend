/* Copyright (c) 2026 Filip Marić. See LICENCE. */
import { qrCodeDataUrl } from './vendor/qrcode.js';

const basePath = window.APP_CONFIG?.BASE_PATH || "";
const buildingSelect = document.getElementById("building-select");
const buildingView = document.getElementById("live-building");
const state = document.getElementById("live-state");
const rotationStatus = document.getElementById("rotation-status");
const subtitle = document.getElementById("live-subtitle");
const liveTime = document.getElementById("live-time");
const liveDate = document.getElementById("live-date");
const fullscreenToggle = document.getElementById("fullscreen-toggle");
const urlParams = new URLSearchParams(location.search);
const requestedBuilding = urlParams.get("building");
const fullscreenLayoutRequested = ["1", "true", "yes"].includes((urlParams.get("fullscreen") || "").toLowerCase());
const fullScheduleUrl = "https://rezervacije.matf.bg.ac.rs/";

let rooms = [];
let occupancy = null;
let buildings = [];
let rotationIndex = 0;
let rotationTimer = null;
let hourlyRefreshTimer = null;

const localDate = (date = new Date()) => [date.getFullYear(), String(date.getMonth() + 1).padStart(2, "0"), String(date.getDate()).padStart(2, "0")].join("-");
const displayDate = (date) => new Intl.DateTimeFormat("sr-Latn-RS", { day: "2-digit", month: "2-digit", year: "numeric" }).format(date);
const buildingName = (room) => room.location || "Остале зграде";
const currentHour = () => new Date().getHours();
const escapeHtml = (value) => String(value ?? "").replace(/[&<>\"']/g, (character) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", "\"": "&quot;", "'": "&#39;",
}[character]));
const compactTeacherName = (name) => {
    const parts = String(name ?? "").trim().split(/\s+/).filter(Boolean);
    if (parts.length < 2) return parts.join(" ");
    return `${parts[0].charAt(0)}. ${parts.slice(1).join(" ")}`;
};

function updateClock() {
    const now = new Date();
    liveTime.textContent = now.toLocaleTimeString("sr-Latn-RS", { hour: "2-digit", minute: "2-digit" });
    liveDate.textContent = displayDate(now);
    if (occupancy) render();
}

function setFullscreenState(active) {
    document.body.classList.toggle("live-fullscreen", active);
    document.body.classList.remove("live-centered");
    fullscreenToggle.setAttribute("aria-pressed", String(active));
    fullscreenToggle.textContent = active ? "⛶ Изађи из целог екрана" : "⛶ Цео екран";
    requestAnimationFrame(() => {
        fitRoomCardHeight();
        fitRoomTitles();
        fitFullscreenPosition();
        alignFullScheduleQr();
    });
}

function setupFullScheduleQr() {
    const image = document.getElementById("full-schedule-qr-image");
    if (image) image.src = qrCodeDataUrl(fullScheduleUrl, 160, "#000", "#f5f5f5");
}

function alignFullScheduleQr() {
    requestAnimationFrame(() => {
        const qr = document.getElementById("full-schedule-qr");
        const roomCards = document.querySelectorAll("#live-building .room-card");
        const lastRoom = roomCards[roomCards.length - 1];
        if (!qr) return;
        qr.classList.remove("is-aligned");
        if (!lastRoom) {
            qr.style.top = "";
            qr.style.bottom = "18px";
            return;
        }
        qr.style.top = `${Math.max(18, Math.round(lastRoom.getBoundingClientRect().top))}px`;
        qr.style.bottom = "auto";
        requestAnimationFrame(() => qr.classList.add("is-aligned"));
    });
}

function fitRoomTitles() {
    const fullscreen = document.body.classList.contains("live-fullscreen");
    for (const detail of buildingView.querySelectorAll(".room-busy p")) {
        detail.style.fontSize = "";
        const fullDetail = detail.dataset.fullDetail || detail.textContent;
        const compactDetail = detail.dataset.compactDetail || fullDetail;
        detail.textContent = fullDetail;
        if (!fullscreen) continue;

        if (detail.scrollWidth > detail.clientWidth && compactDetail !== fullDetail) {
            detail.textContent = compactDetail;
        }
        let fontSize = parseFloat(getComputedStyle(detail).fontSize);
        while (detail.scrollWidth > detail.clientWidth && fontSize > 15) {
            fontSize = Math.max(15, fontSize - 0.5);
            detail.style.fontSize = `${fontSize}px`;
        }
    }
    buildingView.querySelectorAll(".room-title h4").forEach((title) => {
        title.style.fontSize = "";
        title.style.removeProperty("--title-lines");
        if (!fullscreen) return;

        const availableHeight = title.parentElement.getBoundingClientRect().height;
        const maxFontSize = parseFloat(getComputedStyle(title).fontSize);
        const minFontSize = Math.min(14, maxFontSize);
        title.style.display = "block";
        let fontSize = maxFontSize;
        let lines;
        while (true) {
            title.style.fontSize = `${fontSize}px`;
            const lineHeight = parseFloat(getComputedStyle(title).lineHeight);
            lines = Math.min(3, Math.floor((availableHeight + 0.05) / lineHeight));
            const textHeight = title.getBoundingClientRect().height;
            if (textHeight <= lines * lineHeight + 0.05 || fontSize === minFontSize) break;
            fontSize = Math.max(minFontSize, fontSize - 0.5);
        }
        title.style.display = "";
        title.style.setProperty("--title-lines", String(Math.max(1, lines)));
    });
}

function fitRoomCardHeight() {
    document.body.classList.remove("live-centered");
    if (!document.body.classList.contains("live-fullscreen")) {
        buildingView.style.removeProperty("--room-card-height");
        return;
    }
    const heading = buildingView.querySelector(".building-heading");
    const groups = [...buildingView.querySelectorAll(".room-group")];
    if (!heading || !groups.length) return;

    let cardRows = 0;
    let fixedHeight = 0;
    for (const group of groups) {
        const cards = group.querySelectorAll(".room-card");
        const rows = Math.max(1, Math.ceil(cards.length / 5));
        cardRows += rows;
        const grid = group.querySelector(".room-grid");
        const gridStyle = getComputedStyle(grid);
        const gridPadding = parseFloat(gridStyle.paddingTop) + parseFloat(gridStyle.paddingBottom);
        const rowGap = parseFloat(gridStyle.rowGap) || 0;
        // The floor label sits beside the cards and uses the same row height.
        fixedHeight += gridPadding + (rows - 1) * rowGap
            + parseFloat(getComputedStyle(group).borderTopWidth);
    }

    const top = buildingView.getBoundingClientRect().top;
    const bottomMargin = 18;
    const available = window.innerHeight - top - heading.getBoundingClientRect().height - bottomMargin;
    const cardHeight = Math.floor((available - fixedHeight) / cardRows);
    buildingView.style.setProperty("--room-card-height", `${Math.max(92, cardHeight)}px`);
}

function fitFullscreenPosition() {
    if (!document.body.classList.contains("live-fullscreen")) return;
    const shell = document.querySelector(".live-occupancy-shell");
    if (!shell || !buildingView.children.length) return;
    const shellStyle = getComputedStyle(shell);
    const bottomPadding = parseFloat(shellStyle.paddingBottom) || 0;
    const contentBottom = buildingView.getBoundingClientRect().bottom + bottomPadding;
    document.body.classList.toggle(
        "live-centered",
        contentBottom <= window.innerHeight - 12,
    );
}

async function toggleFullscreen() {
    if (document.fullscreenElement) {
        await document.exitFullscreen();
        return;
    }
    if (document.documentElement.requestFullscreen) {
        await document.documentElement.requestFullscreen();
    } else {
        setFullscreenState(!document.body.classList.contains("live-fullscreen"));
    }
}

async function getJson(path) {
    const response = await fetch(`${basePath}${path}`, { cache: "no-store" });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    return response.json();
}

function getSelectedBuilding() {
    return buildingSelect.value || buildings[rotationIndex] || buildings[0];
}

function render() {
    const selected = getSelectedBuilding();
    const hour = currentHour();
    const date = localDate();
    const selectedRooms = rooms.filter((room) => buildingName(room) === selected).sort((a, b) => {
        const aWing = a.floor_wing || "";
        const bWing = b.floor_wing || "";
        const wingOrder = (!aWing) - (!bWing);
        return wingOrder || aWing.localeCompare(bWing, "sr")
            || (a.display_order ?? a.priority ?? 999) - (b.display_order ?? b.priority ?? 999)
            || a.name.localeCompare(b.name, "sr");
    });
    const dataRooms = occupancy?.rooms || {};
    const busyRooms = selectedRooms.map((room) => {
        const event = (dataRooms[String(room.id)] || []).find((item) => item.start <= hour && hour < item.end && !item.canceled);
        return { room, event };
    });
    const occupied = busyRooms.filter(({ event }) => event).length;
    const free = busyRooms.length - occupied;
    const slotLabel = `${String(hour).padStart(2, "0")}.00-${String(hour + 1).padStart(2, "0")}.00`;

    subtitle.textContent = `${slotLabel} · ${occupied} заузето · ${free} слободно`;
    rotationStatus.textContent = buildingSelect.value ? "Фиксиран приказ" : `Аутоматска смена · ${selected}`;
    if (!selectedRooms.length) {
        state.textContent = "За ову зграду нема евидентираних учионица.";
        buildingView.innerHTML = "";
        return;
    }
    state.textContent = "";
    const groups = [];
    for (const item of busyRooms) {
        const label = item.room.floor_wing || "Остале учионице";
        let group = groups.find((candidate) => candidate.label === label);
        if (!group) { group = { label, items: [] }; groups.push(group); }
        group.items.push(item);
    }
    buildingView.innerHTML = `
      <div class="building-heading"><div><span class="building-kicker">ЗАУЗЕЋЕ УЧИОНИЦА · ${escapeHtml(slotLabel)}</span><h3>${escapeHtml(selected)}</h3></div><div class="building-count"><strong>${free}</strong><span>слободно од ${busyRooms.length}</span></div></div>
      ${groups.map((group) => `<section class="room-group"><h4>${escapeHtml(group.label)}</h4><div class="room-grid">${group.items.map(({ room, event }) => roomCard(room, event)).join("")}</div></section>`).join("")}`;
    requestAnimationFrame(() => {
        fitRoomCardHeight();
        fitRoomTitles();
        fitFullscreenPosition();
        alignFullScheduleQr();
    });
}

function roomCard(room, event) {
    if (!event) return `<article class="room-card room-free"><div class="room-card-top"><span class="room-name">${escapeHtml(room.name)}</span><span class="room-badge">СЛОБОДНА</span></div><p>Нема наставе у овом сату</p></article>`;
    if (event.type === "special") {
        const specialTitle = escapeHtml(event.lecture_name || "Посебан термин");
        return `<article class="room-card room-busy room-special"><div class="room-card-top"><span class="room-name">${escapeHtml(room.name)}</span><span class="room-badge">ЗАУЗЕТА</span></div><div class="room-title"><h4 title="${specialTitle}">${specialTitle}</h4></div></article>`;
    }
    const fullTitle = event.type === "reservation" ? (event.description || "Резервација") : (event.lecture_name || "Настава");
    const title = fullTitle.split(/\s*(?:\/|–|—)\s*/)[0].trim() || fullTitle;
    const fullDetail = event.type === "reservation"
        ? (event.owner_name || event.username || "Заузето")
        : (event.teacher || (event.groups || []).join(", "));
    const detail = fullDetail;
    const compactDetail = compactTeacherName(fullDetail);
    const safeDetail = escapeHtml(detail || "Заузето");
    const safeCompactDetail = escapeHtml(compactDetail || "Заузето");
    const safeFullDetail = escapeHtml(fullDetail || "Заузето");
    const eventClass = event.type === "reservation" ? " room-reservation" : "";
    return `<article class="room-card room-busy${eventClass}"><div class="room-card-top"><span class="room-name">${escapeHtml(room.name)}</span><span class="room-badge">ЗАУЗЕТА</span></div><div class="room-title"><h4>${escapeHtml(title)}</h4></div><p data-full-detail="${safeFullDetail}" data-compact-detail="${safeCompactDetail}" title="${safeFullDetail}">${safeDetail}</p></article>`;
}

function setupBuildings() {
    const priorities = new Map();
    for (const room of rooms) {
        const name = buildingName(room);
        const priority = room.building_priority ?? 999;
        if (!priorities.has(name) || priority < priorities.get(name)) priorities.set(name, priority);
    }
    buildings = [...new Set(rooms.map(buildingName))].sort((a, b) => {
        const priorityDifference = (priorities.get(a) ?? 999) - (priorities.get(b) ?? 999);
        return priorityDifference || a.localeCompare(b, "sr");
    });
    for (const name of buildings) {
        const option = document.createElement("option"); option.value = name; option.textContent = name; buildingSelect.appendChild(option);
    }
    if (requestedBuilding && buildings.includes(requestedBuilding)) buildingSelect.value = requestedBuilding;
    rotationIndex = Math.max(0, buildings.indexOf(getSelectedBuilding()));
    buildingSelect.addEventListener("change", () => { rotationIndex = Math.max(0, buildings.indexOf(getSelectedBuilding())); restartRotation(); render(); });
}

function restartRotation() {
    clearInterval(rotationTimer);
    if (buildingSelect.value || buildings.length < 2) return;
    rotationTimer = setInterval(() => { rotationIndex = (rotationIndex + 1) % buildings.length; render(); }, 10000);
}

async function refresh() {
    try {
        const today = localDate();
        const buildingParam = requestedBuilding ? `&building=${encodeURIComponent(requestedBuilding)}` : "";
        const [roomData, occupancyData] = await Promise.all([rooms.length ? Promise.resolve(rooms) : getJson("/rooms"), getJson(`/occupancy?date=${today}${buildingParam}`)]);
        rooms = roomData; occupancy = occupancyData;
        if (!buildings.length) { setupBuildings(); restartRotation(); }
        render();
    } catch (error) {
        state.textContent = "Подаци тренутно нису доступни. Покушајте поново за неколико секунди.";
        console.error("Live occupancy refresh failed", error);
    }
}

function scheduleHourlyRefresh() {
    clearTimeout(hourlyRefreshTimer);
    const now = new Date();
    const nextHour = new Date(now);
    nextHour.setHours(now.getHours() + 1, 0, 0, 1000);
    hourlyRefreshTimer = setTimeout(async () => {
        await refresh();
        scheduleHourlyRefresh();
    }, Math.max(1000, nextHour.getTime() - now.getTime()));
}

updateClock();
setFullscreenState(fullscreenLayoutRequested);
setupFullScheduleQr();
window.addEventListener("resize", () => {
    fitRoomCardHeight();
    fitRoomTitles();
    fitFullscreenPosition();
    alignFullScheduleQr();
});
if (window.ResizeObserver) new ResizeObserver(alignFullScheduleQr).observe(buildingView);
fullscreenToggle.addEventListener("click", () => toggleFullscreen().catch((error) => console.error("Fullscreen failed", error)));
document.addEventListener("fullscreenchange", () => setFullscreenState(Boolean(document.fullscreenElement) || fullscreenLayoutRequested));
setInterval(updateClock, 30000);
scheduleHourlyRefresh();
refresh();
