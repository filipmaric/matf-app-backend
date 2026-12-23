/* Copyright (c) 2026 Filip Marić. See LICENCE. */
import { API } from './api.js';
import { CellRenderers, attachDragSensor } from './cellRenderers.js';
import { createMouseIntervalSelector } from './calendarInteraction.js';
import { AuthManager, initializeSiteHeader } from './siteHeader.js';
import { formatDateDDMMYYYY } from './util.js';

function formatLocalDate(date) {
    return [
        date.getFullYear(),
        String(date.getMonth() + 1).padStart(2, "0"),
        String(date.getDate()).padStart(2, "0"),
    ].join("-");
}

const ServerClock = {
    offsetMs: 0,

    sync(serverNowMs) {
        const value = Number(serverNowMs);
        if (Number.isFinite(value)) this.offsetMs = value - Date.now();
    },

    now() {
        return new Date(Date.now() + this.offsetMs);
    },
};

////////////////////////////////////////////////////////////////////////////////
// Session data and login/logout UI elements
////////////////////////////////////////////////////////////////////////////////
// Authentication and shared header rendering live in siteHeader.js.
////////////////////////////////////////////////////////////////////////////////
// Reservation table view
////////////////////////////////////////////////////////////////////////////////
const TableManager = {
    container: null,
    rooms: {},

    init(container, rooms) {
        this.container = container;
        this.rooms = rooms;
    },


    getDayName(n) {
        const weekDays = [
            "понедељак",
            "уторак",
            "среда",
            "четвртак",
            "петак",
            "субота",
            "недеља",
        ];
	return weekDays[n];
    },

    getDayLabel(data) {
        return ["teaching", "makeup"].includes(data.kind)
            ? ("распоред часова: " + this.getDayName(data.week_day))
            : (data.kind === "exam" ? "испитни дан" : data.kind === "colloquium" ? "дан за колоквијуме" : "ненаставни дан");
    },

    getWeekDay(date) {
	return (new Date(date).getDay() + 6) % 7;
    },

    renderHeader(data) {
        // .date, this.getDayLabel(data)
        const h2 = document.createElement("h2");
        h2.textContent = `Заузеће сала на дан ${this.getDayName(this.getWeekDay(data.date))}, ${formatDateDDMMYYYY(data.date)}`;
	if (!["teaching", "makeup"].includes(data.kind) || data.week_day != this.getWeekDay(data.date))
	    h2.textContent += ` (${this.getDayLabel(data)})`;
        this.container.appendChild(h2);
    },


    render(data) {
        this.container.innerHTML = "";
        const roomsByLocation = this.groupRoomsByLocation(this.rooms);
        this.renderHeader(data);

        for (const [location, locationRooms] of Object.entries(roomsByLocation)) {
            const h3 = document.createElement("h3");
            h3.classList.add("occupancy-location-title");
            h3.textContent = location;
            this.container.appendChild(h3);
            this.container.appendChild(this.createTable(locationRooms, data));
        }

        this.updateCurrentTimeIndicators(data.date);
    },

    updateCurrentTimeIndicators(date) {
        const now = ServerClock.now();
        const today = formatLocalDate(now);
        const currentMinutes = now.getHours() * 60 + now.getMinutes();
        const startMinutes = 8 * 60;
        const endMinutes = 21 * 60;
        const visible = date === today && currentMinutes >= startMinutes && currentMinutes < endMinutes;

        this.container.querySelectorAll(".current-time-indicator").forEach((indicator) => {
            indicator.hidden = !visible;
        });

        if (!visible) return;

        const progress = (currentMinutes - startMinutes) / (endMinutes - startMinutes);
        this.container.querySelectorAll(".occupancy-table-wrap").forEach((wrapper) => {
            const table = wrapper.querySelector(".occupancy-table");
            const firstRow = table?.tBodies[0]?.rows[0];
            const indicator = wrapper.querySelector(".current-time-indicator");
            if (!table || !firstRow || !indicator) return;

            const rows = Array.from(table.tBodies[0].rows);
            const rowPosition = Math.min(rows.length - 1, Math.floor(progress * rows.length));
            const offset = rows.slice(0, rowPosition)
                .reduce((sum, row) => sum + row.offsetHeight, 0);
            const rowProgress = progress * rows.length - rowPosition;
            indicator.style.top = `${table.offsetTop + table.tHead.offsetHeight + offset + (rows[rowPosition].offsetHeight * rowProgress)}px`;
        });
    },

    createTable(locationRooms, data) {
        const wrapper = document.createElement("div");
        wrapper.classList.add("occupancy-table-wrap");

        const table = document.createElement("table");
        table.classList.add("occupancy-table");
        table.appendChild(this.createTableHeader(locationRooms));

        const tbody = document.createElement("tbody");
        const prevCells = {};

	const START_HOUR = 8, END_HOUR = 21;
        for (let hour = START_HOUR; hour < END_HOUR; hour++) {
            const tr = document.createElement("tr");
            const thTime = document.createElement("th");
            thTime.classList.add('time');
            thTime.textContent = `${hour}:00 - ${hour + 1}:00`;
            tr.appendChild(thTime);

            Object.keys(locationRooms).forEach(k => {
                const room = locationRooms[k];
                const td = this.createTd(room.id, hour, data, prevCells);
                if (td) tr.appendChild(td);
            });
            tbody.appendChild(tr);
        }
        table.appendChild(tbody);

        const indicator = document.createElement("div");
        indicator.classList.add("current-time-indicator");
        indicator.hidden = true;
        indicator.setAttribute("aria-hidden", "true");

        wrapper.append(table, indicator);
        return wrapper;
    },

    createTableHeader(rooms) {
        const thead = document.createElement("thead");
        const headerRow = document.createElement("tr");
        const th = document.createElement("th");
        th.textContent = "Време/Сала";
        headerRow.appendChild(th);

        Object.keys(rooms).forEach(k => {
            const room = rooms[k];
            const thRoom = document.createElement("th");
            const name = room.name;
            thRoom.textContent = name;
            headerRow.appendChild(thRoom);
        });
        thead.appendChild(headerRow);
        return thead;
    },

    createTd(room_id, hour, data, prevCells) {
        const roomItems = data.rooms[room_id] || [];
        // A regular scheduled class is the primary display when it overlaps
        // a custom reservation. The reservation remains available through
        // the conflict indicator/details on the displayed class.
        const cellData = roomItems
            .filter(item => item.start <= hour && hour < item.end)
            .sort((a, b) => {
                const regularClassPriority = (item) =>
                    item.type === 'weekly' ? 0 : 1;
                const displayPriority = (item) =>
                    item.type === 'special' ? 0 : regularClassPriority(item);
                return displayPriority(a) - displayPriority(b) || a.start - b.start;
            })[0];

        let contentKey = '';
	if (!cellData) {
	    // If it is empty, the key is still unique for that cell
	    contentKey = `empty-${room_id}-${hour}`;
	} else if (cellData.type === 'weekly') {
	    // For weekly entries, use the full object (or e.g. weekly_session_id)
	    contentKey = JSON.stringify(cellData);
	} else if (cellData.type === 'special') {
	    // Consecutive hours of one special weekly entry must be merged.
	    contentKey = JSON.stringify(cellData);
	} else {
	    // FOR RESERVATIONS: take only what makes them "the same" in a sequence
	    contentKey = `res-${cellData.username}-${cellData.description}`;
	}

        const prev = prevCells[room_id];
        if (prev && prev.key === contentKey) {
            prev.td.rowSpan++;
            if (['weekly', 'special'].includes(cellData?.type) && cellData.canceled) {
                attachDragSensor(prev.td, { room_id, sensorContainer: prev.sensorContainer }, hour);
            }
            return null;
        }

        const td = document.createElement("td");
        td.dataset.room_id = room_id;
        td.dataset.hour = hour;
        const ctx = {
            user: AuthManager.username,
            isAdmin: AuthManager.isAdmin,
            room_id: room_id,
            room: this.rooms[room_id]?.name || room_id,
            sensorContainer: null,
            onOpenAttendance: (kind, eventId, date) => {
                const basePath = window.APP_CONFIG?.BASE_PATH || "";
                window.location.href = `${basePath}/attendance/${kind}/${eventId}/${date}`;
            },
            onOpenAttendanceList: (kind, eventId, date) => {
                const basePath = window.APP_CONFIG?.BASE_PATH || "";
                const params = new URLSearchParams({
                    attendance_kind: kind,
                    attendance_id: String(eventId),
                    attendance_date: date,
                });
                window.location.href = `${basePath}/my_reservations?${params.toString()}`;
            },
            onDelete: async (id) => {
                try {
                    await API.deleteReservation(id);
                    App.refresh(); // global refresh of the entire view
                } catch (err) {
                    alert(err.data?.error || err.message || "Операција није успела.");
                }
            },
            onToggleWeekly: async (id, date) => {
                try {
                    await API.toggleWeekly(id, date);
                    App.refresh(); // global refresh of the entire view
                } catch (err) {
                    alert(err.data?.error || err.message || "Операција није успела.");
                }
            },
            onToggleSpecial: async (id, date) => {
                try {
                    await API.toggleSpecialWeekly(id, date);
                    App.refresh(); // global refresh of the entire view
                } catch (err) {
                    alert(err.data?.error || err.message || "Операција није успела.");
                }
            }
        };

        const render = CellRenderers[cellData?.type || 'empty'] || CellRenderers.empty;
        render(cellData, data.date, hour, td, ctx);

        prevCells[room_id] = { td, key: contentKey, sensorContainer: ctx.sensorContainer };
        return td;
    },

    groupRoomsByLocation(rooms) {
        const locations = {};
        Object.entries(rooms).forEach(([id, room]) => {
            if (room.type === "teacher_office") return;
            const loc = room.location || "Непозната локација";
            if (!locations[loc]) locations[loc] = {};
            locations[loc][id] = room;
        });
        return locations;
    }
};

