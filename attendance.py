# Copyright (c) 2026 Filip Marić. See LICENCE.
"""Attendance QR, challenge, and student check-in routes."""

import datetime
import hashlib
import hmac
import math
import random
import secrets

from flask import Blueprint, abort, current_app, jsonify, make_response, redirect, render_template, request, url_for
from flask_login import current_user, login_required
from config import (
    ATTENDANCE_CHALLENGE_TTL,
    ATTENDANCE_CLASS_GRACE_MINUTES,
    ATTENDANCE_JOIN_TOKEN_TTL,
    ATTENDANCE_PREVIOUS_CHALLENGE_ROUNDS,
    ATTENDANCE_SECRET,
    ATTENDANCE_ATTEMPT_TTL,
    ATTENDANCE_JOIN_FAILURE_LOG,
    ATTENDANCE_SESSION_TTL,
    REVIEW_MODE,
)
from auth import RATE_LIMITS, check_if_admin, enforce_rate_limit, student_radius_auth
from db import (
    execute_db,
    building_locations_for_room_building_name,
    building_locations_all,
    mobile_auth_get_session_by_token,
    mobile_auth_get_user_by_id,
    query_db,
)


bp = Blueprint("attendance", __name__)


def attendance_kind_valid(kind):
    """Return True when the attendance kind is a supported event type."""
    if kind == "review":
        return REVIEW_MODE
    return kind in {"weekly", "reservation"}


def attendance_review_demo_event(now=None):
    """Return a synthetic attendance event used only for public review testing."""
    now = now or datetime.datetime.now()
    start_slot = max(0, min(22, now.hour - 1))
    end_slot = min(23, start_slot + 2)
    event_date = now.date().isoformat()
    return {
        "event_id": 0,
        "room_id": 0,
        "room_name": "Демо сала",
        "room_building_name": "Демо зграда",
        "start_slot": start_slot,
        "end_slot": end_slot,
        "day_of_week": now.isoweekday() % 7,
        "course_id": 0,
        "course_name": "Демо провера QR пријаве",
        "course_code": "DEMO",
        "course_type": "p",
        "teacher_name": "Демо наставник",
        "teacher_username": "review-demo",
        "semester_display_name": "Демо семестар",
        "groups": "demo",
        "is_canceled": 0,
        "event_date": event_date,
        "attendance_review_demo": True,
    }


# Attendance challenge code helpers.
#
# The teacher page shows one 4-digit number that changes every few seconds.
# The student page shows the same number as clickable buttons. These helpers
# build that number, build the wrong options, and check the chosen answer.
#
# A "bucket" is one fixed-length time slice. For example, if the challenge
# lasts 10 seconds, then 12:00:00 to 12:00:09 is one bucket and
# 12:00:10 to 12:00:19 is the next bucket.


def attendance_code_seed(kind, event_id, event_date, bucket, salt="code"):
    """Build a repeatable hash seed for the current challenge round."""
    payload = f"{kind}:{event_id}:{event_date}:{bucket}:{salt}".encode("utf-8")
    digest = hmac.new(ATTENDANCE_SECRET.encode("utf-8"), payload, hashlib.sha256).digest()
    return int.from_bytes(digest[:4], "big")


def attendance_code_for_bucket(kind, event_id, event_date, bucket):
    """Return the correct 4-digit challenge code for a given time bucket."""
    return 1000 + (attendance_code_seed(kind, event_id, event_date, bucket, "answer") % 9000)


def attendance_options_for_bucket(kind, event_id, event_date, bucket):
    """Return the multiple-choice answers for the current challenge bucket."""
    options = []
    seen = set()
    base = attendance_code_for_bucket(kind, event_id, event_date, bucket)

    seed = attendance_code_seed(kind, event_id, event_date, bucket, "options")
    rng = random.Random(seed)

    while len(options) < 4:
        if not options:
            candidate = base
        else:
            candidate = 1000 + rng.randrange(9000)
        if candidate in seen:
            continue
        seen.add(candidate)
        options.append(candidate)

    rng.shuffle(options)
    return options


