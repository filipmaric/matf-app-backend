#!/usr/bin/env python3
# Copyright (c) 2026 Filip Marić. See LICENCE.

"""Synchronize timetable entries for a given semester from a text file."""

from __future__ import annotations

import argparse
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import db as mydb
from semester_utils import parse_semester_display_name
from lib.timetable_common import DAY_MAP, find_session_ids, get_latest_semester_id, get_room_id, parse_line


COURSE_TYPE_TO_DATABASE = {
    "p": "п",
    "v": "в",
    "k": "к",
}


def normalize_course_type(
    cur: sqlite3.Cursor, course_type: str | None, semester_id: int
) -> str | None:
    """Use the database spelling for a course-session type when available."""
    if course_type is None:
        return None
    normalized = COURSE_TYPE_TO_DATABASE.get(course_type.casefold(), course_type)
    if normalized == course_type:
        return course_type

    # Keep compatibility with older databases that stored the Latin spelling.
    for candidate in (normalized, course_type):
        if cur.execute(
            """
            SELECT 1
            FROM course_sessions
            WHERE semester_id = ? AND type = ?
            LIMIT 1
            """,
            (semester_id, candidate),
        ).fetchone():
            return candidate
    return normalized


def existing_weekly_sessions(
    cur: sqlite3.Cursor, semester_id: int
) -> dict[tuple[int, int], int]:
    """Return current weekly-session ids keyed by course session and meeting."""
    rows = cur.execute(
        """
        SELECT ws.id, ws.session_id, ws.meeting_no
        FROM weekly_sessions ws
        JOIN course_sessions cs ON cs.id = ws.session_id
        WHERE cs.semester_id = ?
        """,
        (semester_id,),
    ).fetchall()
    return {(int(row["session_id"]), int(row["meeting_no"])): int(row["id"]) for row in rows}


def next_weekly_session_id(cur: sqlite3.Cursor) -> int:
    """Allocate an id above both live and historical attendance event ids."""
    weekly_id = cur.execute(
        "SELECT COALESCE(MAX(id), 0) FROM weekly_sessions"
    ).fetchone()[0]
    attendance_id = cur.execute(
        """
        SELECT COALESCE(MAX(event_id), 0)
        FROM attendance_records
        WHERE event_kind = 'weekly'
        """
    ).fetchone()[0]
    return max(int(weekly_id), int(attendance_id)) + 1


def resolve_semester_id(cur: sqlite3.Cursor, semester_label: str | None) -> int:
    if not semester_label:
        return get_latest_semester_id(cur)

    parsed = parse_semester_display_name(semester_label)
    if parsed is None:
        raise ValueError(f"Invalid semester label: {semester_label!r}")

    academic_year_start, season = parsed
    row = cur.execute(
        """
        SELECT id
        FROM semesters
        WHERE academic_year_start = ? AND season = ?
        """,
        (academic_year_start, season),
    ).fetchone()
    if row is None:
        raise ValueError(f"Semester not found: {semester_label}")
    return int(row[0])


def create_course_session(
    cur: sqlite3.Cursor,
    teacher_username: str,
    course_code: str,
    course_type: str | None,
    groups: list[str],
    semester_id: int,
) -> int:
    if course_type is None:
        raise ValueError(
            f"cannot create session without course type: {teacher_username} "
            f"{course_code} ({'.'.join(groups)})"
        )

    teacher_row = cur.execute(
        "SELECT id FROM teachers WHERE username = ?", (teacher_username,)
    ).fetchone()
    if teacher_row is None:
        raise ValueError(f"unknown teacher: {teacher_username}")

    course_row = cur.execute(
        "SELECT id FROM courses WHERE code = ?", (course_code,)
    ).fetchone()
    if course_row is None:
        raise ValueError(f"unknown course: {course_code}")

    group_ids: list[int] = []
    for group_name in groups:
        group_row = cur.execute(
            "SELECT id FROM groups WHERE name = ?", (group_name,)
        ).fetchone()
        if group_row is None:
            raise ValueError(f"unknown group: {group_name}")
        group_ids.append(int(group_row[0]))

    cur.execute(
        """
        INSERT INTO course_sessions
            (course_id, teacher_id, semester_id, type, weekly_lessons)
        VALUES (?, ?, ?, ?, 0)
        """,
        (course_row[0], teacher_row[0], semester_id, course_type),
    )
    session_id = int(cur.lastrowid)
    cur.executemany(
        "INSERT INTO session_groups (session_id, group_id) VALUES (?, ?)",
        [(session_id, group_id) for group_id in group_ids],
    )
    return session_id


