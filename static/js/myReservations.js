/* Copyright (c) 2026 Filip Marić. See LICENCE. */
import { API } from './api.js';
import { buildCsvContent, downloadTextFile, formatDateDDMMYYYY } from './util.js';

const DAY_NAMES = [
    'понедељак',
    'уторак',
    'среда',
    'четвртак',
    'петак',
    'субота',
    'недеља',
];

let attendanceRefreshTimer = null;
let attendanceRefreshAtMs = null;
let attendanceRefreshInProgress = false;
let serverClockOffsetMs = 0;

function syncServerClock(serverNowMs) {
    const value = Number(serverNowMs);
    if (Number.isFinite(value)) serverClockOffsetMs = value - Date.now();
}

function serverNowMs() {
    return Date.now() + serverClockOffsetMs;
}

function formatCourseType(type) {
    const normalized = String(type || '').toLowerCase();
    const labels = {
        p: 'предавања',
        v: 'вежбе',
        k: 'колоквијум',
    };
    return labels[normalized] || type || '';
}

function formatHourRange(start, end) {
    const pad = (value) => String(value).padStart(2, '0');
    return `${pad(start)}:00 - ${pad(end)}:00`;
}

function buildMainTimetableUrl(date, roomId = null, hour = null) {
    const basePath = window.APP_CONFIG?.BASE_PATH || '';
    const params = new URLSearchParams({ date });
    if (roomId !== null && roomId !== undefined && hour !== null && hour !== undefined) {
        params.set('room_id', String(roomId));
        params.set('hour', String(hour));
    }
    return `${basePath}/?${params.toString()}`;
}

function buildAttendanceUrl(kind, eventId, date) {
    const basePath = window.APP_CONFIG?.BASE_PATH || '';
    return `${basePath}/attendance/${kind}/${eventId}/${date}`;
}

function createAttendanceButton(kind, eventId, date, title = 'QR код за присуство') {
    if (!date) return null;
    const link = document.createElement('a');
    link.href = buildAttendanceUrl(kind, eventId, date);
    link.className = 'attendance-btn';
    link.title = title;
    link.setAttribute('aria-label', 'Отвори QR код за присуство');
    link.innerHTML = `
        <svg class="attendance-qr-icon" viewBox="0 0 21 21" aria-hidden="true" focusable="false">
            <path d="M1 1h7v7H1zM3 3v3h3V3zM13 1h7v7h-7zM15 3v3h3v-3zM1 13h7v7H1zM3 15v3h3v-3zM11 11h3v3h-3zM16 11h2v2h-2zM14 15h3v2h-3zM18 15h2v5h-2zM11 17h2v3h-2zM15 18h2v2h-2zM9 9h2v2H9zM11 15h2v2h-2zM9 13h2v2H9z" />
        </svg>
    `;
    return link;
}

function createReservationAttendanceButton(reservation) {
    if (reservation.attendance_open !== true) return null;
    return createAttendanceButton('reservation', reservation.id, reservation.date);
}

function createWeeklyAttendanceButton(session) {
    if (session.attendance_open_today !== true) return null;
    return createAttendanceButton('weekly', session.weekly_session_id, session.attendance_date);
}

function appendAttendanceButtonToCell(cell, button) {
    if (!button) return;
    const content = document.createElement('span');
    content.className = 'reservation-cell-content';
    content.textContent = cell.textContent;
    cell.textContent = '';
    cell.classList.add('reservation-attendance-cell');
    cell.append(content, button);
}

function scheduleAttendanceRefresh(data, selectedSemesterId) {
    if (attendanceRefreshTimer !== null) {
        clearTimeout(attendanceRefreshTimer);
        attendanceRefreshTimer = null;
    }
    const refreshTimes = (data.courses || [])
        .flatMap((course) => course.sessions || [])
        .map((session) => Number(session.attendance_refresh_at_ms))
        .filter((value) => Number.isFinite(value) && value > serverNowMs());
    attendanceRefreshAtMs = refreshTimes.length ? Math.min(...refreshTimes) : null;
    if (attendanceRefreshAtMs === null) return;

    const delay = Math.max(0, attendanceRefreshAtMs - serverNowMs());
    attendanceRefreshTimer = setTimeout(() => {
        attendanceRefreshTimer = null;
        refreshAttendanceIfNeeded(selectedSemesterId);
    }, delay);
}

function refreshAttendanceOnResume() {
    refreshAttendanceIfNeeded();
}

async function refreshAttendanceIfNeeded(selectedSemesterId = null) {
    if (
        attendanceRefreshInProgress
        || attendanceRefreshAtMs === null
        || serverNowMs() < attendanceRefreshAtMs
    ) return;
    attendanceRefreshInProgress = true;
    const select = document.getElementById('semester-select');
    try {
        await loadReservations(selectedSemesterId || select?.value || null);
    } finally {
        attendanceRefreshInProgress = false;
    }
}

