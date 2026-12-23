# Copyright (c) 2026 Filip Marić. See LICENCE.
"""Rooms, working-day logic, and occupancy read endpoints."""

import datetime

from flask import Blueprint, abort, current_app, jsonify, request
from flask_login import current_user

from attendance import attendance_is_open_now
from auth import RATE_LIMITS, enforce_rate_limit
from calendar_common import is_schedule_day
from config import ATTENDANCE_VISIBILITY_LOG
from db import query_db
from room_common import TEACHER_OFFICE_ROOM_TYPE


bp = Blueprint("occupancy", __name__)


def _log_attendance_visibility(
    kind,
    event_id,
    event_date,
    owner_username,
    start_slot,
    end_slot,
    canceled,
    attendance_count,
    attendance_open,
    now,
):
    """Log attendance visibility only for events owned by the current user."""
    if (
        not ATTENDANCE_VISIBILITY_LOG
        or not current_user.is_authenticated
        or current_user.username != owner_username
    ):
        return
    icon_expected = bool(attendance_open or attendance_count > 0)
    if attendance_open:
        reason = "attendance_window_open"
    elif attendance_count > 0:
        reason = "has_attendance_records"
    elif canceled:
        reason = "canceled"
    else:
        reason = "outside_attendance_window"
    current_app.logger.info(
        "attendance_visibility user=%s ip=%s kind=%s event_id=%s date=%s "
        "start=%s end=%s canceled=%s attendance_count=%s attendance_open=%s "
        "icon_expected=%s reason=%s server_now=%s",
        current_user.username,
        request.remote_addr or "unknown",
        kind,
        event_id,
        event_date,
        start_slot,
        end_slot,
        int(bool(canceled)),
        attendance_count,
        int(bool(attendance_open)),
        int(icon_expected),
        reason,
        now.isoformat(timespec="seconds"),
    )


def server_now_ms():
    """Return the current server time as an epoch timestamp in milliseconds."""
    return int(datetime.datetime.now().astimezone().timestamp() * 1000)


# Room list and occupancy helpers.


@bp.route("/rooms")
def list_rooms():
    """Return the rooms list, optionally filtered by room type."""
    limited = enforce_rate_limit("rooms", *RATE_LIMITS["rooms"])
    if limited is not None:
        return limited

    query = """
        SELECT r.id, r.name, r.capacity, r.type, r.building_name AS location,
               r.priority, r.floor_wing, r.display_order,
               bl.priority AS building_priority
        FROM rooms r
        LEFT JOIN building_locations bl ON bl.building_name = r.building_name
        WHERE (r.type IS NULL OR r.type != ?)
    """
    params = [TEACHER_OFFICE_ROOM_TYPE]

    room_type = request.args.get("type")
    if room_type:
        query += " AND type = ?"
        params.append(room_type)

    rows = query_db(query, tuple(params))
    rooms_list = [
        {
            "id": row["id"],
            "name": row["name"],
            "capacity": row["capacity"],
            "type": row["type"],
            "location": row["location"],
            "priority": row["priority"],
            "floor_wing": row["floor_wing"],
            "display_order": row["display_order"],
            "building_priority": row["building_priority"],
        }
        for row in rows
    ]

    return jsonify(rooms_list)


@bp.route("/server-time")
def server_time():
    """Return the server clock used by browser-side time indicators."""
    return jsonify({"now_ms": server_now_ms()})


def iso_to_weekday(date_str):
    """Convert an ISO date string to a Monday-based weekday number."""
    dt = datetime.datetime.strptime(date_str, "%Y-%m-%d").date()
    return dt.weekday()


def check_day(date):
    """Look up the calendar row for a date and derive its working-day status."""
    ad = query_db("SELECT kind, week_day FROM days WHERE date = ?", (date,), one=True)
    if ad:
        kind = ad["kind"]
        week_day = ad["week_day"]
    else:
        kind = "non_working"
        week_day = -1

    if week_day == -1:
        dow = iso_to_weekday(date)
    else:
        dow = week_day

    return (kind, week_day, dow)


def _attendance_count_for_event(kind, event_id, event_date):
    """Count attendance rows for one event occurrence."""
    row = query_db(
        """
        SELECT COUNT(*) AS count
        FROM attendance_records
        WHERE event_kind = ?
          AND event_id = ?
          AND event_date = ?
        """,
        (kind, event_id, event_date),
        one=True,
    )
    return int(row["count"]) if row else 0


def _can_cancel_reservation_on_date(date_str, attendance_count=0, now=None):
    """Return True when a reservation is current/future and has no attendance."""
    try:
        date = datetime.datetime.strptime(date_str, "%Y-%m-%d").date()
    except ValueError:
        return False

    now = now or datetime.datetime.now()
    return date >= now.date() and attendance_count == 0


# Read endpoints.