def resolve_session_id(
    cur: sqlite3.Cursor,
    parsed,
    semester_id: int,
    create_missing: bool = False,
) -> tuple[int, bool]:
    (
        teacher_username,
        groups,
        course_code,
        course_type,
        _day_of_week,
        _start_slot,
        _end_slot,
        _room_code,
    ) = parsed

    database_course_type = normalize_course_type(cur, course_type, semester_id)
    if database_course_type == "o" and course_code.startswith("ment"):
        raise ValueError(f"ignored mentoring session: {teacher_username} {course_code}")
    session_ids = find_session_ids(
        cur,
        teacher_username,
        course_code,
        database_course_type,
        groups,
        semester_id=semester_id,
    )
    if not session_ids:
        if create_missing:
            session_id = create_course_session(
                cur,
                teacher_username,
                course_code,
                database_course_type,
                groups,
                semester_id,
            )
            return session_id, True
        raise ValueError(
            f"unknown session: {teacher_username} {course_code} ({'.'.join(groups)})"
        )
    if len(session_ids) > 1:
        raise ValueError(
            f"ambiguous session: {teacher_username} {course_code} ({'.'.join(groups)})"
        )
    return int(session_ids[0]), False


def parse_special_line(line: str):
    parts = line.strip().split("_")
    if len(parts) != 5:
        return None
    code, day_str, start_raw, end_raw, room_code = parts
    if day_str not in {"pon", "uto", "sre", "cet", "pet", "sub", "ned"}:
        raise ValueError(f"Invalid day: {day_str}")
    try:
        start_slot = int(start_raw)
        end_slot = int(end_raw)
    except ValueError as exc:
        raise ValueError(f"Invalid slot in special timetable row: {line.strip()}") from exc
    if start_slot >= end_slot:
        raise ValueError(f"Invalid slot range in special timetable row: {line.strip()}")
    return code.casefold(), DAY_MAP[day_str], start_slot, end_slot, room_code


def existing_special_sessions(cur: sqlite3.Cursor, semester_id: int) -> dict[str, int]:
    rows = cur.execute(
        "SELECT id, source_key FROM special_weekly_sessions WHERE semester_id = ?",
        (semester_id,),
    ).fetchall()
    return {str(row["source_key"]): int(row["id"]) for row in rows}