function getAttendanceFocus() {
    const params = new URLSearchParams(window.location.search);
    const kind = params.get('attendance_kind');
    const eventId = Number(params.get('attendance_id'));
    const date = params.get('attendance_date');
    if (!['reservation', 'weekly'].includes(kind) || !Number.isInteger(eventId) || !date) {
        return null;
    }
    return { kind, eventId, date };
}

function isAttendanceFocus(focus, kind, eventId, date) {
    return focus?.kind === kind
        && focus.eventId === Number(eventId)
        && (!focus.date || focus.date === date);
}

function formatSemesterLabel(semester) {
    return `${semester.display_name} (${formatDateDDMMYYYY(semester.start_date)} - ${formatDateDDMMYYYY(semester.end_date)})`;
}

function clearNode(node) {
    node.textContent = '';
}

function buildAttendanceSummaryCsv(summaryEntries) {
    const rows = [
        ['Име и презиме', 'Индекс', 'Број присустава', 'Извор', 'IP адреса'],
        ...summaryEntries.map((entry) => [
            entry.student_name || 'Непознато',
            entry.student_index || '',
            entry.count,
            entry.registration_source || '',
            entry.client_ip || '',
        ]),
    ];
    return buildCsvContent(rows);
}

function createAttendanceDownloadButton(date, students) {
    const link = document.createElement('a');
    link.href = '#';
    link.className = 'attendance-csv-link';
    link.textContent = 'CSV';
    link.title = 'Извези списак у CSV';
    link.setAttribute('aria-label', 'Извези списак пријављених студената у CSV');
    link.addEventListener('click', (event) => {
        event.preventDefault();
        const csv = buildAttendanceSummaryCsv(
            students.map((student) => ({
                student_name: student.student_name,
                student_index: student.student_index,
                count: 1,
                registration_source: student.registration_source || '',
                client_ip: student.client_ip || '',
            })),
        );
        const safeDate = String(date).replace(/[^0-9]+/g, '_').replace(/^_+|_+$/g, '') || 'datum';
        downloadTextFile(`prisustvo_${safeDate}.csv`, csv);
    });
    return link;
}

function renderEmptyMessage(container, message) {
    clearNode(container);
    const p = document.createElement('p');
    p.textContent = message;
    container.appendChild(p);
}

function createAttendanceDeleteButton(student, context) {
    if (!context || !student.attendance_record_id) {
        return null;
    }

    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'attendance-delete-btn';
    button.textContent = '×';
    button.title = 'Обриши пријаву студента';
    button.setAttribute('aria-label', `Обриши пријаву студента ${student.student_label || 'Непознато'}`);
    button.addEventListener('click', async () => {
        if (!window.confirm(`Обрисати пријаву студента ${student.student_label || 'Непознато'}?`)) {
            return;
        }
        button.disabled = true;
        try {
            await API.deleteAttendanceRecord(
                context.kind,
                context.eventId,
                context.eventDate,
                student.attendance_record_id,
            );
            await context.onDeleted(student);
        } catch (error) {
            window.alert(error.data?.error || 'Грешка при брисању пријаве студента.');
            button.disabled = false;
        }
    });
    return button;
}

function createAttendanceListItem(student, context = null) {
    const li = document.createElement('li');
    const label = document.createElement('span');
    label.textContent = student.student_label || 'Непознато';
    li.appendChild(label);

    const source = document.createElement('span');
    const rawSource = String(student.registration_source || '').toLowerCase();
    const normalizedSource = ['android', 'teacher'].includes(rawSource) ? rawSource : 'web';
    source.className = `attendance-source-badge attendance-source-${normalizedSource}`;
    source.textContent = normalizedSource;
    li.appendChild(source);

    const deleteButton = createAttendanceDeleteButton(student, context);
    if (deleteButton) {
        li.appendChild(deleteButton);
    }
    return li;
}

function createAttendanceAddStudentForm(context, onAdded) {
    const form = document.createElement('form');
    form.className = 'attendance-add-student-form';

    const label = document.createElement('label');
    label.textContent = 'Накнадно додај студента';
    form.appendChild(label);

    const controls = document.createElement('div');
    controls.className = 'attendance-add-student-controls';

    const input = document.createElement('input');
    input.type = 'text';
    input.name = 'username';
    input.placeholder = 'Корисничко име (нпр. mr20123)';
    input.autocomplete = 'off';
    input.required = true;

    const button = document.createElement('button');
    button.type = 'submit';
    button.textContent = 'Додај';
    controls.append(input, button);
    form.appendChild(controls);

    form.addEventListener('submit', async (event) => {
        event.preventDefault();
        button.disabled = true;
        try {
            const result = await API.addAttendanceStudent(
                context.kind,
                context.eventId,
                context.eventDate,
                input.value.trim(),
            );
            input.value = '';
            await onAdded(result.student);
        } catch (error) {
            window.alert(error.data?.error || 'Грешка при додавању студента.');
        } finally {
            button.disabled = false;
        }
    });

    return form;
}