@bp.route("/occupancy")
def occupancy():
    """Return the merged room occupancy for a single date and, optionally, building."""
    limited = enforce_rate_limit("occupancy", *RATE_LIMITS["occupancy"])
    if limited is not None:
        return limited

    date = request.args.get("date")
    if not date:
        abort(400, "Параметар датума је обавезан и мора бити у формату ГГГГ-ММ-ДД.")
    try:
        datetime.datetime.strptime(date, "%Y-%m-%d").date()
    except ValueError:
        abort(400, "Неисправан формат датума. Очекивани формат је ГГГГ-ММ-ДД.")

    building = request.args.get("building", "").strip() or None
    kind, week_day, dow = check_day(date)
    now = datetime.datetime.now()
    result = {}

    if is_schedule_day(kind):
        weekly_query = """
        SELECT ws.id AS ws_id,
               ws.room_id,
               r.name AS room,
               ws.start_slot,
               ws.end_slot,
               c.id AS course_id,
               c.name AS course_name,
               cs.type AS course_type,
               t.name AS teacher,
               t.username AS teacher_username,
               GROUP_CONCAT(g.name, ',') AS groups,
               CASE WHEN wxc.id IS NULL THEN 0 ELSE 1 END AS is_canceled
        FROM weekly_sessions ws
        JOIN course_sessions cs ON cs.id = ws.session_id
        JOIN courses c ON c.id = cs.course_id
        JOIN teachers t ON t.id = cs.teacher_id
        JOIN semesters s ON s.id = cs.semester_id
        JOIN rooms r ON r.id = ws.room_id
        LEFT JOIN session_groups sg ON sg.session_id = cs.id
        LEFT JOIN groups g ON g.id = sg.group_id
        LEFT JOIN weekly_cancellations wxc
               ON wxc.weekly_session_id = ws.id
              AND wxc.date = ?
        WHERE ws.day_of_week = ?
          AND ? BETWEEN s.start_date AND s.end_date
        """
        weekly_params = [date, dow, date]
        if building is not None:
            weekly_query += " AND r.building_name = ?"
            weekly_params.append(building)
        weekly_params.append(TEACHER_OFFICE_ROOM_TYPE)
        weekly_query += """
          AND (r.type IS NULL OR r.type != ?)
        GROUP BY ws.id,
          ws.room_id,
          r.name,
          ws.start_slot,
          ws.end_slot,
          c.id,
          c.name,
          cs.type,
          t.name,
          t.username;
         """
        for row in query_db(weekly_query, tuple(weekly_params)):
            if bool(row["is_canceled"]):
                overlap = query_db(
                    """
                    SELECT 1
                    FROM reservations
                    WHERE room_id = ?
                      AND date = ?
                      AND (start_slot < ? AND ? < end_slot)
                    """,
                    (row["room_id"], date, row["end_slot"], row["start_slot"]),
                    one=True,
                )
                if overlap:
                    continue

            room_id = str(row["room_id"])
            attendance_count = _attendance_count_for_event(
                "weekly", row["ws_id"], date
            )
            attendance_open = attendance_is_open_now(
                {
                    "event_date": date,
                    "start_slot": row["start_slot"],
                    "end_slot": row["end_slot"],
                },
                now=now,
            ) and not bool(row["is_canceled"])
            _log_attendance_visibility(
                "weekly",
                row["ws_id"],
                date,
                row["teacher_username"],
                row["start_slot"],
                row["end_slot"],
                row["is_canceled"],
                attendance_count,
                attendance_open,
                now,
            )
            attendance_open = attendance_is_open_now(
                {
                    "event_date": date,
                    "start_slot": row["start_slot"],
                    "end_slot": row["end_slot"],
                },
                now=now,
            ) and not bool(row["is_canceled"])
            _log_attendance_visibility(
                "weekly",
                row["ws_id"],
                date,
                row["teacher_username"],
                row["start_slot"],
                row["end_slot"],
                row["is_canceled"],
                attendance_count,
                attendance_open,
                now,
            )
            result.setdefault(room_id, []).append(
                {
                    "type": "weekly",
                    "weekly_session_id": row["ws_id"],
                    "start": row["start_slot"],
                    "end": row["end_slot"],
                    "lecture_id": row["course_id"],
                    "lecture_name": row["course_name"],
                    "lecture_type": row["course_type"],
                    "teacher": row["teacher"],
                    "teacher_username": row["teacher_username"],
                    "room": row["room"],
                    "groups": row["groups"].split(",") if row["groups"] else [],
                    "canceled": bool(row["is_canceled"]),
                    "attendance_open": attendance_open,
                    "attendance_count": attendance_count,
                    "conflict": False,
                    "conflict_details": [],
                }
            )

        special_query = """
        SELECT sws.id AS special_id,
               sws.room_id,
               r.name AS room,
               sws.start_slot,
               sws.end_slot,
               i.code,
               i.description,
               i.teacher_username,
               t.name AS teacher,
               CASE WHEN swc.id IS NULL THEN 0 ELSE 1 END AS is_canceled
        FROM special_weekly_sessions sws
        JOIN special_timetable_items i ON i.id = sws.item_id
        LEFT JOIN teachers t ON t.username = i.teacher_username
        JOIN semesters s ON s.id = sws.semester_id
        JOIN rooms r ON r.id = sws.room_id
        LEFT JOIN special_weekly_cancellations swc
               ON swc.special_weekly_session_id = sws.id
              AND swc.date = ?
        WHERE sws.day_of_week = ?
          AND ? BETWEEN s.start_date AND s.end_date
          AND (r.type IS NULL OR r.type != ?)
        """
        special_params = [date, dow, date, TEACHER_OFFICE_ROOM_TYPE]
        if building is not None:
            special_query += " AND r.building_name = ?"
            special_params.append(building)
        for row in query_db(special_query, tuple(special_params)):
            if bool(row["is_canceled"]):
                overlap = query_db(
                    """
                    SELECT 1
                    FROM reservations
                    WHERE room_id = ?
                      AND date = ?
                      AND (start_slot < ? AND ? < end_slot)
                    """,
                    (row["room_id"], date, row["end_slot"], row["start_slot"]),
                    one=True,
                )
                if overlap:
                    continue

            room_id = str(row["room_id"])
            result.setdefault(room_id, []).append(
                {
                    "type": "special",
                    "special_weekly_session_id": row["special_id"],
                    "start": row["start_slot"],
                    "end": row["end_slot"],
                    "lecture_id": None,
                    "lecture_name": row["description"],
                    "lecture_type": None,
                    "special_code": row["code"],
                    "teacher": row["teacher"],
                    "teacher_username": row["teacher_username"],
                    "room": row["room"],
                    "groups": [],
                    "canceled": bool(row["is_canceled"]),
                    "attendance_open": False,
                    "attendance_count": 0,
                    "conflict": False,
                    "conflict_details": [],
                }
            )

    reservation_query = """
    SELECT reservations.id, room_id, r.name as room, start_slot, end_slot,
           description, reservations.username, t.name AS owner_name
    FROM reservations
    JOIN rooms r ON reservations.room_id = r.id
    LEFT JOIN teachers t ON t.username = reservations.username
    WHERE date = ?
    """
    reservation_params = [date]
    if building is not None:
        reservation_query += " AND r.building_name = ?"
        reservation_params.append(building)
    for row in query_db(reservation_query, tuple(reservation_params)):
        room_id = str(row["room_id"])
        attendance_count = _attendance_count_for_event("reservation", row["id"], date)
        attendance_open = attendance_is_open_now(
            {
                "reservation_date": date,
                "start_slot": row["start_slot"],
                "end_slot": row["end_slot"],
            },
            now=now,
        )
        _log_attendance_visibility(
            "reservation",
            row["id"],
            date,
            row["username"],
            row["start_slot"],
            row["end_slot"],
            False,
            attendance_count,
            attendance_open,
            now,
        )
        can_cancel = _can_cancel_reservation_on_date(
            date,
            attendance_count,
        )
        result.setdefault(room_id, []).append(
            {
                "type": "reservation",
                "id": row["id"],
                "start": row["start_slot"],
                "end": row["end_slot"],
                "description": row["description"],
                "username": row["username"],
                "owner_name": row["owner_name"] or row["username"],
                "room": row["room"],
                "attendance_open": attendance_open,
                "attendance_count": attendance_count,
                "can_cancel": can_cancel,
                "conflict": False,
                "conflict_details": [],
            }
        )

    if datetime.date.fromisoformat(date) >= datetime.date.today():
        for k, items in result.items():
            for index, item in enumerate(items):
                for other in items[index + 1:]:
                    if item.get("canceled", False) or other.get("canceled", False):
                        continue
                    if item["start"] < other["end"] and other["start"] < item["end"]:
                        item["conflict"] = True
                        other["conflict"] = True
                        item["conflict_details"].append(_conflict_details(other))
                        other["conflict_details"].append(_conflict_details(item))
            items.sort(key=lambda x: x["start"])

    return jsonify({
        "date": date,
        "kind": kind,
        "week_day": dow,
        "rooms": result,
        "server_now_ms": server_now_ms(),
    })


def _conflict_details(item):
    """Return the public event fields needed to explain an occupancy conflict."""
    if item["type"] == "weekly":
        return {
            "type": "weekly", "start": item["start"], "end": item["end"],
            "lecture_name": item["lecture_name"], "teacher": item["teacher"],
            "groups": item["groups"],
        }
    if item["type"] == "special":
        return {
            "type": "special", "start": item["start"], "end": item["end"],
            "lecture_name": item["lecture_name"], "teacher": item.get("teacher"),
            "special_code": item.get("special_code"),
        }
    return {
        "type": "reservation", "id": item["id"],
        "start": item["start"], "end": item["end"],
        "description": item["description"], "username": item["username"],
    }
