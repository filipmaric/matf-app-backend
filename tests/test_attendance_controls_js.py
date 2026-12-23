# Copyright (c) 2026 Filip Marić. See LICENCE.

from pathlib import Path


CELL_RENDERERS = (
    Path(__file__).resolve().parents[1]
    / "static"
    / "js"
    / "cellRenderers.js"
)
MAIN_SCRIPT = (
    Path(__file__).resolve().parents[1]
    / "static"
    / "js"
    / "main.js"
)
MY_RESERVATIONS_SCRIPT = (
    Path(__file__).resolve().parents[1]
    / "static"
    / "js"
    / "myReservations.js"
)


def test_attendance_button_remains_for_events_with_registered_students():
    source = CELL_RENDERERS.read_text(encoding="utf-8")

    assert "appendAttendanceBtn(" in source
    assert "attendance-qr-icon" in source
    assert "Погледај пријављене студенте" in source


def test_main_weekly_qr_uses_server_flag_when_client_clock_is_shifted():
    source = CELL_RENDERERS.read_text(encoding="utf-8")

    assert "cellData.attendance_open !== false" in source
    assert '"weekly"' in source
    assert "new Date(" not in source


def test_main_personal_reservation_qr_uses_server_flag_when_client_clock_is_shifted():
    source = CELL_RENDERERS.read_text(encoding="utf-8")

    assert "cellData.attendance_open !== false" in source
    assert '"reservation"' in source
    assert "new Date(" not in source


def test_my_reservations_qr_buttons_use_server_flags_when_client_clock_is_shifted():
    source = MY_RESERVATIONS_SCRIPT.read_text(encoding="utf-8")

    assert "reservation.attendance_open !== true" in source
    assert "session.attendance_open_today !== true" in source
    assert "data.server_now_ms" in source
    assert "new Date(" not in source


def test_joined_two_hour_weekly_cell_keeps_qr_button_for_second_hour():
    source = MAIN_SCRIPT.read_text(encoding="utf-8")

    assert "if (prev && prev.key === contentKey)" in source
    assert "prev.td.rowSpan++" in source
    assert "cellData.attendance_open !== false" in CELL_RENDERERS.read_text(encoding="utf-8")
    assert source.index("prev.td.rowSpan++") < source.index("render(cellData, data.date, hour, td, ctx)")


def test_occupancy_conflicts_are_visually_marked():
    source = (
        Path(__file__).resolve().parents[1]
        / "static"
        / "js"
        / "cellRenderers.js"
    ).read_text(encoding="utf-8")
    css_source = (
        Path(__file__).resolve().parents[1]
        / "static"
        / "css"
        / "base.css"
    ).read_text(encoding="utf-8")

    assert "occupancy-conflict" in source
    assert "occupancy-conflict-indicator" in source
    assert "table.occupancy-table td.occupancy-conflict" in css_source


def test_regular_class_has_display_priority_over_custom_reservation():
    source = MAIN_SCRIPT.read_text(encoding="utf-8")

    assert "filter(item => item.start <= hour && hour < item.end)" in source
    assert "item.type === 'weekly' ? 0 : 1" in source


def test_conflict_details_merge_adjacent_parts_of_same_reservation():
    source = CELL_RENDERERS.read_text(encoding="utf-8")

    assert "function mergeConflictDetails(details)" in source
    assert "detail.description === previous.description" in source
    assert "detail.username === previous.username" in source
    assert "previous.end === detail.start" in source


def test_admin_can_open_weekly_attendance_roster():
    source = CELL_RENDERERS.read_text(encoding="utf-8")
    teacher_source = (
        Path(__file__).resolve().parents[1]
        / "static"
        / "js"
        / "attendanceTeacher.js"
    ).read_text(encoding="utf-8")
    assert "allowAdmin = false" in source
    assert "allowAdmin && ctx.isAdmin" in source
    assert "function appendAttendanceBtn" in source
    assert "attendanceCount > 0" in source
    assert '"weekly",\n            cellData.weekly_session_id,' in source
    assert "const historyView = Boolean(data.can_view && !data.attendance_open);" in teacher_source
    assert "renderRoster(" in teacher_source
    assert '"reservation",\n            cellData.id,' in source