function ensureAttendanceDialog() {
    let dialog = document.getElementById('attendance-dialog');
    if (dialog) {
        return dialog;
    }

    dialog = document.createElement('dialog');
    dialog.id = 'attendance-dialog';
    dialog.className = 'attendance-dialog';

    const header = document.createElement('div');
    header.className = 'attendance-dialog-header';

    const titleWrap = document.createElement('div');
    titleWrap.className = 'attendance-dialog-title-wrap';

    const title = document.createElement('h3');
    title.id = 'attendance-dialog-title';
    titleWrap.appendChild(title);

    const subtitle = document.createElement('p');
    subtitle.id = 'attendance-dialog-subtitle';
    subtitle.className = 'attendance-dialog-subtitle';
    titleWrap.appendChild(subtitle);

    header.appendChild(titleWrap);

    const actions = document.createElement('div');
    actions.className = 'attendance-dialog-actions';

    const closeButton = document.createElement('button');
    closeButton.type = 'button';
    closeButton.className = 'attendance-dialog-close';
    closeButton.textContent = '×';
    closeButton.setAttribute('aria-label', 'Затвори');
    closeButton.title = 'Затвори';
    closeButton.addEventListener('click', () => dialog.close());
    actions.appendChild(closeButton);

    header.appendChild(actions);

    const body = document.createElement('div');
    body.id = 'attendance-dialog-body';
    body.className = 'attendance-dialog-body';

    const content = document.createElement('div');
    content.id = 'attendance-dialog-content';
    body.appendChild(content);

    const downloadButton = document.createElement('a');
    downloadButton.href = '#';
    downloadButton.className = 'attendance-csv-link attendance-dialog-download';
    downloadButton.textContent = 'CSV';
    downloadButton.title = 'Извези списак у CSV';
    downloadButton.setAttribute('aria-label', 'Извези списак студената у CSV');
    downloadButton.hidden = true;
    body.appendChild(downloadButton);

    dialog.appendChild(header);
    dialog.appendChild(body);
    document.body.appendChild(dialog);
    return dialog;
}

function openAttendanceDialog(date, students) {
    const dialog = ensureAttendanceDialog();
    const title = dialog.querySelector('#attendance-dialog-title');
    const subtitle = dialog.querySelector('#attendance-dialog-subtitle');
    const body = dialog.querySelector('#attendance-dialog-content');
    const downloadButton = dialog.querySelector('.attendance-dialog-download');

    title.textContent = `Присутност за ${formatDateDDMMYYYY(date)}`;
    subtitle.textContent = '';
    downloadButton.hidden = students.length === 0;
    downloadButton.style.display = students.length ? 'block' : 'none';
    if (students.length > 0) {
        downloadButton.onclick = (event) => {
            event.preventDefault();
            const csv = buildAttendanceSummaryCsv(
                    students.map((student) => ({
                        student_name: student.student_name,
                        student_index: student.student_index,
                        count: 1,
                        registration_source: student.registration_source || '',
                        client_ip: student.client_ip || '',
                    }))
                );
            const safeDate = String(date).replace(/[^0-9]+/g, '_').replace(/^_+|_+$/g, '') || 'datum';
            downloadTextFile(`prisustvo_${safeDate}.csv`, csv);
        };
    } else {
        downloadButton.onclick = null;
    }
    clearNode(body);

    if (!students.length) {
        const p = document.createElement('p');
        p.textContent = 'Нема пријављених студената.';
        body.appendChild(p);
    } else {
        const list = document.createElement('ol');
        students.forEach((student) => {
            list.appendChild(createAttendanceListItem(student));
        });
        body.appendChild(list);
    }

    if (typeof dialog.showModal === 'function') {
        dialog.showModal();
    } else {
        dialog.setAttribute('open', 'open');
    }
}

