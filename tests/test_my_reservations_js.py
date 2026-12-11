# Copyright (c) 2026 Filip Marić. See LICENCE.

from pathlib import Path


SCRIPT = (
    Path(__file__).resolve().parents[1]
    / "static"
    / "js"
    / "myReservations.js"
)
API_SCRIPT = SCRIPT.with_name("api.js")


def script_text():
    return SCRIPT.read_text(encoding="utf-8")


def api_script_text():
    return API_SCRIPT.read_text(encoding="utf-8")


def function_body(source, function_name):
    marker = f"function {function_name}("
    start = source.index(marker)
    next_function = source.find("\nfunction ", start + len(marker))
    if next_function == -1:
        return source[start:]
    return source[start:next_function]


def test_reservations_page_defers_attendance_loading():
    source = script_text()
    load_reservations = function_body(source, "loadReservations")

    assert "createLazyPersonalAttendanceSummary" in load_reservations
    assert "renderCourseOverview" in load_reservations
    assert "await renderPersonalAttendanceSummary" not in load_reservations
    assert "await renderCourseSessions" not in load_reservations
    assert "getAttendanceRoster" not in load_reservations


def test_lazy_loader_requires_explicit_click_and_loads_once():
    source = script_text()
    loader = function_body(source, "createLazyAttendanceLoader")

    assert "document.createElement('details')" in loader
    assert "shell.className = 'attendance-collapsible attendance-summary'" in loader
    assert "document.createElement('summary')" in loader
    assert "shell.addEventListener('toggle'" in loader
    assert "if (!shell.open || loaded) return" in loader
    assert "loaded = true" in loader
    assert "await loadContent()" in loader
    assert "content.textContent = 'Учитавање...'" in loader


def test_attendance_dialog_uses_icon_only_close_button():
    source = script_text()
    assert "closeButton.textContent = '×';" in source
    assert "closeButton.setAttribute('aria-label', 'Затвори');" in source
    assert "content.id = 'attendance-dialog-content';" in source
    assert "body.appendChild(downloadButton);" in source
    assert "dialog.querySelector('#attendance-dialog-content')" in source
    assert "const downloadButton = document.createElement('a');" in source
    assert "downloadButton.href = '#';" in source
    assert "downloadButton.style.display = summaryEntries.length ? 'block' : 'none';" in source


def test_personal_attendance_loads_counts_before_term_details():
    source = script_text()
    lazy_personal_loader = function_body(source, "createLazyPersonalAttendanceSummary")
    personal_loader = function_body(source, "renderPersonalAttendanceByTerm")

    assert "API.getMyReservationsAttendance(semesterId)" in lazy_personal_loader
    assert "attendance_count: counts.get(reservation.id) || 0" in lazy_personal_loader
    assert "reservation.date" in personal_loader
    assert "reservation.attendance_count" in personal_loader
    assert "' · '" in personal_loader
    assert "'(' + reservation.attendance_count" in personal_loader
    assert "summary=1" not in personal_loader
    assert "API.getAttendanceRoster" in personal_loader
    assert "if (!details.open || loaded) return" in personal_loader
    assert "createAttendanceListItem(student, {" in personal_loader
    assert "createAttendanceAddStudentForm" in personal_loader
    assert "kind: 'reservation'" in personal_loader


def test_personal_reservation_rows_open_the_timetable():
    source = script_text()
    personal_renderer = function_body(source, "renderPersonalReservations")

    assert "tr.className = 'reservation-link-row'" in personal_renderer
    assert "tr.addEventListener('click'" in personal_renderer
    assert "tr.addEventListener('keydown'" in personal_renderer
    assert "event.key !== 'Enter' && event.key !== ' '" in personal_renderer
    assert "window.location.href = timetableUrl" in personal_renderer


def test_personal_reservation_rows_show_qr_button_during_attendance_window():
    source = script_text()
    personal_renderer = function_body(source, "renderPersonalReservations")

    assert "createReservationAttendanceButton(reservation)" in personal_renderer
    assert "reservation.attendance_open !== true" in source
    assert "createAttendanceButton('reservation', reservation.id, reservation.date)" in source
    assert "attendance-qr-icon" in source
    assert "['Датум', 'Сала', 'Време', 'Опис', 'Присуство']" not in personal_renderer


def test_reservation_qr_button_is_shifted_to_the_right_margin():
    css = (SCRIPT.parents[1] / "css" / "base.css").read_text(encoding="utf-8")
    assert ".reservation-attendance-cell .attendance-btn" in css
    assert "transform: translateX(4px)" in css
    assert ".reservation-cell-content" in css
    assert "text-align: center" in css