def test_expired_attendance_links_to_my_reservations():
    source = MAIN_SCRIPT.read_text(encoding="utf-8")

    assert "onOpenAttendanceList" in source
    assert "attendance_kind: kind" in source
    assert "attendance_id: String(eventId)" in source
    assert "attendance_date: date" in source
    assert "${basePath}/my_reservations?${params.toString()}" in source


def test_main_page_shows_admin_attendance_navigation_for_admins():
    source = MAIN_SCRIPT.read_text(encoding="utf-8")
    header_source = (
        Path(__file__).resolve().parents[1]
        / "static"
        / "js"
        / "siteHeader.js"
    ).read_text(encoding="utf-8")

    assert "initializeSiteHeader" in source
    assert "onLogin: () => this.refresh()" in source
    assert "adminAttendance" in header_source
    assert "adminMenu" in header_source
    assert "admin-menu-wrap" in header_source
    assert "isAdmin ? 'block' : 'none'" in header_source


def test_shared_header_bootstrap_derives_application_prefix():
    source = (
        Path(__file__).resolve().parents[1]
        / "static"
        / "js"
        / "siteHeaderBootstrap.js"
    ).read_text(encoding="utf-8")

    assert "new URL(import.meta.url).pathname" in source
    assert "window.APP_CONFIG" in source
    assert "modulePath.slice(0, markerIndex)" in source


def test_teacher_attendance_polling_only_runs_for_active_sessions():
    source = (
        Path(__file__).resolve().parents[1]
        / "static"
        / "js"
        / "attendanceTeacher.js"
    ).read_text(encoding="utf-8")

    assert "function startAttendancePolling(root)" in source
    assert "if (!data.attendance_session_active)" in source
    assert "stopAttendancePolling();" in source
    assert "startAttendancePolling(root);" in source


def test_teacher_added_students_use_teacher_source_label():
    attendance_source = (
        Path(__file__).resolve().parents[1] / "attendance.py"
    ).read_text(encoding="utf-8")
    teacher_source = (
        Path(__file__).resolve().parents[1]
        / "static"
        / "js"
        / "attendanceTeacher.js"
    ).read_text(encoding="utf-8")
    reservations_source = (
        Path(__file__).resolve().parents[1]
        / "static"
        / "js"
        / "myReservations.js"
    ).read_text(encoding="utf-8")

    assert "registration_source='teacher'" in attendance_source
    assert "source === 'android' || source === 'teacher'" in teacher_source
    assert "['android', 'teacher'].includes(rawSource)" in reservations_source


def test_attendance_option_panels_share_a_wrapping_layout():
    teacher_source = (
        Path(__file__).resolve().parents[1]
        / "static"
        / "js"
        / "attendanceTeacher.js"
    ).read_text(encoding="utf-8")
    css_source = (
        Path(__file__).resolve().parents[1]
        / "static"
        / "css"
        / "base.css"
    ).read_text(encoding="utf-8")

    assert teacher_source.count('attendance-option-panel') == 3
    assert ".attendance-option-panel" in css_source
    assert "flex-direction: column" in css_source
    assert "overflow-wrap: anywhere" in css_source


def test_teacher_roster_has_a_csv_export_control():
    source = (
        Path(__file__).resolve().parents[1]
        / "static"
        / "js"
        / "attendanceTeacher.js"
    ).read_text(encoding="utf-8")
    css_source = (
        Path(__file__).resolve().parents[1]
        / "static"
        / "css"
        / "base.css"
    ).read_text(encoding="utf-8")

    assert "function attendanceRosterCsv(students)" in source
    assert "downloadTextFile('prijavljeni-studenti.csv'" in source
    assert "csvLink.textContent = 'CSV'" in source
    assert "csvLink.disabled = !students.length" in source
    assert ".attendance-csv-link" in css_source