function openAttendanceSummaryDialog(courseLabel, sessionLabel, summaryEntries) {
    const dialog = ensureAttendanceDialog();
    const title = dialog.querySelector('#attendance-dialog-title');
    const subtitle = dialog.querySelector('#attendance-dialog-subtitle');
    const body = dialog.querySelector('#attendance-dialog-content');
    const downloadButton = dialog.querySelector('.attendance-dialog-download');

    title.textContent = 'Сажетак присуства';
    subtitle.textContent = `${courseLabel} - ${sessionLabel}`;
    downloadButton.hidden = summaryEntries.length === 0;
    downloadButton.style.display = summaryEntries.length ? 'block' : 'none';
    if (summaryEntries.length > 0) {
        downloadButton.onclick = (event) => {
            event.preventDefault();
            const csv = buildAttendanceSummaryCsv(summaryEntries);
            const safeCourse = courseLabel.replace(/[^\p{L}\p{N}]+/gu, '_').replace(/^_+|_+$/g, '') || 'kurs';
            const safeSession = sessionLabel.replace(/[^\p{L}\p{N}]+/gu, '_').replace(/^_+|_+$/g, '') || 'termin';
            downloadTextFile(`sazetak_prisustva_${safeCourse}_${safeSession}.csv`, csv);
        };
    } else {
        downloadButton.onclick = null;
    }
    clearNode(body);

    if (!summaryEntries.length) {
        const p = document.createElement('p');
        p.textContent = 'Нема студената који су присуствовали бар једном термину.';
        body.appendChild(p);
    } else {
        const table = document.createElement('table');
        const thead = document.createElement('thead');
        const headerRow = document.createElement('tr');
        ['Име и презиме', 'Индекс', 'Број присустава'].forEach((label) => {
            const th = document.createElement('th');
            th.textContent = label;
            headerRow.appendChild(th);
        });
        thead.appendChild(headerRow);
        table.appendChild(thead);

        const tbody = document.createElement('tbody');
        summaryEntries.forEach((entry) => {
            const tr = document.createElement('tr');
            [
                entry.student_name || 'Непознато',
                entry.student_index || '',
                entry.count,
            ].forEach((value) => {
                const td = document.createElement('td');
                td.textContent = String(value);
                tr.appendChild(td);
            });
            tbody.appendChild(tr);
        });
        table.appendChild(tbody);
        body.appendChild(table);
    }

    if (typeof dialog.showModal === 'function') {
        dialog.showModal();
    } else {
        dialog.setAttribute('open', 'open');
    }
}

function renderPersonalReservations(container, reservations) {
    if (!reservations.length) {
        renderEmptyMessage(container, 'Нема личних резервација у изабраном семестру.');
        return;
    }

    const table = document.createElement('table');
    const thead = document.createElement('thead');
    const headerRow = document.createElement('tr');
    ['Датум', 'Сала', 'Време', 'Опис'].forEach((label) => {
        const th = document.createElement('th');
        th.textContent = label;
        headerRow.appendChild(th);
    });
    thead.appendChild(headerRow);
    table.appendChild(thead);

    const tbody = document.createElement('tbody');
    reservations.forEach((reservation) => {
        const tr = document.createElement('tr');
        const timetableUrl = buildMainTimetableUrl(
            reservation.date,
            reservation.room_id,
            reservation.start_slot,
        );
        tr.className = 'reservation-link-row';
        tr.tabIndex = 0;
        tr.setAttribute('role', 'link');
        tr.setAttribute('aria-label', 'Отвори резервацију у распореду');
        const openTimetable = () => {
            window.location.href = timetableUrl;
        };
        tr.addEventListener('click', (event) => {
            if (event.target.closest('a, button')) return;
            openTimetable();
        });
        tr.addEventListener('keydown', (event) => {
            if (event.key !== 'Enter' && event.key !== ' ') return;
            event.preventDefault();
            openTimetable();
        });

        const cells = [
            {
                value: formatDateDDMMYYYY(reservation.date),
                href: timetableUrl,
                className: 'reservation-date-link',
            },
            reservation.room_name,
            formatHourRange(reservation.start_slot, reservation.end_slot),
            reservation.description || '',
        ];

        cells.forEach((value, index) => {
            const td = document.createElement('td');
            if (index === 0) {
                const link = document.createElement('a');
                link.href = value.href;
                link.className = value.className || '';
                link.textContent = value.value;
                td.appendChild(link);
            } else {
                td.textContent = value;
            }
            tr.appendChild(td);
        });

        const attendanceButton = createReservationAttendanceButton(reservation);
        appendAttendanceButtonToCell(tr.lastElementChild, attendanceButton);

        tbody.appendChild(tr);
    });
    table.appendChild(tbody);

    clearNode(container);
    container.appendChild(table);
}

