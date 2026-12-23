# Copyright (c) 2026 Filip Marić. See LICENCE.
"""Administrator view of course enrollment totals."""

from flask import Blueprint, abort, render_template, request
from flask_login import current_user, login_required

from auth import check_if_admin
from db import query_db
from semester_utils import academic_year_label


bp = Blueprint("course_enrollment_views", __name__)


def _require_admin():
    if not current_user.is_authenticated:
        abort(401)
    if not check_if_admin(current_user.username):
        abort(403)


def _available_semesters():
    rows = query_db(
        """
        SELECT id, academic_year_start, season, start_date, end_date
        FROM semesters
        WHERE academic_year_start IS NOT NULL
        ORDER BY academic_year_start DESC,
                 CASE season WHEN 'јесењи' THEN 0 ELSE 1 END,
                 id DESC
        """
    )
    return [
        {
            "id": int(row["id"]),
            "academic_year_start": int(row["academic_year_start"]),
            "academic_year": academic_year_label(int(row["academic_year_start"])),
            "season": row["season"],
            "label": f"{academic_year_label(int(row['academic_year_start']))}. {row['season']}",
        }
        for row in rows
    ]


def _selected_semester(semesters):
    if not semesters:
        return None
    requested = request.args.get("semester_id", type=int)
    if requested is not None:
        selected = next((semester for semester in semesters if semester["id"] == requested), None)
        if selected is None:
            abort(404, "Семестар није пронађен.")
        return selected
    requested_year = request.args.get("academic_year", "").strip()
    requested_season = request.args.get("season", "").strip().casefold()
    for semester in semesters:
        if requested_year in {str(semester["academic_year_start"]), semester["academic_year"]} and (
            not requested_season or requested_season in {semester["season"].casefold(), "fall" if semester["season"] == "јесењи" else "spring"}
        ):
            return semester
    return semesters[0]


def _course_enrollment_counts(semester):
    if semester is None:
        return []
    spring_row = query_db(
        """
        SELECT id
        FROM semesters
        WHERE academic_year_start = ? AND season = 'пролећни'
        LIMIT 1
        """,
        (semester["academic_year_start"],),
        one=True,
    )
    spring_id = int(spring_row["id"]) if spring_row else None
    rows = query_db(
        """
        SELECT c.code,
               c.name,
               CASE WHEN c.semester = ? THEN 'regular' ELSE 'virtual' END AS course_kind,
               COALESCE(GROUP_CONCAT(DISTINCT s.accreditation), '') AS accreditations,
               COALESCE(GROUP_CONCAT(DISTINCT s.module), '') AS modules,
               COALESCE(GROUP_CONCAT(DISTINCT s.code), '') AS subject_codes,
               COUNT(DISTINCT CASE WHEN se.is_virtual = 0 THEN se.student_username END) AS regular_count,
               COUNT(DISTINCT CASE WHEN se.is_virtual = 1 THEN se.student_username END) AS virtual_count
        FROM courses c
        LEFT JOIN course_subjects cs
          ON cs.course_code = c.code
        LEFT JOIN subjects s
          ON s.id = cs.subject_id
        LEFT JOIN student_enrollments se
          ON se.subject_id = cs.subject_id
         AND se.semester_id = ?
        WHERE c.semester = ?
           OR (
               ? IS NOT NULL
               AND c.semester = ?
               AND se.is_virtual = 1
           )
        GROUP BY c.id, c.code, c.name
        ORDER BY c.name COLLATE NOCASE, c.code COLLATE NOCASE
        """,
        # ``courses.semester`` stores the concrete semester row ID (not the
        # ordinal 1/2), just like the imported course records do.
        (semester["id"], semester["id"], semester["id"], spring_id, spring_id),
    )
    return [dict(row) for row in rows]


def _subject_enrollment_counts(semester):
    if semester is None:
        return []
    rows = query_db(
        """
        SELECT s.code,
               s.name,
               s.accreditation AS accreditations,
               s.module AS modules,
               '' AS subject_codes,
               'regular' AS course_kind,
               COUNT(DISTINCT se.student_username) AS regular_count,
               0 AS virtual_count
        FROM student_enrollments se
        JOIN subjects s ON s.id = se.subject_id
        WHERE se.semester_id = ? AND se.is_virtual = 0
        GROUP BY s.id, s.code, s.name, s.accreditation, s.module

        UNION ALL

        SELECT s.code,
               s.name,
               s.accreditation AS accreditations,
               s.module AS modules,
               '' AS subject_codes,
               'virtual' AS course_kind,
               0 AS regular_count,
               COUNT(DISTINCT se.student_username) AS virtual_count
        FROM student_enrollments se
        JOIN subjects s ON s.id = se.subject_id
        WHERE se.semester_id = ? AND se.is_virtual = 1
        GROUP BY s.id, s.code, s.name, s.accreditation, s.module
        ORDER BY name COLLATE NOCASE, code COLLATE NOCASE, course_kind
        """,
        (semester["id"], semester["id"]),
    )
    return [dict(row) for row in rows]


@bp.route("/admin/course-enrollments")
@login_required
def course_enrollments_view():
    """Show enrollment totals for every course in a selected semester."""
    _require_admin()
    semesters = _available_semesters()
    semester = _selected_semester(semesters)
    view_mode = request.args.get("view", "courses").strip().casefold()
    if view_mode not in {"courses", "subjects"}:
        abort(400, "Непознат тип приказа.")
    rows = (
        _subject_enrollment_counts(semester)
        if view_mode == "subjects"
        else _course_enrollment_counts(semester)
    )
    return render_template(
        "course_enrollments_admin.html",
        semesters=semesters,
        selected_semester=semester,
        courses=rows,
        view_mode=view_mode,
    )