////////////////////////////////////////////////////////////////////////////////
// Actions for reserving a room with the mouse
////////////////////////////////////////////////////////////////////////////////
const DragAndDropManager = {
    container: null,
    rooms: {},
    selector: null,

    init(container, rooms) {
        this.container = container;
        this.rooms = rooms;
        this.selector = createMouseIntervalSelector({
            container,
            cellSelector: ".empty-slot",
            selectedClass: "selected",
            getGroupKey: (cell) => cell.dataset.room_id,
            canStart: () => {
                const date = document.getElementById("date-input")?.value || "";
                return !this.isPastDate(date);
            },
            onPreview: (selection) => this.updateDragTail(selection),
            onSelection: (selection) => this.handleSelection(selection),
        });
    },

    setupHandlers() {
        // The shared selector uses delegated handlers, so it survives table
        // rerenders and does not need to be attached to individual cells.
    },

    isPastDate(date) {
        const today = new Date();
        const todayValue = [
            today.getFullYear(),
            String(today.getMonth() + 1).padStart(2, "0"),
            String(today.getDate()).padStart(2, "0"),
        ].join("-");
        return date < todayValue;
    },

    updateDragTail(selection) {
        this.container.querySelectorAll(".empty-slot.drag-tail").forEach(el => {
            el.classList.remove("drag-tail");
        });

        const date = document.getElementById("date-input")?.value || "";
        if (this.isPastDate(date)) return;

        const cells = selection?.cells || [];
        if (!cells.length) return;

        const bottomMost = cells.reduce((best, slot) => {
            return Number(slot.dataset.hour) > Number(best.dataset.hour) ? slot : best;
        });
        if (bottomMost) bottomMost.classList.add("drag-tail");
    },

    async handleSelection(selection) {
        selection.cells.forEach((cell) => cell.classList.remove("selected"));
        this.container.querySelectorAll(".empty-slot.drag-tail").forEach(el => {
            el.classList.remove("drag-tail");
        });

        if (!selection.cells.length) return;

        const date = document.getElementById("date-input")?.value || "";
        if (this.isPastDate(date)) {
            alert("Резервације није могуће правити за прошле датуме.");
            return;
        }

        const roomId = parseInt(selection.groupKey);
        const hours = selection.cells.map(slot => parseInt(slot.dataset.hour)).sort((a, b) => a - b);
        const start = hours[0];
        const end = hours[hours.length - 1] + 1;

	const roomName = this.rooms.find(r => r.id === roomId)?.name || roomId;
        const description = prompt(`Опис за термин у сали ${roomName} (${start}:00-${end}:00):`);
        if (!description) return;

        let username = AuthManager.isAdmin ? prompt("Власник резервације:") : "";

        try {
            await API.reserve({
                date: document.getElementById("date-input").value,
                room_id: roomId,
                start_slot: start,
                end_slot: end,
                description,
                ...(username && { username })
            });
            App.refresh();
        } catch (err) { alert(err.data?.error || 'Операција није успела.'); }
    }
};