async function renderPersonalAttendanceSummary(container, reservations) {
    const summary = document.createElement('section');
    summary.className = 'attendance-summary';

    const list = document.createElement('ul');
    list.className = 'attendance-summary-list';

    const entries = await Promise.all(reservations.map(async (reservation) => {
        const data = await API.getAttendanceRoster('reservation', reservation.id, reservation.date);
        return {
            reservation,
            students: data.students || [],
        };
    }));

    entries.forEach((entry) => {
        const item = document.createElement('li');
        item.className = 'attendance-summary-item';

        const dateLabel = document.createElement('span');
        dateLabel.className = 'attendance-summary-date';
        const dateLink = document.createElement('a');
        dateLink.href = buildMainTimetableUrl(entry.reservation.date, entry.reservation.room_id, entry.reservation.start_slot);
        dateLink.className = 'attendance-date-link';
        dateLink.textContent = formatDateDDMMYYYY(entry.reservation.date);
        dateLabel.appendChild(dateLink);
        item.appendChild(dateLabel);

        const roomLabel = document.createElement('span');
        roomLabel.className = 'attendance-summary-room';
        roomLabel.textContent = entry.reservation.room_name;
        item.appendChild(roomLabel);

        const countLabel = document.createElement('span');
        countLabel.className = 'attendance-summary-count';
        countLabel.textContent = `${entry.students.length} присутних`;
        item.appendChild(countLabel);

        const button = document.createElement('button');
        button.type = 'button';
        button.className = 'attendance-summary-btn';
        button.textContent = 'Погледај све';
        button.addEventListener('click', () => openAttendanceDialog(entry.reservation.date, entry.students));
        item.appendChild(button);

        list.appendChild(item);
    });

    summary.appendChild(list);
    return summary;
}

async function renderPersonalAttendanceByTerm(reservations, focus = null) {
    const summary = document.createElement('section');
    summary.className = 'attendance-summary';

    const list = document.createElement('div');
    list.className = 'attendance-summary-list';
    summary.appendChild(list);

    const entries = reservations.map((reservation) => {
        const details = document.createElement('details');
        details.className = 'attendance-collapsible attendance-summary-details';
        const detailsSummary = document.createElement('summary');
        const label = document.createElement('span');
        label.textContent = formatDateDDMMYYYY(reservation.date)
            + ' · ' + reservation.room_name;
        detailsSummary.appendChild(label);

        const count = document.createElement('span');
        count.className = 'attendance-summary-count';
        count.textContent = '(' + reservation.attendance_count + ' присутних)';
        detailsSummary.appendChild(count);
        details.appendChild(detailsSummary);

        const content = document.createElement('div');
        details.appendChild(content);

        let loaded = false;
        details.addEventListener('toggle', async () => {
            if (!details.open || loaded) return;
            loaded = true;
            content.textContent = 'Учитавање присуства...';
            try {
                const data = await API.getAttendanceRoster(
                    'reservation',
                    reservation.id,
                    reservation.date,
                );
                clearNode(content);
                let students = data.students || [];
                const renderStudents = () => {
                    clearNode(content);
                    content.appendChild(createAttendanceAddStudentForm(
                        {
                            kind: 'reservation',
                            eventId: reservation.id,
                            eventDate: reservation.date,
                        },
                        async (student) => {
                            students = [...students, student];
                            count.textContent = `(${students.length} присутних)`;
                            renderStudents();
                        },
                    ));
                    if (!students.length) {
                        const empty = document.createElement('p');
                        empty.textContent = 'Нема регистрованих студената.';
                        content.appendChild(empty);
                        return;
                    }

                    const studentsList = document.createElement('ul');
                    studentsList.className = 'attendance-summary-list';
                    students.forEach((student) => {
                        studentsList.appendChild(createAttendanceListItem(student, {
                            kind: 'reservation',
                            eventId: reservation.id,
                            eventDate: reservation.date,
                            onDeleted: async (deletedStudent) => {
                                students = students.filter(
                                    (item) => item.attendance_record_id !== deletedStudent.attendance_record_id,
                                );
                                count.textContent = `(${students.length} присутних)`;
                                renderStudents();
                            },
                        }));
                    });
                    content.appendChild(studentsList);
                    content.appendChild(createAttendanceDownloadButton(reservation.date, students));
                };
                renderStudents();
            } catch (error) {
                loaded = false;
                content.textContent = error.data?.error || 'Грешка при учитавању присуства.';
            }
        });

        if (isAttendanceFocus(focus, 'reservation', reservation.id, reservation.date)) {
            details.open = true;
        }

        return { details, count, reservation };
    });

    entries.forEach((entry) => list.appendChild(entry.details));
    return summary;
}