def test_todays_weekly_session_shows_qr_button_only_when_server_allows_it():
    source = script_text()
    overview = function_body(source, "renderCourseOverview")

    assert "createWeeklyAttendanceButton(session)" in overview
    assert "session.attendance_open_today !== true" in source
    assert "session.attendance_date" in source
    assert "createAttendanceButton('weekly', session.weekly_session_id, session.attendance_date)" in source
    assert "appendAttendanceButtonToCell(row.lastElementChild, attendanceButton)" in overview
    assert "'Присуство'" not in overview


def test_weekly_qr_refresh_uses_one_timer_and_resumes_on_focus():
    source = script_text()
    assert "attendance_refresh_at_ms" in source
    assert "setTimeout(() =>" in source
    assert "document.addEventListener('visibilitychange', refreshAttendanceOnResume)" in source
    assert "window.addEventListener('focus', refreshAttendanceOnResume)" in source
    assert "setInterval" not in source


def test_weekly_qr_refresh_ignores_duplicate_resume_events_while_loading():
    source = script_text()
    assert "let attendanceRefreshInProgress = false;" in source
    assert "attendanceRefreshInProgress" in source
    assert "attendanceRefreshInProgress = true;" in source
    assert "attendanceRefreshInProgress = false;" in source


def test_term_attendance_can_add_a_student_after_the_term():
    source = script_text()
    term_loader = function_body(source, "createLazyAttendanceTerm")

    assert "createAttendanceAddStudentForm" in term_loader
    assert "API.addAttendanceStudent" in source
    assert "students = [...students, student]" in term_loader
    assert "Накнадно додај студента" in source


def test_course_sessions_are_loaded_by_expanding_the_lazy_section():
    source = script_text()
    course_loader = function_body(source, "createLazyCourseSessions")

    assert "Прикажи термине и присуство" in course_loader
    assert "await renderCourseSessions(content, courses)" in course_loader


def test_course_list_is_rendered_before_attendance_is_loaded():
    source = script_text()
    overview = function_body(source, "renderCourseOverview")

    assert "course.course_name" in overview
    assert "course.sessions.forEach" in overview
    assert "API.getMyCourseAttendance(semesterId, course.course_id)" in overview
    assert "createLazyAttendanceLoader('Присутност по термину'" in overview


def test_course_attendance_api_accepts_a_course_id():
    source = api_script_text()
    assert "async getMyCourseAttendance(semesterId, courseId)" in source
    assert "params.set('course_id', courseId)" in source


def test_attendance_summary_uses_one_server_aggregate_request():
    source = script_text()
    attendance = function_body(source, "renderCourseAttendance")

    assert "API.getAttendanceSummary(" in attendance
    assert "session.weekly_session_id" in attendance
    assert "session.instances || []" in attendance
    assert "Promise.all" not in attendance


def test_weekly_attendance_loads_roster_only_for_expanded_term():
    source = script_text()
    term_loader = function_body(source, "createLazyAttendanceTerm")

    assert "if (!details.open || loaded) return" in term_loader
    assert "API.getAttendanceRoster(kind, eventId, date)" in term_loader
    assert "studentCount" in term_loader


def test_attendance_focus_opens_the_requested_event_from_timetable():
    source = script_text()

    assert "attendance_kind" in source
    assert "attendance_id" in source
    assert "attendance_date" in source
    assert "function isAttendanceFocus" in source
    assert "details.open = true" in source
    assert "renderPersonalAttendanceByTerm(reservations, focus = null)" in source
    assert "renderCourseAttendance(course, focus = null)" in source


def test_attendance_rosters_allow_teachers_to_delete_a_student():
    source = script_text()

    assert "function createAttendanceDeleteButton(student, context)" in source
    assert "API.deleteAttendanceRecord(" in source
    assert "Обриши пријаву студента" in source
    assert "attendance_record_id" in source
    assert "students = students.filter" in source
    assert "count.textContent = `(${students.length} присутних)`" in source


def test_attendance_download_is_added_only_after_students_are_loaded():
    source = script_text()

    assert "function createAttendanceDownloadButton(date, students)" in source
    assert "createAttendanceDownloadButton(reservation.date, students)" in source
    assert "createAttendanceDownloadButton(date, students)" in source
    assert "attendance-csv-link attendance-dialog-download" in source
    assert "link.href = '#'" in source
    assert "event.preventDefault()" in source


def test_course_attendance_summary_uses_a_link():
    source = script_text()
    attendance = function_body(source, "renderCourseAttendance")

    assert "const summaryLink = document.createElement('a')" in attendance
    assert "summaryLink.href = '#'" in attendance
    assert "summaryLink.dataset.loading" in attendance


def test_course_attendance_keeps_scheduled_sessions_without_held_dates():
    source = script_text()
    attendance = function_body(source, "renderCourseAttendance")

    assert "course.sessions.forEach" in attendance
    assert "session.instances || []" in attendance
    assert "Нема одржаних термина у изабраном семестру." not in attendance