const App = {
    refreshTimer: null,
    currentTimeTimer: null,

    async init() {
	// Initialize the shared header and refresh the timetable after auth changes.
        await initializeSiteHeader({
            onLogin: () => this.refresh(),
            onLogout: () => this.refresh(),
        });

	// Set today's date
        const dateInput = document.getElementById("date-input");
        const serverTime = await API.getServerTime();
        ServerClock.sync(serverTime.now_ms);
        const params = new URLSearchParams(window.location.search);
        const date = params.get('date');
        if (/^\d{4}-\d{2}-\d{2}$/.test(date)) {
            dateInput.value = date;
           console.log(date);
        } if (!dateInput.value) dateInput.value = formatLocalDate(ServerClock.now());

        // Load rooms
        const rooms = await API.getRooms();

	// Initialize managers
        TableManager.init(document.getElementById("occupancy"), rooms);
        DragAndDropManager.init(document.getElementById("occupancy"), rooms);

	// Wire up UI events
        this.setupEvents();

        // Refresh the table view
        this.refresh();
        // Periodically refresh the view so the QR button appears/disappears
        // when a class enters the allowed time window.
        this.refreshTimer = setInterval(() => {
            this.refresh().catch((err) => console.error("Auto-refresh error:", err));
        }, 5 * 60 * 1000);
        this.currentTimeTimer = setInterval(() => {
            TableManager.updateCurrentTimeIndicators(document.getElementById("date-input").value);
        }, 60 * 1000);
    },

    // Load and display data for the selected date
    async refresh() {
	// Date for which the data is displayed
        const date = document.getElementById("date-input").value;
	// Load the data and display it
        const data = await API.getOccupancy(date);
        ServerClock.sync(data.server_now_ms);
        TableManager.render(data);
        this.scrollToRequestedSlot();
	// If the user is logged in, enable reservations with drag & drop
        if (AuthManager.isLoggedIn()) DragAndDropManager.setupHandlers();
    },

    scrollToRequestedSlot() {
        const params = new URLSearchParams(window.location.search);
        const roomId = params.get('room_id');
        const hour = params.get('hour');
        if (!roomId || !hour) {
            return;
        }

        const selector = `td[data-room_id="${roomId}"][data-hour="${hour}"]`;
        const target = document.querySelector(selector);
        if (!target) {
            return;
        }

        target.classList.add('slot-highlight');
        target.scrollIntoView({ block: 'center', inline: 'nearest', behavior: 'smooth' });
    },

    // Wire up UI events
    setupEvents() {
	// Date controls
        document.getElementById("date-prev").onclick = () => this.changeDate(-1);
        document.getElementById("date-next").onclick = () => this.changeDate(1);
        document.getElementById("date-input").onchange = () => this.refresh();
        window.addEventListener("resize", () => {
            TableManager.updateCurrentTimeIndicators(document.getElementById("date-input").value);
        });

    },

    // Move the date by the given number of days, positive or negative
    changeDate(days) {
        const input = document.getElementById("date-input");
        const [year, month, day] = input.value.split("-").map(Number);
        const d = new Date(year, month - 1, day);
        d.setDate(d.getDate() + days);
        input.value = formatLocalDate(d);
        this.refresh();
    }
};

document.addEventListener("DOMContentLoaded", () => App.init());