function createLazyAttendanceTerm(kind, eventId, date, roomId, startSlot, studentCount, focus = null) {
    const details = document.createElement('details');
    details.className = 'attendance-collapsible attendance-summary-details';
    const summary = document.createElement('summary');
    const label = document.createElement('span');
    label.textContent = formatDateDDMMYYYY(date);
    summary.appendChild(label);

    const count = document.createElement('span');
    count.className = 'attendance-summary-count';
    count.textContent = '(' + studentCount + ' присутних)';
    summary.appendChild(count);
    details.appendChild(summary);

    const content = document.createElement('div');
    details.appendChild(content);

    let loaded = false;
    details.addEventListener('toggle', async () => {
        if (!details.open || loaded) return;
        loaded = true;
        content.textContent = 'Учитавање присуства...';
        try {
            const data = await API.getAttendanceRoster(kind, eventId, date);
            let students = data.students || [];
            const renderStudents = () => {
                clearNode(content);
                content.appendChild(createAttendanceAddStudentForm(
                    { kind, eventId, eventDate: date },
                    async (student) => {
                        students = [...students, student];
                        count.textContent = `(${students.length} присутних)`;
                        renderStudents();
                    },
                ));
                if (!students.length) {
                    const empty = document.createElement('p');
                    empty.textContent = 'Нема регистрованих студената.';
                    content.appendChild(empty);
                    return;
                }

                const studentsList = document.createElement('ul');
                studentsList.className = 'attendance-summary-list';
                students.forEach((student) => {
                    studentsList.appendChild(createAttendanceListItem(student, {
                        kind,
                        eventId,
                        eventDate: date,
                        onDeleted: async (deletedStudent) => {
                            students = students.filter(
                                (item) => item.attendance_record_id !== deletedStudent.attendance_record_id,
                            );
                            count.textContent = `(${students.length} присутних)`;
                            renderStudents();
                        },
                    }));
                });
                content.appendChild(studentsList);
                content.appendChild(createAttendanceDownloadButton(date, students));
            };
            renderStudents();
        } catch (error) {
            loaded = false;
                content.textContent = error.data?.error || 'Грешка при учитавању присуства.';
        }
    });
    if (isAttendanceFocus(focus, kind, eventId, date)) {
        details.open = true;
    }
    return details;
}

function renderCourseAttendance(course, focus = null) {
    const container = document.createElement('div');
    const courseLabel = course.course_name;

    course.sessions.forEach((session) => {
        const block = document.createElement('section');
        block.className = 'attendance-session-block';

        const sessionLabel = [
            DAY_NAMES[session.day_of_week] || '',
            formatHourRange(session.start_slot, session.end_slot),
            session.room_name,
            formatCourseType(session.course_type),
        ].filter(Boolean).join(' · ');

        const heading = document.createElement('h4');
        heading.textContent = sessionLabel;
        block.appendChild(heading);

        const summaryLink = document.createElement('a');
        summaryLink.href = '#';
        summaryLink.className = 'attendance-summary-btn';
        summaryLink.textContent = 'Сажетак присуства';
        summaryLink.addEventListener('click', async (event) => {
            event.preventDefault();
            if (summaryLink.dataset.loading) return;
            summaryLink.dataset.loading = 'true';
            try {
                const data = await API.getAttendanceSummary(
                    'weekly',
                    session.weekly_session_id,
                    session.instances || [],
                );
                openAttendanceSummaryDialog(
                    courseLabel,
                    sessionLabel,
                    data.students || [],
                );
            } finally {
                delete summaryLink.dataset.loading;
            }
        });
        block.appendChild(summaryLink);

        const list = document.createElement('div');
        list.className = 'attendance-summary-list';
        (session.instances || []).forEach((date) => {
            list.appendChild(createLazyAttendanceTerm(
                'weekly',
                session.weekly_session_id,
                date,
                session.room_id,
                session.start_slot,
                (session.attendance_counts || {})[date] || 0,
                focus,
            ));
        });
        block.appendChild(list);
        container.appendChild(block);
    });
    return container;
}

function renderCourseOverview(container, courses, semesterId, focus = null) {
    clearNode(container);
    if (!courses.length) {
        renderEmptyMessage(container, 'Нема предмета у изабраном семестру.');
        return;
    }

    courses.forEach((course) => {
        const card = document.createElement('article');
        card.className = 'course-card';

        const title = document.createElement('h3');
        title.textContent = course.course_name;
        card.appendChild(title);

        const table = document.createElement('table');
        const headerRow = document.createElement('tr');
        ['Дан', 'Сала', 'Време', 'Тип', 'Наставник', 'Групе'].forEach((label) => {
            const th = document.createElement('th');
            th.textContent = label;
            headerRow.appendChild(th);
        });
        const thead = document.createElement('thead');
        thead.appendChild(headerRow);
        table.appendChild(thead);

        const tbody = document.createElement('tbody');
        course.sessions.forEach((session) => {
            const row = document.createElement('tr');
            [
                DAY_NAMES[session.day_of_week] || '',
                session.room_name,
                formatHourRange(session.start_slot, session.end_slot),
                formatCourseType(session.course_type),
                session.teacher_name,
                session.groups.length ? session.groups.join(', ') : '',
            ].forEach((value) => {
                const cell = document.createElement('td');
                cell.textContent = value;
                row.appendChild(cell);
            });
            const attendanceButton = createWeeklyAttendanceButton(session);
            appendAttendanceButtonToCell(row.lastElementChild, attendanceButton);
            tbody.appendChild(row);
        });
        table.appendChild(tbody);
        card.appendChild(table);

        const attendanceLoader = createLazyAttendanceLoader('Присутност по термину', async () => {
            const data = await API.getMyCourseAttendance(semesterId, course.course_id);
            const detailedCourse = (data.courses || []).find(
                (item) => item.course_id === course.course_id,
            );
            return renderCourseAttendance(detailedCourse || course, focus);
        });
        if (focus?.kind === 'weekly' && course.sessions.some(
            (session) => Number(session.weekly_session_id) === focus.eventId,
        )) {
            attendanceLoader.open = true;
        }
        card.appendChild(attendanceLoader);
        container.appendChild(card);
    });
}