def attendance_challenge_for_time(kind, event_id, event_date, now=None):
    """Build the current challenge payload for the teacher and student pages."""
    now = now or datetime.datetime.now()
    bucket = int(now.timestamp() // ATTENDANCE_CHALLENGE_TTL)
    options = attendance_options_for_bucket(kind, event_id, event_date, bucket)
    return {
        "bucket": bucket,
        "current_code": attendance_code_for_bucket(kind, event_id, event_date, bucket),
        "options": options,
        "expires_in": ATTENDANCE_CHALLENGE_TTL - (int(now.timestamp()) % ATTENDANCE_CHALLENGE_TTL),
    }


def attendance_code_is_valid(kind, event_id, event_date, code, now=None):
    """Accept the current challenge bucket plus a small number of previous buckets."""
    now = now or datetime.datetime.now()
    current_bucket = int(now.timestamp() // ATTENDANCE_CHALLENGE_TTL)
    for offset in range(ATTENDANCE_PREVIOUS_CHALLENGE_ROUNDS + 1):
        bucket = current_bucket - offset
        if code == attendance_code_for_bucket(kind, event_id, event_date, bucket):
            return True
    return False


# Attendance event lookup and access control helpers.
#
# These functions load the lecture/reservation that the attendance page refers
# to and verify whether the current logged-in user may view the teacher-side
# attendance list.


def attendance_event_row(kind, event_id, event_date):
    """Load the lecture or reservation associated with an attendance page."""
    if kind == "review":
        row = attendance_review_demo_event()
        row["event_id"] = event_id
        row["event_date"] = event_date
        return row

    if kind == "weekly":
        row = query_db(
            """
            SELECT ws.id AS event_id,
                   ws.room_id,
                   r.name AS room_name,
                   r.building_name AS room_building_name,
                   ws.start_slot,
                   ws.end_slot,
                   ws.day_of_week,
                   c.id AS course_id,
                   c.name AS course_name,
                   c.code AS course_code,
                   cs.type AS course_type,
                   t.name AS teacher_name,
                   t.username AS teacher_username,
                   s.academic_year_start AS semester_academic_year_start,
                   s.season AS semester_season,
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
            WHERE ws.id = ?
              AND ? BETWEEN s.start_date AND s.end_date
            GROUP BY ws.id,
                     ws.room_id,
                     r.name,
                     r.building_name,
                     ws.start_slot,
                     ws.end_slot,
                     ws.day_of_week,
                     c.id,
                     c.name,
                     c.code,
                     cs.type,
                     t.name,
                     t.username,
                     s.academic_year_start,
                     s.season,
                     wxc.id
            """,
            (event_date, event_id, event_date),
            one=True,
        )
        data = dict(row) if row else None
        if data:
            if data.get("semester_academic_year_start") is not None and data.get("semester_season"):
                data["semester_display_name"] = (
                    f"{int(data['semester_academic_year_start'])}/"
                    f"{(int(data['semester_academic_year_start']) + 1) % 100:02d}. "
                    f"{data['semester_season']}"
                )
            else:
                data["semester_display_name"] = None
            data.pop("semester_academic_year_start", None)
            data.pop("semester_season", None)
            data["event_date"] = event_date
        return data

    if kind == "reservation":
        row = query_db(
            """
            SELECT r.id AS event_id,
                   r.room_id,
                   rm.name AS room_name,
                   rm.building_name AS room_building_name,
                   r.start_slot,
                   r.end_slot,
                   r.date AS reservation_date,
                   r.description,
                   r.username AS owner_username
            FROM reservations r
            JOIN rooms rm ON rm.id = r.room_id
            WHERE r.id = ?
              AND r.date = ?
            """,
            (event_id, event_date),
            one=True,
        )
        data = dict(row) if row else None
        if data:
            data["event_date"] = event_date
        return data

    return None


def attendance_can_view(kind, row):
    """Check whether the current logged-in user may inspect the attendance list."""
    if kind == "review":
        return True
    if not current_user.is_authenticated:
        return False
    if check_if_admin(current_user.username):
        return True
    if kind == "weekly":
        return current_user.username == row["teacher_username"]
    return current_user.username == row["owner_username"]


def attendance_event_window(row):
    """Return the allowed attendance window for one lecture or reservation."""
    event_date = row.get("event_date") or row.get("reservation_date")
    if not event_date:
        return None

    start_slot = row.get("start_slot")
    end_slot = row.get("end_slot")
    if start_slot is None or end_slot is None:
        return None

    try:
        day = datetime.datetime.strptime(event_date, "%Y-%m-%d").date()
    except ValueError:
        return None

    start_dt = datetime.datetime.combine(day, datetime.time(hour=int(start_slot)))
    end_dt = datetime.datetime.combine(day, datetime.time(hour=int(end_slot)))
    grace = datetime.timedelta(minutes=ATTENDANCE_CLASS_GRACE_MINUTES)
    return (start_dt - grace, end_dt + grace)


def attendance_is_open_now(row, now=None):
    """Return True when the current time is inside the allowed attendance window."""
    window = attendance_event_window(row)
    if not window:
        return False
    now = now or datetime.datetime.now()
    window_start, window_end = window
    return window_start <= now <= window_end


def attendance_not_open_message():
    """Return the message shown when attendance is accessed outside class time."""
    return "Пријава присуства је могућа само током часа."


def attendance_attempt_blocked_message():
    """Return the message shown when too many wrong attempts block the attempt."""
    return "Превише погрешних покушаја. Морате поново да скенирате QR код."


# Attendance record helpers.
#
# `attendance_records` stores the students that successfully checked in for a
# specific lecture occurrence or personal reservation date.


def attendance_records_for_event(kind, event_id, event_date):
    """Return the students who have already checked in for an event."""
    if kind == "review":
        return []

    rows = query_db(
        """
        SELECT ar.id,
               ar.username,
               ar.created_at,
               ar.registration_source,
               ar.client_ip,
               ar.geofence_checked,
               ar.failed_attempts_before_success,
               s.student_index,
               s.surname,
               s.given_name
        FROM attendance_records ar
        LEFT JOIN students s ON s.username = ar.username
        WHERE event_kind = ?
          AND ar.event_id = ?
          AND ar.event_date = ?
        ORDER BY ar.created_at, ar.id
        """,
        (kind, event_id, event_date),
    )
    students = []
    for row in rows:
        given_name = (row["given_name"] or "").strip()
        surname = (row["surname"] or "").strip()
        full_name = " ".join(part for part in (given_name, surname) if part).strip()
        student_index = (row["student_index"] or "").strip()
        student_label = "Непознато"
        if full_name and student_index:
            student_label = f"{full_name} ({student_index})"
        elif full_name:
            student_label = full_name
        elif student_index:
            student_label = student_index

        students.append(
            {
                "attendance_record_id": row["id"],
                "username": row["username"],
                "created_at": row["created_at"],
                "registration_source": row["registration_source"],
                "client_ip": row["client_ip"],
                "geofence_checked": bool(row["geofence_checked"]),
                "failed_attempts_before_success": int(row["failed_attempts_before_success"] or 0),
                "student_index": student_index or None,
                "student_name": full_name or None,
                "student_label": student_label,
            }
        )
    return students


def attendance_record_count_for_event(kind, event_id, event_date):
    """Return only the number of students who checked in for an event."""
    if kind == "review":
        return 0

    row = query_db(
        """
        SELECT COUNT(*) AS student_count
        FROM attendance_records
        WHERE event_kind = ?
          AND event_id = ?
          AND event_date = ?
        """,
        (kind, event_id, event_date),
        one=True,
    )
    return int(row["student_count"]) if row else 0


def attendance_summary_for_dates(kind, event_id, event_dates):
    """Return one attendance total per student across the supplied dates."""
    if kind == "review" or not event_dates:
        return []

    placeholders = ", ".join("?" for _ in event_dates)
    rows = query_db(
        f"""
        SELECT ar.username,
               COUNT(*) AS attendance_count,
               MIN(ar.registration_source) AS registration_source,
               MIN(ar.client_ip) AS client_ip,
               MIN(s.student_index) AS student_index,
               MIN(s.surname) AS surname,
               MIN(s.given_name) AS given_name
        FROM attendance_records ar
        LEFT JOIN students s ON s.username = ar.username
        WHERE ar.event_kind = ?
          AND ar.event_id = ?
          AND ar.event_date IN ({placeholders})
        GROUP BY ar.username
        ORDER BY s.surname, s.given_name, ar.username
        """,
        (kind, event_id, *event_dates),
    )
    summary = []
    for row in rows:
        given_name = (row["given_name"] or "").strip()
        surname = (row["surname"] or "").strip()
        full_name = " ".join(part for part in (given_name, surname) if part).strip()
        student_index = (row["student_index"] or "").strip()
        summary.append(
            {
                "username": row["username"],
                "student_name": full_name or None,
                "student_index": student_index or None,
                "attendance_count": int(row["attendance_count"]),
                "count": int(row["attendance_count"]),
                "registration_source": row["registration_source"] or "",
                "client_ip": row["client_ip"] or "",
            }
        )
    return summary


def attendance_record_student(
    kind,
    event_id,
    event_date,
    username,
    registration_source="web",
    client_ip=None,
    geofence_checked=False,
    failed_attempts_before_success=0,
):
    """Store one successful attendance check-in for a student."""
    if kind == "review":
        return

    execute_db(
        """
        INSERT OR IGNORE INTO attendance_records
            (
                event_kind,
                event_id,
                event_date,
                username,
                registration_source,
                client_ip,
                geofence_checked,
                failed_attempts_before_success
            )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            kind,
            event_id,
            event_date,
            username,
            registration_source,
            client_ip,
            int(bool(geofence_checked)),
            int(failed_attempts_before_success or 0),
        ),
    )


def attendance_spot_check_score(student, rank, total):
    """Compute a temporary suspicion score for one attendance record."""
    score = 0
    if str(student.get("registration_source", "")).lower() == "web":
        score += 3

    failed_attempts = int(student.get("failed_attempts_before_success") or 0)
    if failed_attempts >= 2:
        score += 4
    elif failed_attempts == 1:
        score += 2

    if total > 0:
        percentile = rank / total
        if percentile > 0.8:
            score += 2
        elif percentile > 0.6:
            score += 1

    return score


def attendance_spot_check_candidates_for_event(kind, event_id, event_date, limit=5):
    """Return the most suspicious students for a teacher spot check."""
    if limit <= 0:
        return []

    students = attendance_records_for_event(kind, event_id, event_date)
    total = len(students)
    scored = []
    for index, student in enumerate(students, start=1):
        scored.append(
            (
                attendance_spot_check_score(student, index, total),
                index,
                student,
            )
        )

    scored.sort(key=lambda item: (-item[0], -item[1], item[2]["username"]))
    return [item[2] for item in scored[:limit]]


def attendance_spot_check_record_misses(kind, event_id, event_date, selected_usernames, confirmed_usernames, teacher_username):
    """Store the students from a spot-check shortlist that the teacher did not confirm."""
    selected = {username for username in selected_usernames if username}
    confirmed = {username for username in confirmed_usernames if username}
    missed = selected - confirmed
    if not missed:
        return 0

    updated = 0
    for username in sorted(missed):
        row = query_db(
            """
            SELECT id
            FROM attendance_records
            WHERE event_kind = ?
              AND event_id = ?
              AND event_date = ?
              AND username = ?
            """,
            (kind, event_id, event_date, username),
            one=True,
        )
        if not row:
            continue
        execute_db(
            """
            INSERT INTO attendance_spot_check_flags
                (attendance_record_id, teacher_username, flagged_at)
            VALUES (?, ?, datetime('now'))
            ON CONFLICT(attendance_record_id) DO UPDATE SET
                teacher_username = excluded.teacher_username,
                flagged_at = excluded.flagged_at
            """,
            (row["id"], teacher_username),
        )
        updated += 1

    return updated


# Attendance attempt failure tracking and expiry cleanup.
#
# These helpers remember failed attempts for a student attendance attempt.
# After two wrong attempts, the attempt is blocked. Expired failure rows are
# cleaned when attendance endpoints are hit.


def attendance_attempt_failure_state(attempt_token):
    """Return or create the failure-tracking row for one attendance attempt."""
    if not attempt_token:
        return None

    execute_db(
        """
        INSERT OR IGNORE INTO attendance_attempt_failures
            (attempt_token, failed_attempts, blocked)
        VALUES (?, 0, 0)
        """,
        (attempt_token,),
    )
    row = query_db(
        """
        SELECT attempt_token, failed_attempts, blocked, updated_at
        FROM attendance_attempt_failures
        WHERE attempt_token = ?
        """,
        (attempt_token,),
        one=True,
    )
    return dict(row) if row else None


def attendance_attempt_failure_state_raw(attempt_token):
    """Return the failure-tracking row without creating a new one."""
    if not attempt_token:
        return None
    row = query_db(
        """
        SELECT attempt_token, failed_attempts, blocked, updated_at
        FROM attendance_attempt_failures
        WHERE attempt_token = ?
        """,
        (attempt_token,),
        one=True,
    )
    return dict(row) if row else None


def attendance_attempt_record_failure(attempt_token):
    """Count one wrong challenge attempt for the current attendance attempt."""
    if not attempt_token:
        return None

    execute_db(
        """
        INSERT OR IGNORE INTO attendance_attempt_failures
            (attempt_token, failed_attempts, blocked)
        VALUES (?, 0, 0)
        """,
        (attempt_token,),
    )
    execute_db(
        """
        UPDATE attendance_attempt_failures
        SET failed_attempts = failed_attempts + 1,
            blocked = CASE
                WHEN failed_attempts + 1 >= 2 THEN 1
                ELSE blocked
            END,
            updated_at = datetime('now')
        WHERE attempt_token = ?
        """,
        (attempt_token,),
    )
    return attendance_attempt_failure_state(attempt_token)


def attendance_attempt_block(attempt_token):
    """Force the attendance attempt into the blocked state."""
    if not attempt_token:
        return None

    execute_db(
        """
        INSERT OR IGNORE INTO attendance_attempt_failures
            (attempt_token, failed_attempts, blocked)
        VALUES (?, 0, 0)
        """,
        (attempt_token,),
    )
    execute_db(
        """
        UPDATE attendance_attempt_failures
        SET failed_attempts = CASE
                WHEN failed_attempts < 2 THEN 2
                ELSE failed_attempts
            END,
            blocked = 1,
            updated_at = datetime('now')
        WHERE attempt_token = ?
        """,
        (attempt_token,),
    )
    return attendance_attempt_failure_state(attempt_token)


def attendance_attempt_clear_failures(attempt_token):
    """Remove failure tracking when the student checks in successfully."""
    if not attempt_token:
        return
    execute_db(
        """
        DELETE FROM attendance_attempt_failures
        WHERE attempt_token = ?
        """,
        (attempt_token,),
    )


def attendance_attempt_token_expires_at(attempt_token):
    """Extract the expiry timestamp from a signed attendance attempt token."""
    if not attempt_token or "." not in attempt_token:
        return None
    payload, _signature = attempt_token.rsplit(".", 1)
    parts = payload.split(":")
    if len(parts) != 5:
        return None
    try:
        return int(parts[3])
    except ValueError:
        return None


def attendance_cleanup_expired_attempt_failures(now=None):
    """Delete stale failure rows for expired attendance attempts."""
    now = now or datetime.datetime.now()
    now_ts = int(now.timestamp())
    rows = query_db(
        """
        SELECT attempt_token
        FROM attendance_attempt_failures
        """,
    ) or []
    expired_tokens = []
    for row in rows:
        token = row["attempt_token"]
        expires_at = attendance_attempt_token_expires_at(token)
        if expires_at is not None and expires_at < now_ts:
            expired_tokens.append(token)
    if not expired_tokens:
        return 0
    for token in expired_tokens:
        execute_db(
            """
            DELETE FROM attendance_attempt_failures
            WHERE attempt_token = ?
            """,
            (token,),
        )
    return len(expired_tokens)


def attendance_attempt_is_blocked(attempt_token):
    """Check the failure row for an attendance attempt, creating it if needed."""
    state = attendance_attempt_failure_state(attempt_token)
    return bool(state and state["blocked"])


def attendance_attempt_is_blocked_raw(attempt_token):
    """Check whether the attempt is blocked without creating a failure row."""
    state = attendance_attempt_failure_state_raw(attempt_token)
    return bool(state and state["blocked"])


# Student attendance attempt helpers.
#
# A student first scans the QR code, which creates a signed cookie-backed
# attendance attempt. The join page and submit endpoint both check that the
# attempt is present and still valid.


def attendance_attempt_status(kind, event_id, event_date):
    """Classify the current attendance attempt as valid, missing, blocked, or expired."""
    attendance_cleanup_expired_attempt_failures()
    attempt_token = attendance_attempt_from_request(kind, event_id, event_date)
    if not attempt_token:
        return "missing"
    return attendance_attempt_status_for_token(kind, event_id, event_date, attempt_token)


def attendance_attempt_status_for_token(kind, event_id, event_date, attempt_token):
    """Classify a supplied attendance attempt token as valid, blocked, or expired."""
    if attendance_attempt_is_blocked_raw(attempt_token):
        return "blocked"
    if not attendance_validate_attempt_token(kind, event_id, event_date, attempt_token):
        return "expired"
    return "valid"


def attendance_mobile_session_from_request():
    """Return the Android auth session and user for a bearer-authenticated request."""
    auth = request.headers.get("Authorization", "")
    if not auth.startswith("Bearer "):
        return None

    token = auth.split(" ", 1)[1].strip()
    session = mobile_auth_get_session_by_token(token)
    if not session or session["revoked_at"] is not None:
        return None

    try:
        expires_at = datetime.datetime.fromisoformat(session["expires_at"])
    except ValueError:
        return None

    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=datetime.timezone.utc)
    if expires_at <= datetime.datetime.now(datetime.timezone.utc):
        return None

    user = mobile_auth_get_user_by_id(session["user_id"])
    if not user:
        return None

    return {"session": session, "user": user}


def attendance_client_ip():
    """Return the best-effort client IP address for attendance auditing."""
    client_ip = request.headers.get("X-Forwarded-For", request.remote_addr or "unknown")
    return client_ip.split(",")[0].strip() or "unknown"


def attendance_distance_meters(latitude1, longitude1, latitude2, longitude2):
    """Return the distance between two coordinates in meters."""
    radius_m = 6371000.0
    lat1 = math.radians(float(latitude1))
    lon1 = math.radians(float(longitude1))
    lat2 = math.radians(float(latitude2))
    lon2 = math.radians(float(longitude2))
    delta_lat = lat2 - lat1
    delta_lon = lon2 - lon1
    a = (
        math.sin(delta_lat / 2.0) ** 2
        + math.cos(lat1) * math.cos(lat2) * math.sin(delta_lon / 2.0) ** 2
    )
    return 2.0 * radius_m * math.atan2(math.sqrt(a), math.sqrt(1.0 - a))


def attendance_location_is_allowed(latitude, longitude):
    """Check whether the supplied coordinates are inside one of the allowed geofences."""
    return attendance_location_is_allowed_in_set(latitude, longitude, building_locations_all())


def attendance_location_is_allowed_in_set(latitude, longitude, allowed_locations):
    """Check whether the supplied coordinates are inside one of the provided geofences."""
    if not allowed_locations:
        return False, None

    closest = None
    closest_distance = None
    for location in allowed_locations:
        distance = attendance_distance_meters(
            latitude,
            longitude,
            location["latitude"],
            location["longitude"],
        )
        if closest_distance is None or distance < closest_distance:
            closest = location
            closest_distance = distance
        if distance <= location["radius_m"]:
            return True, location

    return False, closest


def attendance_allowed_locations_for_room_building_name(building_name):
    """Return the configured geofences for one room location."""
    return building_locations_for_room_building_name(building_name)


def attendance_allowed_locations_for_row(row):
    """Return the configured geofences for the room used by one attendance event."""
    return attendance_allowed_locations_for_room_building_name(row.get("room_building_name"))


def attendance_geofence_state_for_event(kind, event_id, event_date, row=None):
    """Return the persisted geofence toggle state for one attendance attempt."""
    row = row or attendance_event_row(kind, event_id, event_date)
    allowed_locations = attendance_allowed_locations_for_row(row) if row else []
    available = bool(allowed_locations)

    setting = query_db(
        """
        SELECT enabled
        FROM attendance_attempt_geofence_settings
        WHERE event_kind = ?
          AND event_id = ?
          AND event_date = ?
        """,
        (kind, event_id, event_date),
        one=True,
    )
    enabled = bool(setting["enabled"]) if setting is not None else available
    if not available:
        enabled = False

    return {
        "available": available,
        "enabled": enabled,
        "warning": None if available else "Локација за ову учионицу није подешена.",
        "locations": allowed_locations,
    }


def attendance_geofence_set_for_event(kind, event_id, event_date, enabled):
    """Persist the geofence toggle for one attendance attempt."""
    execute_db(
        """
        INSERT INTO attendance_attempt_geofence_settings
            (event_kind, event_id, event_date, enabled)
        VALUES (?, ?, ?, ?)
        ON CONFLICT(event_kind, event_id, event_date) DO UPDATE SET
            enabled = excluded.enabled
        """,
        (
            kind,
            event_id,
            event_date,
            int(bool(enabled)),
        ),
    )
    return attendance_geofence_state_for_event(kind, event_id, event_date)


def attendance_guest_registration_state_for_event(kind, event_id, event_date):
    """Return whether unauthenticated username-only registration is enabled."""
    if kind not in {"weekly", "reservation"}:
        return {"enabled": False}
    setting = query_db(
        """
        SELECT enabled
        FROM attendance_guest_registration_settings
        WHERE event_kind = ?
          AND event_id = ?
          AND event_date = ?
        """,
        (kind, event_id, event_date),
        one=True,
    )
    return {"enabled": bool(setting["enabled"]) if setting is not None else False}


def attendance_session_state_for_event(kind, event_id, event_date):
    """Return whether the teacher explicitly started attendance for this event."""
    if kind == "review":
        return {
            "active": True,
            "expired": False,
            "updated_at": None,
            "qr_rotation_enabled": True,
        }
    if kind not in {"weekly", "reservation"}:
        return {"active": False}
    setting = query_db(
        """
        SELECT active,
               qr_rotation_enabled,
               updated_at,
               CASE WHEN active = 1
                         AND updated_at <= datetime('now', ?)
                    THEN 1 ELSE 0 END AS expired
        FROM attendance_session_settings
        WHERE event_kind = ? AND event_id = ? AND event_date = ?
        """,
        (f"-{ATTENDANCE_SESSION_TTL} seconds", kind, event_id, event_date),
        one=True,
    )
    expired = bool(setting["expired"]) if setting is not None else False
    return {
        "active": bool(setting["active"]) and not expired if setting is not None else False,
        "expired": expired,
        "updated_at": setting["updated_at"] if setting is not None else None,
        "qr_rotation_enabled": bool(setting["qr_rotation_enabled"]) if setting is not None else True,
    }


def attendance_session_set_for_event(
    kind, event_id, event_date, active, qr_rotation_enabled=None
):
    """Persist the teacher-controlled attendance session state."""
    if qr_rotation_enabled is None:
        execute_db(
            """
            INSERT INTO attendance_session_settings
                (event_kind, event_id, event_date, active, updated_at)
            VALUES (?, ?, ?, ?, datetime('now'))
            ON CONFLICT(event_kind, event_id, event_date) DO UPDATE SET
                active = excluded.active,
                updated_at = excluded.updated_at
            """,
            (kind, event_id, event_date, int(bool(active))),
        )
    else:
        execute_db(
            """
            INSERT INTO attendance_session_settings
                (event_kind, event_id, event_date, active, qr_rotation_enabled, updated_at)
            VALUES (?, ?, ?, ?, ?, datetime('now'))
            ON CONFLICT(event_kind, event_id, event_date) DO UPDATE SET
                active = excluded.active,
                qr_rotation_enabled = excluded.qr_rotation_enabled,
                updated_at = excluded.updated_at
            """,
            (
                kind,
                event_id,
                event_date,
                int(bool(active)),
                int(bool(qr_rotation_enabled)),
            ),
        )
    return attendance_session_state_for_event(kind, event_id, event_date)


def attendance_guest_registration_set_for_event(kind, event_id, event_date, enabled):
    """Persist the username-only registration setting for one attendance event."""
    execute_db(
        """
        INSERT INTO attendance_guest_registration_settings
            (event_kind, event_id, event_date, enabled)
        VALUES (?, ?, ?, ?)
        ON CONFLICT(event_kind, event_id, event_date) DO UPDATE SET
            enabled = excluded.enabled
        """,
        (kind, event_id, event_date, int(bool(enabled))),
    )
    if enabled:
        # Username-only registration intentionally does not collect or verify
        # device coordinates, so the two modes must not be enabled together.
        attendance_geofence_set_for_event(kind, event_id, event_date, False)
    return attendance_guest_registration_state_for_event(kind, event_id, event_date)


def attendance_student_exists(username):
    """Return whether the supplied username belongs to a known student."""
    row = query_db(
        "SELECT 1 FROM students WHERE username = ?",
        (username,),
        one=True,
    )
    return row is not None


def attendance_optional_coordinates_from_payload(payload):
    """Parse optional numeric coordinates from a request payload."""
    latitude = payload.get("latitude")
    longitude = payload.get("longitude")
    if latitude is None or longitude is None:
        return None, None
    try:
        latitude = float(latitude)
        longitude = float(longitude)
    except (TypeError, ValueError):
        return None, None
    if not math.isfinite(latitude) or not math.isfinite(longitude):
        return None, None
    if not -90.0 <= latitude <= 90.0 or not -180.0 <= longitude <= 180.0:
        return None, None
    return latitude, longitude


def attendance_json_object():
    """Return a JSON object payload, or None for malformed/non-object JSON."""
    payload = request.get_json(silent=True)
    return payload if isinstance(payload, dict) else None


def attendance_boolean_payload(payload, field):
    """Read a real JSON boolean without accepting truthy strings or numbers."""
    value = payload.get(field) if payload is not None else None
    return value if isinstance(value, bool) else None


def attendance_geofence_rejection_payload(latitude, longitude, closest):
    """Build a diagnostic payload for a rejected mobile geofence check."""
    payload = {
        "error_code": "attendance_geofence_blocked",
        "error": "Пријава је могућа само у близини дозвољене локације.",
        "current_location": {
            "latitude": float(latitude),
            "longitude": float(longitude),
        },
    }
    if closest:
        distance = attendance_distance_meters(
            latitude,
            longitude,
            closest["latitude"],
            closest["longitude"],
        )
        payload["closest_location"] = {
            "name": closest.get("name"),
            "latitude": closest.get("latitude"),
            "longitude": closest.get("longitude"),
            "radius_m": closest.get("radius_m"),
            "distance_m": round(distance, 1),
        }
    return payload


# QR token and attendance-attempt helpers.
#
# The QR token is short-lived and rotates every 8 seconds. Once a student
# opens the tokenized QR link, the server sets a longer-lived attendance
# attempt cookie (90 seconds by default) so the student has time to enter
# credentials and choose the correct challenge number.


def attendance_token_bucket(now=None):
    """Return the current QR-token time bucket."""
    now = now or datetime.datetime.now()
    # The QR token uses the same idea: one bucket = one 8-second time slice.
    return int(now.timestamp() // ATTENDANCE_JOIN_TOKEN_TTL)


def attendance_token_for_bucket(kind, event_id, event_date, bucket):
    """Derive the short-lived QR token for one event and one time bucket."""
    payload = f"{kind}:{event_id}:{event_date}:{bucket}:join".encode("utf-8")
    digest = hmac.new(ATTENDANCE_SECRET.encode("utf-8"), payload, hashlib.sha256).hexdigest()
    return digest[:48]


def attendance_join_token(kind, event_id, event_date, now=None):
    """Return the QR token for the current session configuration."""
    session_state = attendance_session_state_for_event(kind, event_id, event_date)
    if not session_state.get("qr_rotation_enabled", True):
        return attendance_token_for_bucket(kind, event_id, event_date, 0)
    bucket = attendance_token_bucket(now)
    return attendance_token_for_bucket(kind, event_id, event_date, bucket)


def attendance_token_is_valid(kind, event_id, event_date, token, now=None):
    """Accept the configured static token or the current rotating token."""
    if not token:
        return False
    session_state = attendance_session_state_for_event(kind, event_id, event_date)
    if not session_state.get("qr_rotation_enabled", True) and hmac.compare_digest(
        token,
        attendance_token_for_bucket(kind, event_id, event_date, 0),
    ):
        return True
    now = now or datetime.datetime.now()
    current_bucket = attendance_token_bucket(now)
    for bucket in (current_bucket, current_bucket - 1):
        if hmac.compare_digest(token, attendance_token_for_bucket(kind, event_id, event_date, bucket)):
            return True
    return False


def attendance_attempt_cookie_name(kind, event_id, event_date):
    """Build the cookie name for one attendance attempt."""
    return f"attendance_attempt_{kind}_{event_id}_{event_date}"


def attendance_attempt_payload(kind, event_id, event_date, expires_at, nonce):
    """Serialize the signed attendance-attempt payload."""
    return f"{kind}:{event_id}:{event_date}:{expires_at}:{nonce}"


def attendance_attempt_sign(payload):
    """Sign an attendance-attempt payload with the shared secret."""
    digest = hmac.new(ATTENDANCE_SECRET.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256).hexdigest()
    return digest


def attendance_create_attempt_token(kind, event_id, event_date, now=None):
    """Create the signed cookie value that keeps a student on the join page."""
    now = now or datetime.datetime.now()
    expires_at = int(now.timestamp()) + ATTENDANCE_ATTEMPT_TTL
    nonce = secrets.token_urlsafe(12)
    payload = attendance_attempt_payload(kind, event_id, event_date, expires_at, nonce)
    signature = attendance_attempt_sign(payload)
    return f"{payload}.{signature}"


def attendance_validate_attempt_token(kind, event_id, event_date, token, now=None):
    """Verify the signed attendance-attempt cookie and its expiry time."""
    if not token or "." not in token:
        return False
    now = now or datetime.datetime.now()
    payload, signature = token.rsplit(".", 1)
    if not hmac.compare_digest(attendance_attempt_sign(payload), signature):
        return False
    parts = payload.split(":")
    if len(parts) != 5:
        return False
    token_kind, token_event_id, token_event_date, expires_at_str, _nonce = parts
    if token_kind != kind or token_event_date != event_date or token_event_id != str(event_id):
        return False
    try:
        expires_at = int(expires_at_str)
    except ValueError:
        return False
    return int(now.timestamp()) <= expires_at


def attendance_attempt_from_request(kind, event_id, event_date):
    """Read the attendance-attempt cookie from the current request."""
    cookie_name = attendance_attempt_cookie_name(kind, event_id, event_date)
    return request.cookies.get(cookie_name)


def attendance_has_attempt(kind, event_id, event_date):
    """Return True when the request carries a valid attendance-attempt cookie."""
    token = attendance_attempt_from_request(kind, event_id, event_date)
    return attendance_validate_attempt_token(kind, event_id, event_date, token)


def attendance_make_attempt_response(response, kind, event_id, event_date):
    """Attach a fresh attendance-attempt cookie to a redirect response."""
    token = attendance_create_attempt_token(kind, event_id, event_date)
    cookie_name = attendance_attempt_cookie_name(kind, event_id, event_date)
    response.set_cookie(
        cookie_name,
        token,
        max_age=ATTENDANCE_ATTEMPT_TTL,
        httponly=True,
        samesite="Lax",
    )
    return response


ATTENDANCE_GUEST_DEVICE_COOKIE = "attendance_guest_device"


def attendance_guest_device_token():
    """Return a verified anonymous device token from the browser cookie."""
    value = request.cookies.get(ATTENDANCE_GUEST_DEVICE_COOKIE, "")
    if "." not in value:
        return None
    nonce, signature = value.rsplit(".", 1)
    if not nonce or not hmac.compare_digest(
        attendance_attempt_sign(f"guest-device:{nonce}"), signature
    ):
        return None
    return nonce


def attendance_guest_device_cookie_value():
    """Create a signed anonymous browser/device token."""
    nonce = secrets.token_urlsafe(32)
    signature = attendance_attempt_sign(f"guest-device:{nonce}")
    return f"{nonce}.{signature}"


def attendance_guest_device_hash(token):
    """Hash a device token before storing it in the database."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def attendance_make_guest_device_response(response):
    """Set the anonymous device cookie if this browser does not have one."""
    if attendance_guest_device_token() is None:
        response.set_cookie(
            ATTENDANCE_GUEST_DEVICE_COOKIE,
            attendance_guest_device_cookie_value(),
            max_age=60 * 60 * 24 * 365,
            httponly=True,
            samesite="Lax",
        )
    return response


# Route handlers.
#
# These endpoints serve the teacher attendance page, the student join flow,
# the live challenge payload, the teacher current attendance list, and the
# final student check-in submission.


@bp.route('/admin/attendance')
@login_required
def attendance_admin_view():
    """Render all event occurrences that have at least one attendance record."""
    if not check_if_admin(current_user.username):
        abort(403)

    events = query_db(
        """
        SELECT 'weekly' AS event_kind,
               ar.event_id,
               ar.event_date,
               c.name AS title,
               t.name AS responsible,
               rm.name AS room_name,
               ws.start_slot,
               ws.end_slot,
               COUNT(*) AS attendance_count
        FROM attendance_records ar
        JOIN weekly_sessions ws ON ws.id = ar.event_id
        JOIN course_sessions cs ON cs.id = ws.session_id
        JOIN courses c ON c.id = cs.course_id
        JOIN teachers t ON t.id = cs.teacher_id
        JOIN rooms rm ON rm.id = ws.room_id
        WHERE ar.event_kind = 'weekly'
        GROUP BY ar.event_id, ar.event_date, c.name, t.name,
                 rm.name, ws.start_slot, ws.end_slot

        UNION ALL

        SELECT 'reservation' AS event_kind,
               ar.event_id,
               ar.event_date,
               r.description AS title,
               r.username AS responsible,
               rm.name AS room_name,
               r.start_slot,
               r.end_slot,
               COUNT(*) AS attendance_count
        FROM attendance_records ar
        JOIN reservations r ON r.id = ar.event_id
        JOIN rooms rm ON rm.id = r.room_id
        WHERE ar.event_kind = 'reservation'
        GROUP BY ar.event_id, ar.event_date, r.description, r.username,
                 rm.name, r.start_slot, r.end_slot
        ORDER BY event_date DESC, start_slot DESC, event_kind, event_id
        """
    )
    return render_template(
        'attendance_admin.html',
        attendance_events=[dict(event) for event in events],
    )


@bp.route('/attendance/<kind>/<int:event_id>/<event_date>')
def attendance_view(kind, event_id, event_date):
    """Render the teacher attendance page."""
    attendance_cleanup_expired_attempt_failures()
    if not attendance_kind_valid(kind):
        abort(404)
    return render_template(
        'attendance_teacher.html',
        attendance_kind=kind,
        attendance_event_id=event_id,
        attendance_event_date=event_date,
    )



@bp.route('/attendance/<kind>/<int:event_id>/<event_date>/join')
def attendance_join_view(kind, event_id, event_date):
    """Render the student attendance page after a QR scan creates an attempt."""
    attendance_cleanup_expired_attempt_failures()
    if not attendance_kind_valid(kind):
        abort(404)
    if not attendance_has_attempt(kind, event_id, event_date):
        abort(403)
    response = make_response(render_template(
        'attendance_join.html',
        attendance_kind=kind,
        attendance_event_id=event_id,
        attendance_event_date=event_date,
    ))
    return attendance_make_guest_device_response(response)



@bp.route('/attendance/<kind>/<int:event_id>/<event_date>/join/<token>')
def attendance_join_view_token(kind, event_id, event_date, token):
    """Validate a short-lived QR token and create the student attendance attempt."""
    attendance_cleanup_expired_attempt_failures()
    if not attendance_kind_valid(kind):
        abort(404)
    row = attendance_event_row(kind, event_id, event_date)
    if not row:
        return jsonify({"error": "Термин није пронађен."}), 404
    if kind == 'weekly' and bool(row.get('is_canceled')):
        return jsonify({"error_code": "attendance_canceled", "error": "Овај час је отказан."}), 409
    if not attendance_is_open_now(row):
        return jsonify({"error_code": "attendance_outside_class_time", "error": attendance_not_open_message()}), 403
    if not attendance_session_state_for_event(kind, event_id, event_date)["active"]:
        return jsonify({"error_code": "attendance_not_started", "error": "Наставник још није започео пријављивање."}), 403
    if not attendance_token_is_valid(kind, event_id, event_date, token):
        return render_template("attendance_join_expired.html"), 410
    join_path = url_for(
        'attendance.attendance_join_view',
        kind=kind,
        event_id=event_id,
        event_date=event_date,
    )
    application_root = current_app.config.get("APPLICATION_ROOT", "/").rstrip("/")
    if application_root and not (
        join_path == application_root or join_path.startswith(f"{application_root}/")
    ):
        join_path = application_root + join_path
    response = make_response(redirect(join_path))
    return attendance_make_attempt_response(response, kind, event_id, event_date)


@bp.route('/attendance/review-demo')
def attendance_review_demo_view():
    """Render the standard teacher attendance page for review access."""
    if not REVIEW_MODE:
        abort(404)
    attendance_cleanup_expired_attempt_failures()
    row = attendance_review_demo_event()
    response = make_response(
        render_template(
            'attendance_teacher.html',
            attendance_kind='review',
            attendance_event_id=row["event_id"],
            attendance_event_date=row["event_date"],
        )
    )
    return attendance_make_attempt_response(response, 'review', row["event_id"], row["event_date"])



@bp.route('/attendance/<kind>/<int:event_id>/<event_date>/challenge')
def attendance_challenge_data(kind, event_id, event_date):
    """Return the current challenge code and event metadata."""
    attendance_cleanup_expired_attempt_failures()
    if not attendance_kind_valid(kind):
        abort(404)

    row = attendance_event_row(kind, event_id, event_date)
    if not row:
        return jsonify({'error': 'Термин није пронађен.'}), 404
    if kind == 'weekly' and bool(row.get('is_canceled')):
        return jsonify({'error_code': 'attendance_canceled', 'error': 'Овај час је отказан.'}), 409
    if not attendance_is_open_now(row):
        return jsonify({'error_code': 'attendance_outside_class_time', 'error': attendance_not_open_message()}), 403
    if not attendance_session_state_for_event(kind, event_id, event_date)["active"]:
        return jsonify({'error_code': 'attendance_not_started', 'error': 'Наставник још није започео пријављивање.'}), 403
    mobile_session = attendance_mobile_session_from_request()
    attendance_attempt_token = attendance_attempt_from_request(kind, event_id, event_date) or ""
    if mobile_session:
        attendance_attempt_token = request.args.get("attendance_attempt_token", "").strip()
        join_token = request.args.get("join_token", "").strip()
        if attendance_attempt_token:
            if attendance_attempt_is_blocked_raw(attendance_attempt_token):
                return jsonify({'error_code': 'attendance_attempt_blocked', 'error': attendance_attempt_blocked_message()}), 403
            if not attendance_validate_attempt_token(kind, event_id, event_date, attendance_attempt_token):
                return jsonify({'error_code': 'attendance_attempt_expired', 'error': 'Покушај је истекао. Поново скенирајте QR код.'}), 403
        else:
            if attendance_attempt_is_blocked_raw(join_token):
                return jsonify({'error_code': 'attendance_attempt_blocked', 'error': attendance_attempt_blocked_message()}), 403
            if not attendance_token_is_valid(kind, event_id, event_date, join_token):
                return jsonify({'error_code': 'attendance_attempt_expired', 'error': 'Покушај је истекао. Поново скенирајте QR код.'}), 403
            attendance_attempt_token = attendance_create_attempt_token(kind, event_id, event_date)
    else:
        attempt_status = attendance_attempt_status(kind, event_id, event_date)
        if attempt_status == "blocked":
            return jsonify({'error_code': 'attendance_attempt_blocked', 'error': attendance_attempt_blocked_message()}), 403
        if attempt_status != "valid":
            return jsonify({'error_code': 'attendance_attempt_expired', 'error': 'Покушај је истекао. Поново скенирајте QR код.'}), 403

    challenge = attendance_challenge_for_time(kind, event_id, event_date)
    geofence_state = attendance_geofence_state_for_event(kind, event_id, event_date, row=row)
    payload = {
        'event': row,
        'challenge': challenge,
        'attendance_geofence_available': geofence_state["available"],
        'attendance_geofence_enabled': geofence_state["enabled"],
        'attendance_geofence_warning': geofence_state["warning"],
        'attendance_guest_registration_enabled': attendance_guest_registration_state_for_event(
            kind, event_id, event_date
        )["enabled"],
        'attendance_attempt_token': attendance_attempt_token,
    }
    if mobile_session:
        payload['attendance_locations'] = geofence_state["locations"]
    response = jsonify(payload)
    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate"
    response.headers["Pragma"] = "no-cache"
    return response



@bp.route('/attendance/<kind>/<int:event_id>/<event_date>/data')
def attendance_roster_data(kind, event_id, event_date):
    """Return teacher attendance data, including the current attendance list and QR token."""
    attendance_cleanup_expired_attempt_failures()
    if not attendance_kind_valid(kind):
        abort(404)

    row = attendance_event_row(kind, event_id, event_date)
    if not row:
        return jsonify({'error': 'Термин није пронађен.'}), 404
    if not attendance_can_view(kind, row):
        return jsonify({'error': 'Приступ није дозвољен.'}), 403

    open_now = attendance_is_open_now(row)
    session_state = attendance_session_state_for_event(kind, event_id, event_date)
    geofence_state = attendance_geofence_state_for_event(kind, event_id, event_date, row=row)

    summary_only = request.args.get("summary", "").casefold() in {"1", "true", "yes"}
    include_challenge = request.args.get("include_challenge", "1").casefold() not in {"0", "false", "no"}
    students = [] if summary_only else attendance_records_for_event(kind, event_id, event_date)
    student_count = (
        attendance_record_count_for_event(kind, event_id, event_date)
        if summary_only
        else len(students)
    )
    payload = {
        'event': row,
        'students': students,
        'student_count': student_count,
        'can_view': True,
        'attendance_open': open_now,
        'attendance_session_active': session_state["active"],
        'attendance_session_expired': session_state["expired"],
        'attendance_qr_rotation_enabled': session_state["qr_rotation_enabled"],
        'attendance_geofence_available': geofence_state["available"],
        'attendance_geofence_enabled': geofence_state["enabled"],
        'attendance_geofence_warning': geofence_state["warning"],
        'attendance_guest_registration_enabled': attendance_guest_registration_state_for_event(
            kind, event_id, event_date
        )["enabled"],
        **(
            {
                'challenge': attendance_challenge_for_time(kind, event_id, event_date),
                'join_token': attendance_join_token(kind, event_id, event_date),
            }
                if open_now and session_state["active"] and include_challenge
            else {}
        ),
    }
    response = jsonify(payload)
    # The payload contains a short-lived rotating QR token. Never let a
    # browser or intermediary reuse an older roster/challenge response.
    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate"
    response.headers["Pragma"] = "no-cache"
    return response


@bp.route('/attendance/<kind>/<int:event_id>/summary')
def attendance_summary_data(kind, event_id):
    """Return aggregated attendance totals for a weekly event across dates."""
    if kind != "weekly" or not attendance_kind_valid(kind):
        abort(404)

    event_dates = list(dict.fromkeys(request.args.getlist("date")))
    if not event_dates:
        return jsonify({"error": "Потребан је бар један датум."}), 400

    for event_date in event_dates:
        row = attendance_event_row(kind, event_id, event_date)
        if not row:
            return jsonify({"error": "Термин није пронађен."}), 404
        if not attendance_can_view(kind, row):
            return jsonify({"error": "Приступ није дозвољен."}), 403

    return jsonify(
        {
            "event_id": event_id,
            "event_kind": kind,
            "dates": event_dates,
            "students": attendance_summary_for_dates(kind, event_id, event_dates),
        }
    )


@bp.route('/attendance/<kind>/<int:event_id>/<event_date>/geofence', methods=['POST'])
def attendance_geofence_update(kind, event_id, event_date):
    """Persist the teacher geofence toggle for a single attendance attempt."""
    if not attendance_kind_valid(kind):
        abort(404)

    row = attendance_event_row(kind, event_id, event_date)
    if not row:
        return jsonify({'error': 'Термин није пронађен.'}), 404
    if not attendance_can_view(kind, row):
        return jsonify({'error': 'Приступ није дозвољен.'}), 403
    if attendance_session_state_for_event(kind, event_id, event_date)["active"]:
        return jsonify({'error': 'Подешавања није могуће мењати након почетка пријављивања.'}), 409

    geofence_state = attendance_geofence_state_for_event(kind, event_id, event_date, row=row)
    if not geofence_state["available"]:
        return jsonify({'error': 'Локација за ову учионицу није подешена.'}), 409

    payload = attendance_json_object()
    enabled = attendance_boolean_payload(payload, "enabled")
    if enabled is None:
        return jsonify({'error': 'Потребно је навести да ли је опција укључена.'}), 400

    state = attendance_geofence_set_for_event(
        kind,
        event_id,
        event_date,
        enabled,
    )
    return jsonify({
        'success': True,
        'attendance_geofence_available': state["available"],
        'attendance_geofence_enabled': state["enabled"],
        'attendance_geofence_warning': state["warning"],
    })


@bp.route('/attendance/<kind>/<int:event_id>/<event_date>/guest-registration', methods=['POST'])
def attendance_guest_registration_update(kind, event_id, event_date):
    """Enable or disable username-only registration for one attendance event."""
    if kind not in {"weekly", "reservation"}:
        abort(404)

    row = attendance_event_row(kind, event_id, event_date)
    if not row:
        return jsonify({'error': 'Термин није пронађен.'}), 404
    if not attendance_can_view(kind, row):
        return jsonify({'error': 'Приступ није дозвољен.'}), 403
    if attendance_session_state_for_event(kind, event_id, event_date)["active"]:
        return jsonify({'error': 'Подешавања није могуће мењати након почетка пријављивања.'}), 409

    payload = attendance_json_object()
    enabled = attendance_boolean_payload(payload, "enabled")
    if enabled is None:
        return jsonify({'error': 'Потребно је навести да ли је опција укључена.'}), 400

    state = attendance_guest_registration_set_for_event(
        kind,
        event_id,
        event_date,
        enabled,
    )
    geofence_state = attendance_geofence_state_for_event(kind, event_id, event_date, row=row)
    return jsonify({
        'success': True,
        'attendance_guest_registration_enabled': state["enabled"],
        'attendance_geofence_available': geofence_state["available"],
        'attendance_geofence_enabled': geofence_state["enabled"],
        'attendance_geofence_warning': geofence_state["warning"],
    })


@bp.route('/attendance/<kind>/<int:event_id>/<event_date>/session', methods=['POST'])
def attendance_session_update(kind, event_id, event_date):
    """Start or stop the teacher-controlled attendance session."""
    if kind not in {"weekly", "reservation"}:
        abort(404)

    row = attendance_event_row(kind, event_id, event_date)
    if not row:
        return jsonify({'error': 'Термин није пронађен.'}), 404
    if not attendance_can_view(kind, row):
        return jsonify({'error': 'Приступ није дозвољен.'}), 403

    payload = attendance_json_object()
    active = attendance_boolean_payload(payload, "active")
    if active is None:
        return jsonify({'error': 'Потребно је навести да ли је пријављивање активно.'}), 400
    if active and kind == 'weekly' and bool(row.get('is_canceled')):
        return jsonify({'error_code': 'attendance_canceled', 'error': 'Овај час је отказан.'}), 409
    if active and not attendance_is_open_now(row):
        return jsonify({'error_code': 'attendance_outside_class_time', 'error': attendance_not_open_message()}), 403

    qr_rotation_enabled = None
    if active:
        qr_rotation_enabled = attendance_boolean_payload(payload, "qr_rotation_enabled")
        if qr_rotation_enabled is None:
            qr_rotation_enabled = attendance_session_state_for_event(
                kind, event_id, event_date
            )["qr_rotation_enabled"]

    state = attendance_session_set_for_event(
        kind, event_id, event_date, active, qr_rotation_enabled
    )
    return jsonify({
        'success': True,
        'attendance_session_active': state['active'],
        'attendance_qr_rotation_enabled': state['qr_rotation_enabled'],
    })


@bp.route('/attendance/<kind>/<int:event_id>/<event_date>/spot_check', methods=['GET'])
def attendance_spot_check_data(kind, event_id, event_date):
    """Return a shortlist of the most suspicious students for a manual teacher check."""
    if not attendance_kind_valid(kind):
        abort(404)

    row = attendance_event_row(kind, event_id, event_date)
    if not row:
        return jsonify({'error': 'Термин није пронађен.'}), 404
    if not attendance_can_view(kind, row):
        return jsonify({'error': 'Приступ није дозвољен.'}), 403
    if not attendance_is_open_now(row):
        return jsonify({'error_code': 'attendance_outside_class_time', 'error': attendance_not_open_message()}), 403

    limit = request.args.get('limit', '5').strip()
    try:
        limit_value = max(1, min(20, int(limit)))
    except (TypeError, ValueError):
        return jsonify({'error': 'Неисправан број ставки.'}), 400

    students = attendance_spot_check_candidates_for_event(kind, event_id, event_date, limit=limit_value)
    return jsonify({
        'event': row,
        'limit': limit_value,
        'students': [
            {
                'username': student['username'],
                'student_label': student['student_label'],
            }
            for student in students
        ],
    })


@bp.route('/attendance/<kind>/<int:event_id>/<event_date>/student/<int:record_id>', methods=['DELETE'])
def attendance_student_delete(kind, event_id, event_date, record_id):
    """Remove one successfully registered student from an attendance event."""
    if not attendance_kind_valid(kind):
        abort(404)

    row = attendance_event_row(kind, event_id, event_date)
    if not row:
        return jsonify({'error': 'Термин није пронађен.'}), 404
    if not attendance_can_view(kind, row):
        return jsonify({'error': 'Приступ није дозвољен.'}), 403

    existing = query_db(
        """
        SELECT id FROM attendance_records
        WHERE id = ? AND event_kind = ? AND event_id = ? AND event_date = ?
        """,
        (record_id, kind, event_id, event_date),
        one=True,
    )
    if not existing:
        return jsonify({'error': 'Пријава студента није пронађена.'}), 404

    execute_db(
        """
        DELETE FROM attendance_records
        WHERE id = ? AND event_kind = ? AND event_id = ? AND event_date = ?
        """,
        (record_id, kind, event_id, event_date),
    )
    return jsonify({'success': True})


@bp.route('/attendance/<kind>/<int:event_id>/<event_date>/student', methods=['POST'])
def attendance_student_add(kind, event_id, event_date):
    """Allow the responsible teacher to add a known student manually."""
    if not attendance_kind_valid(kind):
        abort(404)

    row = attendance_event_row(kind, event_id, event_date)
    if not row:
        return jsonify({'error': 'Термин није пронађен.'}), 404
    if not attendance_can_view(kind, row):
        return jsonify({'error': 'Приступ није дозвољен.'}), 403
    if kind == 'weekly' and bool(row.get('is_canceled')):
        return jsonify({'error': 'Овај час је отказан.'}), 409
    payload = attendance_json_object()
    if payload is None:
        return jsonify({'error': 'Тело захтева мора бити JSON објекат.'}), 400
    username = payload.get('username')
    if not isinstance(username, str) or not username.strip():
        return jsonify({'error': 'Унесите корисничко име студента.'}), 400
    username = username.strip()
    if not attendance_student_exists(username):
        return jsonify({'error': 'Студент са наведеним корисничким именом не постоји.'}), 404

    existing = query_db(
        """
        SELECT 1 FROM attendance_records
        WHERE event_kind = ? AND event_id = ? AND event_date = ? AND username = ?
        """,
        (kind, event_id, event_date, username),
        one=True,
    )
    if existing:
        return jsonify({'error': 'Студент је већ на списку пријављених.'}), 409

    attendance_record_student(
        kind,
        event_id,
        event_date,
        username,
        registration_source='teacher',
        client_ip=request.remote_addr,
        geofence_checked=False,
    )
    student = next(
        (student for student in attendance_records_for_event(kind, event_id, event_date)
         if student['username'] == username),
        None,
    )
    if student is None:
        # A concurrent check-in may have won the INSERT OR IGNORE race.
        return jsonify({'error': 'Студент је већ на списку пријављених.'}), 409
    return jsonify({'success': True, 'student': student}), 201


@bp.route('/attendance/<kind>/<int:event_id>/<event_date>/spot_check', methods=['POST'])
def attendance_spot_check_submit(kind, event_id, event_date):
    """Store the shortlist entries that the teacher did not confirm."""
    if not attendance_kind_valid(kind):
        abort(404)

    row = attendance_event_row(kind, event_id, event_date)
    if not row:
        return jsonify({'error': 'Термин није пронађен.'}), 404
    if not attendance_can_view(kind, row):
        return jsonify({'error': 'Приступ није дозвољен.'}), 403
    if not attendance_is_open_now(row):
        return jsonify({'error_code': 'attendance_outside_class_time', 'error': attendance_not_open_message()}), 403

    payload = attendance_json_object()
    if payload is None:
        return jsonify({'error': 'Тело захтева мора бити JSON објекат.'}), 400
    selected_usernames = payload.get('selected_usernames') or []
    confirmed_usernames = payload.get('confirmed_usernames') or []
    if not isinstance(selected_usernames, list) or not isinstance(confirmed_usernames, list):
        return jsonify({'error': 'Потребно је навести изабране и потврђене студенте.'}), 400
    if any(not isinstance(username, str) for username in selected_usernames + confirmed_usernames):
        return jsonify({'error': 'Корисничка имена морају бити текстуалне вредности.'}), 400

    teacher_username = getattr(current_user, 'username', '') or getattr(current_user, 'id', '')
    recorded = attendance_spot_check_record_misses(
        kind,
        event_id,
        event_date,
        selected_usernames,
        confirmed_usernames,
        teacher_username,
    )
    return jsonify({'success': True, 'recorded': recorded})



@bp.route('/attendance/<kind>/<int:event_id>/<event_date>/join', methods=['POST'])
def attendance_join_submit(kind, event_id, event_date):
    """Accept a student attendance check-in after validating credentials and the challenge code."""
    def failure_response(payload, status, reason, username=None):
        if ATTENDANCE_JOIN_FAILURE_LOG:
            current_app.logger.warning(
                "attendance_join_failure user=%s ip=%s kind=%s event_id=%s date=%s "
                "status=%s reason=%s",
                username or "unknown",
                attendance_client_ip(),
                kind,
                event_id,
                event_date,
                status,
                reason,
            )
        return jsonify(payload), status

    limited = enforce_rate_limit("attendance", *RATE_LIMITS["attendance"])
    if limited is not None:
        if ATTENDANCE_JOIN_FAILURE_LOG:
            current_app.logger.warning(
                "attendance_join_failure user=%s ip=%s kind=%s event_id=%s date=%s "
                "status=%s reason=rate_limited",
                "unknown",
                attendance_client_ip(),
                kind,
                event_id,
                event_date,
                limited.status_code,
            )
        return limited

    attendance_cleanup_expired_attempt_failures()
    if not attendance_kind_valid(kind):
        abort(404)

    row = attendance_event_row(kind, event_id, event_date)
    if not row:
        return failure_response({'error': 'Термин није пронађен.'}, 404, "event_not_found")
    if kind == 'weekly' and bool(row.get('is_canceled')):
        return failure_response({'error_code': 'attendance_canceled', 'error': 'Овај час је отказан.'}, 409, "canceled")
    if not attendance_is_open_now(row):
        return failure_response({'error_code': 'attendance_outside_class_time', 'error': attendance_not_open_message()}, 403, "outside_attendance_window")
    if not attendance_session_state_for_event(kind, event_id, event_date)["active"]:
        return failure_response({'error_code': 'attendance_not_started', 'error': 'Наставник још није започео пријављивање.'}, 403, "attendance_session_not_started")
    data = attendance_json_object()
    if data is None:
        return failure_response({'error': 'Тело захтева мора бити JSON објекат.'}, 400, "invalid_json")
    selected_code = data.get('selected_code')
    mobile_session = attendance_mobile_session_from_request()
    geofence_state = attendance_geofence_state_for_event(kind, event_id, event_date, row=row)
    guest_registration_enabled = (
        attendance_guest_registration_state_for_event(kind, event_id, event_date)["enabled"]
        if not mobile_session
        else False
    )
    latitude, longitude = attendance_optional_coordinates_from_payload(data)
    if mobile_session:
        supplied_username = data.get('username')
        if supplied_username is not None and not isinstance(supplied_username, str):
            return failure_response({'error': 'Корисничко име мора бити текстуална вредност.'}, 400, "invalid_username_type")
        attendance_attempt_token = data.get('attendance_attempt_token', '')
        join_token = data.get('join_token', '')
        if not isinstance(attendance_attempt_token, str) or not isinstance(join_token, str):
            return failure_response({'error': 'Токен пријаве није важећи.'}, 400, "invalid_attempt_token")
        attempt_token = attendance_attempt_token.strip() or join_token.strip()
        if not attempt_token:
            return failure_response({'error_code': 'attendance_attempt_required', 'error': 'Потребан је токен покушаја пријаве.'}, 400, "attempt_required")
        if attendance_attempt_is_blocked_raw(attempt_token):
            return failure_response({'error_code': 'attendance_attempt_blocked', 'error': attendance_attempt_blocked_message()}, 403, "attempt_blocked")
        if not attendance_validate_attempt_token(kind, event_id, event_date, attempt_token):
            return failure_response({'error_code': 'attendance_attempt_expired', 'error': 'Покушај је истекао. Поново скенирајте QR код.'}, 403, "attempt_expired")
        username = mobile_session["user"]["radius_username"].strip()
        if supplied_username is not None and supplied_username.strip() != username:
            return failure_response({'error': 'Корисничко име не одговара пријављеном кориснику.'}, 403, "username_mismatch", username)
        password = None
        geofence_checked = bool(geofence_state["available"] and geofence_state["enabled"])
        if geofence_checked and not geofence_state["locations"]:
            return failure_response({"error_code": "attendance_location_missing", "error": "Локација за ову учионицу није подешена."}, 403, "location_configuration_missing", username)
        if geofence_checked:
            if latitude is None or longitude is None:
                return failure_response({"error_code": "attendance_location_required", "error": "Потребна је локација уређаја."}, 403, "location_required", username)
            allowed, closest = attendance_location_is_allowed_in_set(latitude, longitude, geofence_state["locations"])
            if not allowed:
                attendance_attempt_block(attempt_token)
                payload = attendance_geofence_rejection_payload(latitude, longitude, closest)
                payload["error"] = "Локација није у дозвољеном опсегу. Покушај је закључан. Поново скенирајте QR код."
                return failure_response(payload, 403, "outside_geofence", username)
        else:
            geofence_checked = False
    else:
        attempt_token = attendance_attempt_from_request(kind, event_id, event_date)
        attempt_status = attendance_attempt_status(kind, event_id, event_date)
        if attempt_status == "blocked":
            return failure_response({'error_code': 'attendance_attempt_blocked', 'error': attendance_attempt_blocked_message()}, 403, "attempt_blocked")
        if attempt_status != "valid":
            return failure_response({'error_code': 'attendance_attempt_expired', 'error': 'Покушај је истекао. Поново скенирајте QR код.'}, 403, "attempt_expired")
        username = data.get('username', '')
        password = None if guest_registration_enabled else data.get('password', '')
        if not isinstance(username, str) or (password is not None and not isinstance(password, str)):
            return failure_response({'error': 'Корисничко име и лозинка морају бити текстуалне вредности.'}, 400, "invalid_credentials_type")
        username = username.strip()
        geofence_checked = False

    if not username:
        return failure_response({'error': 'Корисничко име је обавезно.'}, 400, "username_required")
    if password is not None and not password:
        return failure_response({'error': 'Корисничко име и лозинка су обавезни.'}, 400, "password_required", username)

    if guest_registration_enabled and not attendance_student_exists(username):
        return failure_response({
            'error_code': 'attendance_unknown_username',
            'error': 'Корисничко име не постоји.',
        }, 404, "unknown_username", username)

    guest_device_token = attendance_guest_device_token() if guest_registration_enabled else None
    new_guest_device_cookie = None
    if guest_registration_enabled and guest_device_token is None:
        new_guest_device_cookie = attendance_guest_device_cookie_value()
        guest_device_token = new_guest_device_cookie.rsplit('.', 1)[0]
    guest_device_hash = (
        attendance_guest_device_hash(guest_device_token)
        if guest_registration_enabled and guest_device_token
        else None
    )
    if guest_device_hash:
        device_registration = query_db(
            """
            SELECT username FROM attendance_guest_devices
            WHERE device_token_hash = ? AND event_kind = ? AND event_id = ? AND event_date = ?
            """,
            (guest_device_hash, kind, event_id, event_date),
            one=True,
        )
        if device_registration and device_registration['username'] != username:
            return failure_response({
                'error_code': 'attendance_device_already_registered',
                'error': 'Овај уређај је већ искоришћен за пријаву на овом термину.',
            }, 409, "device_already_registered", username)

    if isinstance(selected_code, bool):
        selected_code = None
    try:
        selected_code = int(selected_code)
    except (TypeError, ValueError):
        return failure_response({'error_code': 'attendance_selected_code_required', 'error': 'Број за потврду је обавезан.'}, 400, "selected_code_required", username)

    if not attendance_code_is_valid(kind, event_id, event_date, selected_code):
        state = attendance_attempt_record_failure(attempt_token)
        if state and state["blocked"]:
            return failure_response({'error_code': 'attendance_attempt_blocked', 'error': attendance_attempt_blocked_message()}, 403, "attempt_blocked", username)
        return failure_response({'error_code': 'attendance_wrong_code', 'error': 'Погрешан број. Сачекајте нови круг.'}, 409, "wrong_code", username)

    if password is not None and not student_radius_auth(username, password):
        return failure_response({'error': 'Корисничко име или лозинка нису исправни.'}, 401, "invalid_credentials", username)

    if guest_device_hash:
        execute_db(
            """
            INSERT OR IGNORE INTO attendance_guest_devices
                (device_token_hash, event_kind, event_id, event_date, username)
            VALUES (?, ?, ?, ?, ?)
            """,
            (guest_device_hash, kind, event_id, event_date, username),
        )
        device_registration = query_db(
            """
            SELECT username FROM attendance_guest_devices
            WHERE device_token_hash = ? AND event_kind = ? AND event_id = ? AND event_date = ?
            """,
            (guest_device_hash, kind, event_id, event_date),
            one=True,
        )
        if device_registration['username'] != username:
            return failure_response({
                'error_code': 'attendance_device_already_registered',
                'error': 'Овај уређај је већ искоришћен за пријаву на овом термину.',
            }, 409, "device_already_registered", username)

    failure_state = attendance_attempt_failure_state_raw(attempt_token) or {}
    attendance_attempt_clear_failures(attempt_token)
    if kind != "review":
        registration_source = "android" if mobile_session else "web"
        attendance_record_student(
            kind,
            event_id,
            event_date,
            username,
            registration_source=registration_source,
            client_ip=attendance_client_ip(),
            geofence_checked=geofence_checked,
            failed_attempts_before_success=int(failure_state.get("failed_attempts") or 0),
        )
    response = jsonify({'success': True, 'username': username})
    if new_guest_device_cookie is not None:
        response.set_cookie(
            ATTENDANCE_GUEST_DEVICE_COOKIE,
            new_guest_device_cookie,
            max_age=60 * 60 * 24 * 365,
            httponly=True,
            samesite="Lax",
        )
    return response