def insert_special_weekly_session(cur, parsed, semester_id, source_key, existing_id=None):
    code, day_of_week, start_slot, end_slot, room_code = parsed
    room_id = get_room_id(cur, room_code)
    item = cur.execute(
        "SELECT id FROM special_timetable_items WHERE code = ?", (code,)
    ).fetchone()
    if item is None:
        raise ValueError(f"unknown special timetable code: {code}")
    if existing_id is None:
        cur.execute(
            """
            INSERT INTO special_weekly_sessions
                (item_id, semester_id, room_id, day_of_week, start_slot, end_slot, source_key)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (item[0], semester_id, room_id, day_of_week, start_slot, end_slot, source_key),
        )
        return int(cur.lastrowid)
    cur.execute(
        """
        UPDATE special_weekly_sessions
        SET item_id = ?, room_id = ?, day_of_week = ?, start_slot = ?, end_slot = ?
        WHERE id = ?
        """,
        (item[0], room_id, day_of_week, start_slot, end_slot, existing_id),
    )
    return existing_id


def insert_weekly_session(
    cur: sqlite3.Cursor,
    parsed,
    semester_id: int,
    meeting_no: int,
    create_missing: bool = False,
    weekly_session_id: int | None = None,
) -> tuple[int, bool]:
    (
        teacher_username,
        groups,
        course_code,
        course_type,
        day_of_week,
        start_slot,
        end_slot,
        room_code,
    ) = parsed

    room_id = get_room_id(cur, room_code)
    session_id, created = resolve_session_id(
        cur,
        parsed,
        semester_id,
        create_missing=create_missing,
    )

    existing_row = None
    if weekly_session_id is not None:
        existing_row = cur.execute(
            "SELECT 1 FROM weekly_sessions WHERE id = ?",
            (weekly_session_id,),
        ).fetchone()

    if weekly_session_id is None or existing_row is None:
        cur.execute(
            """
            INSERT INTO weekly_sessions
                (id, session_id, meeting_no, room_id, day_of_week, start_slot, end_slot)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                weekly_session_id,
                session_id,
                meeting_no,
                room_id,
                day_of_week,
                start_slot,
                end_slot,
            ),
        )
        weekly_session_id = int(weekly_session_id or cur.lastrowid)
    else:
        cur.execute(
            """
            UPDATE weekly_sessions
            SET session_id = ?, meeting_no = ?, room_id = ?, day_of_week = ?,
                start_slot = ?, end_slot = ?
            WHERE id = ?
            """,
            (
                session_id,
                meeting_no,
                room_id,
                day_of_week,
                start_slot,
                end_slot,
                weekly_session_id,
            ),
        )
    if created:
        cur.execute(
            "UPDATE course_sessions SET weekly_lessons = ? WHERE id = ?",
            (meeting_no, session_id),
        )
    return weekly_session_id, created


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Synchronize timetable entries for a given semester."
    )
    parser.add_argument("database", help="SQLite database path")
    parser.add_argument("source_file", help="Text file with timetable lines")
    parser.add_argument(
        "--semester",
        help="Semester display name like 2026/27. јесењи. Defaults to the latest semester.",
    )
    parser.add_argument(
        "--create-missing-sessions",
        action="store_true",
        help="Create unambiguous course sessions when the teacher, course, type, and groups exist.",
    )
    args = parser.parse_args(argv)

    source_path = Path(args.source_file)
    if not source_path.exists():
        print(f"ERROR: source file does not exist: {source_path}")
        return 2

    conn = sqlite3.connect(args.database)
    conn.row_factory = sqlite3.Row

    imported_rows = 0
    skipped_rows = 0
    seen_entries: set[tuple] = set()
    meeting_counts: dict[tuple, int] = {}

    try:
        mydb.ensure_timetable_revision_schema(conn)
        with conn:
            cur = conn.cursor()
            cur.execute("PRAGMA foreign_keys = ON")
            semester_id = resolve_semester_id(cur, args.semester)
            existing_sessions = existing_weekly_sessions(cur, semester_id)
            existing_special = existing_special_sessions(cur, semester_id)
            retained_ids: set[int] = set()
            retained_special_ids: set[int] = set()
            next_id = next_weekly_session_id(cur)

            with source_path.open("r", encoding="utf-8") as handle:
                for index, line in enumerate(handle, start=1):
                    if not line.strip():
                        continue

                    try:
                        special_parsed = parse_special_line(line)
                    except ValueError as exc:
                        skipped_rows += 1
                        print(f"SKIP\trow={index}\treason={exc}")
                        continue
                    if special_parsed is not None:
                        source_key = line.strip()
                        try:
                            special_id = insert_special_weekly_session(
                                cur,
                                special_parsed,
                                semester_id,
                                source_key,
                                existing_special.get(source_key),
                            )
                        except ValueError as exc:
                            skipped_rows += 1
                            print(f"SKIP\trow={index}\treason={exc}")
                            continue
                        retained_special_ids.add(special_id)
                        imported_rows += 1
                        continue

                    try:
                        parsed = parse_line(line)
                    except ValueError as exc:
                        skipped_rows += 1
                        print(f"SKIP\trow={index}\treason={exc}")
                        continue

                    seen_key = (
                        parsed[0],
                        tuple(parsed[1]),
                        *parsed[2:],
                    )
                    if seen_key in seen_entries:
                        skipped_rows += 1
                        print(f"SKIP\trow={index}\treason=duplicate timetable row")
                        continue
                    seen_entries.add(seen_key)

                    session_key = (
                        parsed[0],
                        tuple(parsed[1]),
                        parsed[2],
                        parsed[3],
                        semester_id,
                    )
                    meeting_no = meeting_counts.get(session_key, 0) + 1

                    try:
                        resolved_session_id, created_session = resolve_session_id(
                            cur,
                            parsed,
                            semester_id,
                            create_missing=args.create_missing_sessions,
                        )
                        weekly_session_key = (resolved_session_id, meeting_no)
                        weekly_session_id = existing_sessions.get(weekly_session_key)
                        if weekly_session_id is None:
                            weekly_session_id = next_id
                            next_id += 1
                        weekly_session_id, created = insert_weekly_session(
                            cur,
                            parsed,
                            semester_id,
                            meeting_no,
                            create_missing=args.create_missing_sessions,
                            weekly_session_id=weekly_session_id,
                        )
                        if created_session:
                            cur.execute(
                                "UPDATE course_sessions SET weekly_lessons = ? WHERE id = ?",
                                (meeting_no, resolved_session_id),
                            )
                    except ValueError as exc:
                        skipped_rows += 1
                        print(f"SKIP\trow={index}\treason={exc}")
                        continue

                    meeting_counts[session_key] = meeting_no
                    retained_ids.add(weekly_session_id)
                    imported_rows += 1

            stale_ids = set(existing_sessions.values()) - retained_ids
            for stale_id in stale_ids:
                cur.execute("DELETE FROM weekly_sessions WHERE id = ?", (stale_id,))
            stale_special_ids = set(existing_special.values()) - retained_special_ids
            for stale_id in stale_special_ids:
                cur.execute(
                    "DELETE FROM special_weekly_sessions WHERE id = ?", (stale_id,)
                )

        print(
            f"Synchronized timetable for semester {args.semester or '(latest)'} "
            f"({imported_rows} rows imported, {skipped_rows} rows skipped)"
        )
        return 0
    except Exception as exc:
        print("ERROR:", exc)
        conn.rollback()
        return 1
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