async function renderCourseSessions(container, courses) {
    if (!courses.length) {
        renderEmptyMessage(container, 'Нема предмета у изабраном семестру.');
        return;
    }

    clearNode(container);

    for (const course of courses) {
        const card = document.createElement('article');
        card.className = 'course-card';

        const title = document.createElement('h3');
        title.textContent = course.course_name;
        card.appendChild(title);

        const table = document.createElement('table');
        const thead = document.createElement('thead');
        const headerRow = document.createElement('tr');
        ['Дан', 'Сала', 'Време', 'Тип', 'Наставник', 'Групе'].forEach((label) => {
            const th = document.createElement('th');
            th.textContent = label;
            headerRow.appendChild(th);
        });
        thead.appendChild(headerRow);
        table.appendChild(thead);

        const tbody = document.createElement('tbody');
        course.sessions.forEach((session) => {
            const tr = document.createElement('tr');
            const cells = [
                DAY_NAMES[session.day_of_week] || '',
                session.room_name,
                formatHourRange(session.start_slot, session.end_slot),
                formatCourseType(session.course_type),
                session.teacher_name,
                session.groups.length ? session.groups.join(', ') : '',
            ];

            cells.forEach((value) => {
                const td = document.createElement('td');
                td.textContent = value;
                tr.appendChild(td);
            });

            tbody.appendChild(tr);
        });

        table.appendChild(tbody);
        card.appendChild(table);

        const details = document.createElement('details');
        details.className = 'attendance-collapsible attendance-summary';

        const summaryTitle = document.createElement('summary');
        details.appendChild(summaryTitle);

        const courseLabel = course.course_name;

        const sessionBlocks = course.sessions.map((session) => {
            const block = document.createElement('section');
            block.className = 'attendance-session-block';

            const heading = document.createElement('h4');
            const sessionLabel = [
                DAY_NAMES[session.day_of_week] || '',
                formatHourRange(session.start_slot, session.end_slot),
                session.room_name,
                formatCourseType(session.course_type),
            ].filter(Boolean).join(' · ');
            heading.textContent = sessionLabel;
            block.appendChild(heading);

            const instances = session.instances || [];
            let attendanceLoading = null;

            const actions = document.createElement('div');
            actions.className = 'attendance-session-actions';

            const summaryButton = document.createElement('button');
            summaryButton.type = 'button';
            summaryButton.className = 'attendance-summary-btn';
            summaryButton.textContent = 'Сажетак присуства';
            summaryButton.addEventListener('click', async () => {
                if (!attendanceLoading) {
                    attendanceLoading = API.getAttendanceSummary(
                        'weekly',
                        session.weekly_session_id,
                        instances,
                    ).then((data) => data.students || []);
                }
                summaryButton.disabled = true;
                try {
                    const summaryEntries = await attendanceLoading;
                    openAttendanceSummaryDialog(courseLabel, sessionLabel, summaryEntries);
                } finally {
                    summaryButton.disabled = false;
                }
            });
            actions.appendChild(summaryButton);
            block.appendChild(actions);

            if (!instances.length) {
                const empty = document.createElement('p');
                empty.textContent = 'Нема одржаних термина у изабраном семестру.';
                block.appendChild(empty);
                return block;
            }

            const list = document.createElement('ul');
            list.className = 'attendance-summary-list';
            block.appendChild(list);

            instances.forEach((date) => {
                const item = document.createElement('li');
                item.className = 'attendance-summary-item';
                item.appendChild(createLazyAttendanceTerm(
                    'weekly',
                    session.weekly_session_id,
                    date,
                    session.room_id,
                    session.start_slot,
                    (session.attendance_counts || {})[date] || 0,
                ));
                list.appendChild(item);
            });

            return block;
        });

        if (!sessionBlocks.length) {
            const empty = document.createElement('p');
            empty.textContent = 'Нема одржаних термина у изабраном семестру.';
            details.appendChild(empty);
        } else {
            sessionBlocks.forEach((block) => details.appendChild(block));
        }

        details.querySelector('summary').textContent = 'Присутност по термину';
        card.appendChild(details);
        container.appendChild(card);
    }
}

function createLazyAttendanceLoader(label, loadContent) {
    const shell = document.createElement('details');
    shell.className = 'attendance-collapsible attendance-summary';

    const summary = document.createElement('summary');
    summary.textContent = label;
    shell.appendChild(summary);

    const content = document.createElement('div');
    shell.appendChild(content);

    let loaded = false;
    shell.addEventListener('toggle', async () => {
        if (!shell.open || loaded) return;
        loaded = true;
        content.textContent = 'Учитавање...';
        try {
            const replacement = await loadContent();
            clearNode(content);
            content.appendChild(replacement);
        } catch (error) {
            loaded = false;
            clearNode(content);
            const errorMessage = document.createElement('span');
        errorMessage.textContent = error.data?.error || 'Грешка при учитавању података.';
            content.appendChild(errorMessage);
        }
    });
    return shell;
}

function createLazyPersonalAttendanceSummary(reservations, semesterId, focus = null) {
    const summary = createLazyAttendanceLoader('Присутност по личној резервацији', async () => {
        const data = await API.getMyReservationsAttendance(semesterId);
        const counts = new Map(
            (data.personal_reservations || []).map((item) => [
                item.id,
                item.attendance_count,
            ]),
        );
        return renderPersonalAttendanceByTerm(
            reservations.map((reservation) => ({
                ...reservation,
                attendance_count: counts.get(reservation.id) || 0,
            })),
            focus,
        );
    });
    if (focus?.kind === 'reservation' && reservations.some(
        (reservation) => Number(reservation.id) === focus.eventId,
    )) {
        summary.open = true;
    }
    return summary;
}

function createLazyCourseSessions(courses) {
    if (!courses.length) {
        const empty = document.createElement('div');
        renderEmptyMessage(empty, 'Нема предмета у изабраном семестру.');
        return empty;
    }
    return createLazyAttendanceLoader('Прикажи термине и присуство', async () => {
        const content = document.createElement('div');
        await renderCourseSessions(content, courses);
        return content;
    });
}

function populateSemesterSelect(select, semesters, selectedId) {
    clearNode(select);
    semesters.forEach((semester) => {
        const option = document.createElement('option');
        option.value = semester.id;
        option.textContent = formatSemesterLabel(semester);
        if (Number(semester.id) === Number(selectedId)) {
            option.selected = true;
        }
        select.appendChild(option);
    });
}

async function loadReservations(selectedSemesterId = null) {
    const data = await API.getMyReservations(selectedSemesterId);
    syncServerClock(data.server_now_ms);
    const attendanceFocus = getAttendanceFocus();
    const select = document.getElementById('semester-select');
    const personalContainer = document.getElementById('personal-reservations');
    const courseContainer = document.getElementById('course-reservations');

    populateSemesterSelect(
        select,
        data.semesters || [],
        data.selected_semester ? data.selected_semester.id : null,
    );

    if (data.selected_semester) {
        document.getElementById('page-message').textContent = `Преглед за семестар: ${data.selected_semester.display_name}`;
    } else {
        document.getElementById('page-message').textContent = 'Нема доступних семестара.';
    }

    renderPersonalReservations(personalContainer, data.personal_reservations || []);
    const oldPersonalSummary = document.getElementById('personal-attendance-summary');
    if (oldPersonalSummary) {
        oldPersonalSummary.remove();
    }
    if ((data.personal_reservations || []).length) {
        const summary = createLazyPersonalAttendanceSummary(
            data.personal_reservations || [],
            data.selected_semester ? data.selected_semester.id : null,
            attendanceFocus,
        );
        summary.id = 'personal-attendance-summary';
        personalContainer.parentElement.appendChild(summary);
    }
    clearNode(courseContainer);
    renderCourseOverview(
        courseContainer,
        data.courses || [],
        data.selected_semester ? data.selected_semester.id : null,
        attendanceFocus,
    );
    scheduleAttendanceRefresh(data, data.selected_semester ? data.selected_semester.id : null);
}

const App = {
    async init() {
        const me = await API.me();
        if (!me.logged_in) {
            document.getElementById('page-message').textContent = 'Морате бити пријављени да бисте видели своје резервације.';
            document.getElementById('reservations-page').style.display = 'none';
            return;
        }

        document.getElementById('reservations-page').style.display = 'block';

        const select = document.getElementById('semester-select');
        select.addEventListener('change', async () => {
            await loadReservations(select.value);
        });

        document.addEventListener('visibilitychange', refreshAttendanceOnResume);
        window.addEventListener('focus', refreshAttendanceOnResume);

        await loadReservations();
    },
};

document.addEventListener('DOMContentLoaded', () => App.init());
