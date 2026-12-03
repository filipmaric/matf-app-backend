#!/usr/bin/env python3
# Copyright (c) 2026 Filip Marić. See LICENCE.

"""Import course sessions from a workbook or exported CSV into SQLite."""

from __future__ import annotations

import argparse
import csv
import itertools
import re
import sqlite3
import sys
from dataclasses import dataclass
from pathlib import Path

from openpyxl import load_workbook

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from semester_utils import academic_year_label, parse_school_year_start_year, semester_display_name, school_year_semester_ids
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from lib.timetable_common import (
    get_or_create_group,
    normalize_group_name,
    split_composite_group,
)
EXCLUDED_SHEETS = {"Фонд", "Све"}
CSV_TEACHER_USERNAME_FIELDS = ("teacher_username",)
CSV_TEACHER_NAME_FIELDS = ("teacher_name", "teacher")
CSV_COURSE_CODE_FIELDS = ("course_code", "course", "course_code_(subject_code)")
CSV_COURSE_NAME_FIELDS = ("course_name", "course_name_(subject_name)")
CSV_SEMESTER_FIELDS = ("semester_name", "semester_label", "semester", "term")
CSV_TYPE_FIELDS = ("type", "session_type")
CSV_GROUP_FIELDS = ("group_names", "groups")
CSV_WEEKLY_LESSONS_FIELDS = ("weekly_lessons", "weekly_lesson_count", "fond", "fund")
UNKNOWN_TEACHER_NAME = "Непознат наставник"
UNKNOWN_TEACHER_USERNAME = "unknown.teacher"
GROUP_ALIASES = {
    "5mmlk": ("5m", "5l", "5lm"),
    "5mlk": ("5l", "5lm"),
}


@dataclass(frozen=True)
class CourseSessionRow:
    sheet_name: str
    row_number: int
    teacher_name: str
    teacher_username: str
    course_code: str
    course_name: str
    semester_label: str
    session_type: str
    group_names: tuple[str, ...]
    weekly_lessons: float
    is_virtual: bool
    is_hypatia: bool


def normalize_text(value) -> str:
    return " ".join(str(value or "").split())


def parse_weekly_lessons(value) -> float:
    normalized = normalize_text(value).replace(",", ".")
    if not normalized:
        return 0.0
    try:
        weekly_lessons = float(normalized)
    except ValueError:
        return 0.0
    if weekly_lessons < 0:
        return 0.0
    return weekly_lessons


def parse_flag(value) -> bool:
    return normalize_text(value).casefold() in {"1", "да", "da", "yes", "true", "x", "*"}


def row_has_content(row: tuple) -> bool:
    return any(normalize_text(value) for value in row)


def row_dict_has_content(row: dict[str, object]) -> bool:
    return any(normalize_text(value) for value in row.values())


def ensure_schema(conn: sqlite3.Connection, schema_path: Path) -> None:
    has_course_sessions = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'course_sessions'"
    ).fetchone()
    if has_course_sessions:
        return
    if not schema_path.exists():
        raise FileNotFoundError(f"Schema file not found: {schema_path}")
    conn.executescript(schema_path.read_text(encoding="utf-8"))


def record_skip(message: str, *, skipped_file) -> None:
    print(message, file=sys.stderr)
    if skipped_file is not None:
        skipped_file.write(message + "\n")


def clear_semester_schedule(conn: sqlite3.Connection, semester_id: int) -> None:
    cur = conn.cursor()
    cur.execute("PRAGMA foreign_keys = ON;")
    cur.execute(
        """
        DELETE FROM weekly_sessions
        WHERE session_id IN (
            SELECT id FROM course_sessions WHERE semester_id = ?
        )
        """,
        (semester_id,),
    )
    cur.execute(
        "DELETE FROM session_groups WHERE session_id IN (SELECT id FROM course_sessions WHERE semester_id = ?)",
        (semester_id,),
    )
    cur.execute(
        "DELETE FROM course_sessions WHERE semester_id = ?",
        (semester_id,),
    )


def split_group_names(value: str) -> tuple[str, ...]:
    names: list[str] = []
    for raw_part in re.split(r"[;,|]", normalize_text(value)):
        part = normalize_group_name(raw_part)
        if part and part not in names:
            names.append(part)
    return tuple(names)


def find_column(headers: tuple[str, ...], predicate) -> int | None:
    for index, header in enumerate(headers, start=1):
        if predicate(header):
            return index
    return None


def lookup_id(cur: sqlite3.Cursor, table: str, column: str, value: str) -> int | None:
    row = cur.execute(
        f"SELECT id FROM {table} WHERE trim({column}) = ?",
        (value,),
    ).fetchone()
    return int(row[0]) if row is not None else None


def lookup_teacher_id(
    cur: sqlite3.Cursor, teacher_username: str, teacher_name: str
) -> int | None:
    if teacher_username:
        teacher_id = lookup_id(cur, "teachers", "username", teacher_username)
        if teacher_id is not None:
            return teacher_id
    if not teacher_name:
        return None

    name_parts = normalize_text(teacher_name).split()
    name_candidates = [" ".join(name_parts)]
    if len(name_parts) >= 3:
        name_candidates.append(f"{name_parts[0]} {name_parts[-1]}")
        name_candidates.extend(" ".join(pair) for pair in itertools.combinations(name_parts, 2))
    for candidate in dict.fromkeys(name_candidates):
        teacher_id = lookup_id(cur, "teachers", "name", candidate)
        if teacher_id is not None:
            return teacher_id
    return None


def ensure_groups(cur: sqlite3.Cursor, group_names: set[str]) -> None:
    for group_name in sorted(group_names, key=normalize_group_name):
        get_or_create_group(cur, group_name)


def _group_tokens(cur: sqlite3.Cursor) -> set[str]:
    tokens = {"af", "ai", "i", "l", "lm", "m", "o", "p", "r", "s"}
    for row in cur.execute("SELECT module FROM groups WHERE module IS NOT NULL"):
        for value in re.split(r"[,;/]", row[0] or ""):
            token = normalize_group_name(value)
            if not token:
                continue
            tokens.add(token)
            if token.startswith("m") and len(token) > 1:
                tokens.add(token[1:])
    return tokens


def expand_group_names(cur: sqlite3.Cursor, group_names: tuple[str, ...]) -> tuple[str, ...]:
    """Expand compact group labels into the atomic groups used by enrollments."""
    known_groups = {
        normalize_group_name(row[0])
        for row in cur.execute("SELECT name FROM groups")
        if normalize_group_name(row[0])
    }
    tokens = _group_tokens(cur)

    def expand_one(group_name: str, ancestors: frozenset[str]) -> tuple[str, ...]:
        normalized = normalize_group_name(group_name)
        if not normalized or normalized in ancestors:
            return (normalized,) if normalized else ()
        components = split_composite_group(
            normalized,
            known_groups,
            tokens,
            aliases=GROUP_ALIASES,
        )
        if components is None:
            # Some legitimate atomic groups do not carry a known module token,
            # for example 2a15 or 3bf. Keep those as atomic labels; recognized
            # composite spellings are expanded before this branch.
            return (normalized,)
        if components == (normalized,):
            return (normalized,)
        expanded_components: list[str] = []
        next_ancestors = ancestors | {normalized}
        for component in components:
            for expanded_component in expand_one(component, next_ancestors):
                if expanded_component and expanded_component not in expanded_components:
                    expanded_components.append(expanded_component)
        return tuple(expanded_components)

    expanded: list[str] = []
    for group_name in group_names:
        for component in expand_one(group_name, frozenset()):
            if component and component not in expanded:
                expanded.append(component)
    return tuple(expanded)


def ensure_unknown_teacher(cur: sqlite3.Cursor) -> int:
    """Return the placeholder teacher used for unresolved workbook labels."""
    row = cur.execute(
        "SELECT id FROM teachers WHERE username = ?",
        (UNKNOWN_TEACHER_USERNAME,),
    ).fetchone()
    if row is not None:
        return int(row[0])

    cur.execute(
        """
        INSERT INTO teachers (name, username)
        VALUES (?, ?)
        """,
        (UNKNOWN_TEACHER_NAME, UNKNOWN_TEACHER_USERNAME),
    )
    return int(cur.lastrowid)


def lookup_course(cur: sqlite3.Cursor, course_code: str) -> tuple[int, int] | None:
    row = cur.execute(
        "SELECT id, semester FROM courses WHERE trim(code) = ?",
        (course_code,),
    ).fetchone()
    if row is None:
        return None
    return int(row[0]), int(row[1])


def ensure_course_for_session(
    cur: sqlite3.Cursor, course_code: str, course_name: str, semester_id: int
) -> tuple[int, int]:
    """Create a course row for a new flat Hypatia session code if needed."""
    name = normalize_text(course_name) or course_code
    row = cur.execute(
        "SELECT id, semester FROM courses WHERE code = ?",
        (course_code,),
    ).fetchone()
    if row is not None:
        return int(row[0]), int(row[1])
    cur.execute(
        "INSERT INTO courses (name, code, semester) VALUES (?, ?, ?)",
        (name, course_code, semester_id),
    )
    return int(cur.lastrowid), semester_id


def resolve_semester_term(raw_value: str) -> str | None:
    value = normalize_text(raw_value).casefold()
    if not value:
        return None
    if any(token in value for token in ("јесењ", "jesenj", "fall", "autumn")):
        return "јесењи"
    if any(token in value for token in ("пролећ", "prolec", "spring")):
        return "пролећни"
    return None


def resolve_semester_name(cur: sqlite3.Cursor, academic_year: str, raw_value: str) -> str | None:
    value = normalize_text(raw_value)
    if not value:
        return None

    start_year = parse_school_year_start_year(academic_year)
    if start_year is None:
        return None

    semester_term = resolve_semester_term(value)
    if semester_term is None:
        return None
    return semester_display_name(start_year, semester_term)


def expected_course_semester(cur: sqlite3.Cursor, academic_year: str, semester_name: str) -> int | None:
    normalized = normalize_text(semester_name).casefold()
    if "јесењ" in normalized:
        fall_semester_id, _ = school_year_semester_ids(cur, academic_year)
        return fall_semester_id
    if "пролећ" in normalized:
        _, spring_semester_id = school_year_semester_ids(cur, academic_year)
        return spring_semester_id
    return None


def pick_csv_value(row: dict[str, object], *field_names: str) -> str:
    for field_name in field_names:
        value = normalize_text(row.get(field_name))
        if value:
            return value
    return ""


def load_workbook_rows(workbook_path: Path) -> list[CourseSessionRow]:
    workbook = load_workbook(workbook_path, data_only=True, read_only=True)
    rows: list[CourseSessionRow] = []

    for sheet_name in workbook.sheetnames:
        if sheet_name in EXCLUDED_SHEETS:
            continue
        ws = workbook[sheet_name]
        header_row = next(ws.iter_rows(min_row=1, max_row=1, values_only=True), ())
        headers = tuple(normalize_text(value).casefold() for value in header_row)
        type_col = find_column(headers, lambda header: header == "тип")
        weekly_lessons_col = find_column(headers, lambda header: header == "фонд")
        groups_cols = [
            index
            for index, header in enumerate(headers, start=1)
            if "групе" in header
        ]

        for row_number, row in enumerate(ws.iter_rows(min_row=2, values_only=True), start=2):
            if not row_has_content(row):
                continue
            teacher_name = normalize_text(row[0] if len(row) > 0 else None)
            course_code = normalize_text(row[1] if len(row) > 1 else None)
            semester_label = normalize_text(row[3] if len(row) > 3 else None)
            session_type = normalize_text(row[type_col - 1] if type_col and len(row) >= type_col else None)
            weekly_lessons = parse_weekly_lessons(
                row[weekly_lessons_col - 1]
                if weekly_lessons_col and len(row) >= weekly_lessons_col
                else None
            )
            group_names: list[str] = []
            for groups_col in groups_cols:
                if len(row) < groups_col:
                    continue
                for group_name in split_group_names(row[groups_col - 1]):
                    if group_name not in group_names:
                        group_names.append(group_name)

            rows.append(
                CourseSessionRow(
                    sheet_name=sheet_name,
                    row_number=row_number,
                    teacher_name=teacher_name,
                    teacher_username="",
                    course_code=course_code,
                    course_name=normalize_text(row[2] if len(row) > 2 else None),
                    semester_label=semester_label,
                    session_type=session_type,
                    group_names=tuple(group_names),
                    weekly_lessons=weekly_lessons,
                    is_virtual=False,
                    is_hypatia=False,
                )
            )

    return rows


def load_csv_rows(csv_path: Path) -> list[CourseSessionRow]:
    rows: list[CourseSessionRow] = []
    with csv_path.open(encoding="utf-8-sig", newline="") as handle:
        sample = handle.read(8192)
        handle.seek(0)
        try:
            dialect = csv.Sniffer().sniff(sample, delimiters=",\t;")
        except csv.Error:
            dialect = csv.excel_tab if "\t" in sample.splitlines()[0] else csv.excel
        reader = csv.DictReader(handle, dialect=dialect)
        if reader.fieldnames is None:
            return rows

        fieldnames = {normalize_text(name).casefold() for name in reader.fieldnames}
        is_hypatia = "course_code_(subject_code)" in fieldnames
        aliases_present = {
            "teacher": any(name in fieldnames for name in CSV_TEACHER_NAME_FIELDS)
            or any(name in fieldnames for name in CSV_TEACHER_USERNAME_FIELDS),
            "course_code": any(name in fieldnames for name in CSV_COURSE_CODE_FIELDS),
            "semester_name": any(name in fieldnames for name in CSV_SEMESTER_FIELDS),
            "type": any(name in fieldnames for name in CSV_TYPE_FIELDS),
            "group_names": any(name in fieldnames for name in CSV_GROUP_FIELDS),
        }
        if not all(aliases_present.values()):
            missing = sorted(name for name, present in aliases_present.items() if not present)
            raise ValueError(
                "CSV input does not contain the expected course-session columns: "
                f"{', '.join(missing)}"
            )

        for row_number, row in enumerate(reader, start=2):
            if not row_dict_has_content(row):
                continue
            rows.append(
                CourseSessionRow(
                    sheet_name=csv_path.stem,
                    row_number=row_number,
                    teacher_name=pick_csv_value(row, *CSV_TEACHER_NAME_FIELDS),
                    teacher_username=pick_csv_value(row, *CSV_TEACHER_USERNAME_FIELDS),
                    course_code=pick_csv_value(row, *CSV_COURSE_CODE_FIELDS),
                    course_name=pick_csv_value(row, *CSV_COURSE_NAME_FIELDS),
                    semester_label=pick_csv_value(row, *CSV_SEMESTER_FIELDS),
                    session_type=pick_csv_value(row, *CSV_TYPE_FIELDS),
                    group_names=split_group_names(pick_csv_value(row, *CSV_GROUP_FIELDS)),
                    weekly_lessons=parse_weekly_lessons(
                        pick_csv_value(row, *CSV_WEEKLY_LESSONS_FIELDS)
                    ),
                    is_virtual=parse_flag(row.get("virtual_course_(*_course)")),
                    is_hypatia=is_hypatia,
                )
            )
    return rows


def load_rows(source_path: Path) -> list[CourseSessionRow]:
    suffix = source_path.suffix.lower()
    if suffix == ".csv":
        return load_csv_rows(source_path)
    return load_workbook_rows(source_path)


def plan_rows(
    cur: sqlite3.Cursor,
    academic_year: str,
    rows: list[CourseSessionRow],
    *,
    skipped_file=None,
) -> tuple[dict[int, list[CourseSessionRow]], dict[int, str], int, int]:
    planned_rows: dict[int, list[CourseSessionRow]] = {}
    semester_names_by_id: dict[int, str] = {}
    selected_rows = 0
    skipped_rows = 0

    for row in rows:
        problems: list[str] = []

        teacher_identifier = row.teacher_username or row.teacher_name
        if not teacher_identifier:
            problems.append("missing teacher")
        if not row.course_code:
            problems.append("missing course code")
        if not row.session_type:
            problems.append("missing type")
        if not row.group_names:
            problems.append("missing groups")

        semester_name = resolve_semester_name(cur, academic_year, row.semester_label)
        if semester_name is None:
            problems.append(f"unknown semester label: {row.semester_label or '<empty>'}")

        if problems:
            record_skip(
                f"SKIP\tsheet={row.sheet_name}\trow={row.row_number}\treason={'; '.join(problems)}",
                skipped_file=skipped_file,
            )
            skipped_rows += 1
            continue

        semester_term = resolve_semester_term(semester_name)
        start_year = parse_school_year_start_year(academic_year)
        if start_year is None or semester_term is None:
            semester_id = None
        else:
            row_match = cur.execute(
                """
                SELECT id
                FROM semesters
                WHERE academic_year_start = ? AND season = ?
                """,
                (start_year, semester_term),
            ).fetchone()
            semester_id = int(row_match[0]) if row_match is not None else None

        if semester_id is None:
            record_skip(
                f"SKIP\tsheet={row.sheet_name}\trow={row.row_number}\treason=unknown semester: {semester_name}",
                skipped_file=skipped_file,
            )
            skipped_rows += 1
            continue

        planned_rows.setdefault(semester_id, []).append(row)
        semester_names_by_id[semester_id] = semester_name
        selected_rows += 1

    return planned_rows, semester_names_by_id, selected_rows, skipped_rows


def import_rows(
    cur: sqlite3.Cursor,
    rows: list[CourseSessionRow],
    semester_id: int,
    semester_name: str,
    academic_year: str,
    *,
    skipped_file=None,
    preserve_existing=False,
) -> tuple[int, int, int, int]:
    imported_sessions = 0
    imported_group_links = 0
    updated_teachers = 0
    skipped_rows = 0
    seen_keys: set[tuple[int, int, int, str, tuple[int, ...]]] = set()
    target_course_semester = expected_course_semester(cur, academic_year, semester_name)

    course_cache: dict[str, tuple[int, int] | None] = {}
    teacher_cache: dict[tuple[str, str], int] = {}
    expanded_group_cache: dict[tuple[str, ...], tuple[str, ...]] = {}
    group_id_by_name = {
        normalize_group_name(row[1]): int(row[0])
        for row in cur.execute("SELECT id, name FROM groups")
        if normalize_group_name(row[1])
    }

    def cached_expand_group_names(group_names: tuple[str, ...]) -> tuple[str, ...]:
        cached = expanded_group_cache.get(group_names)
        if cached is None:
            cached = expand_group_names(cur, group_names)
            expanded_group_cache[group_names] = cached
        return cached

    existing_by_course_type: dict[tuple[int, str], list[dict[str, object]]] = {}
    if preserve_existing:
        existing_rows = cur.execute(
            """
            SELECT cs.id, cs.course_id, cs.type, cs.teacher_id,
                   sg.group_id, g.name
            FROM course_sessions cs
            LEFT JOIN session_groups sg ON sg.session_id = cs.id
            LEFT JOIN groups g ON g.id = sg.group_id
            WHERE cs.semester_id = ?
            ORDER BY cs.id
            """,
            (semester_id,),
        ).fetchall()
        candidates_by_id: dict[int, dict[str, object]] = {}
        for existing_row in existing_rows:
            session_id = int(existing_row[0])
            candidate = candidates_by_id.setdefault(
                session_id,
                {
                    "id": session_id,
                    "course_id": int(existing_row[1]),
                    "type": existing_row[2],
                    "teacher_id": int(existing_row[3]),
                    "raw_group_ids": set(),
                    "raw_group_names": [],
                },
            )
            if existing_row[4] is not None:
                candidate["raw_group_ids"].add(int(existing_row[4]))
                candidate["raw_group_names"].append(existing_row[5])

        for candidate in candidates_by_id.values():
            raw_group_names = tuple(candidate["raw_group_names"])
            expanded_names = cached_expand_group_names(raw_group_names)
            candidate["expanded_group_ids"] = {
                group_id_by_name[name]
                for name in expanded_names
                if name in group_id_by_name
            }
            existing_by_course_type.setdefault(
                (candidate["course_id"], candidate["type"]), []
            ).append(candidate)

    for row in rows:
        problems: list[str] = []
        teacher_identifier = row.teacher_username or row.teacher_name

        if not teacher_identifier:
            problems.append("missing teacher")
        if not row.course_code:
            problems.append("missing course code")
        if not row.session_type:
            problems.append("missing type")
        if not row.group_names:
            problems.append("missing groups")

        if problems:
            record_skip(
                f"SKIP\tsheet={row.sheet_name}\trow={row.row_number}\treason={'; '.join(problems)}",
                skipped_file=skipped_file,
            )
            skipped_rows += 1
            continue

        if row.course_code not in course_cache:
            course_cache[row.course_code] = lookup_course(cur, row.course_code)
        course_row = course_cache[row.course_code]
        if course_row is None:
            course_id, course_semester = ensure_course_for_session(
                cur, row.course_code, row.course_name, semester_id
            )
            course_cache[row.course_code] = (course_id, course_semester)
        else:
            course_id, course_semester = course_row
            if target_course_semester is None:
                problems.append(f"unsupported semester: {semester_name}")
            elif (
                course_semester != target_course_semester
                and not row.is_virtual
                and not row.is_hypatia
            ):
                problems.append(
                    f"semester mismatch for course {row.course_code}: "
                    f"course semester={course_semester}, row semester={target_course_semester}"
                )

        teacher_key = (row.teacher_username, row.teacher_name)
        if teacher_key not in teacher_cache:
            teacher_id = lookup_teacher_id(cur, row.teacher_username, row.teacher_name)
            if teacher_id is None:
                teacher_id = ensure_unknown_teacher(cur)
            teacher_cache[teacher_key] = teacher_id
        teacher_id = teacher_cache[teacher_key]

        expanded_group_names = cached_expand_group_names(row.group_names)
        group_ids: list[int] = []
        missing_groups: list[str] = []
        for group_name in expanded_group_names:
            group_id = group_id_by_name.get(group_name)
            if group_id is None:
                group_id = get_or_create_group(cur, group_name)
                group_id_by_name[group_name] = int(group_id)
            if group_id is None:
                missing_groups.append(group_name)
                continue
            if group_id not in group_ids:
                group_ids.append(group_id)
        if missing_groups:
            problems.append(f"unknown groups: {', '.join(missing_groups)}")

        if problems:
            print(
                f"SKIP\tsheet={row.sheet_name}\trow={row.row_number}\treason={'; '.join(problems)}",
                file=sys.stderr,
            )
            skipped_rows += 1
            continue

        session_key = (
            course_id,
            teacher_id,
            semester_id,
            row.session_type,
            tuple(group_ids),
        )
        if session_key in seen_keys:
            print(
                f"SKIP\tsheet={row.sheet_name}\trow={row.row_number}\treason=duplicate session",
                file=sys.stderr,
            )
            skipped_rows += 1
            continue
        seen_keys.add(session_key)

        if preserve_existing:
            wanted_groups = set(group_ids)
            candidates = existing_by_course_type.get(
                (course_id, row.session_type), []
            )
            matching_rows = [
                candidate
                for candidate in candidates
                if candidate["expanded_group_ids"] == wanted_groups
            ]

            same_teacher_rows = [
                row_data for row_data in matching_rows if row_data["teacher_id"] == teacher_id
            ]
            if same_teacher_rows:
                matching_rows = same_teacher_rows[:1]
            elif len(matching_rows) > 1:
                # Multiple different teachers match the same course/type/groups;
                # do not guess which existing session should be reassigned.
                matching_rows = []

            if len(matching_rows) == 1:
                existing_session = matching_rows[0]
                existing_session_id = existing_session["id"]
                existing_teacher_id = existing_session["teacher_id"]
                if existing_teacher_id != teacher_id:
                    cur.execute(
                        "UPDATE course_sessions SET teacher_id = ? WHERE id = ?",
                        (teacher_id, existing_session_id),
                    )
                    updated_teachers += 1

                existing_groups = existing_session["raw_group_ids"]
                if existing_groups != wanted_groups:
                    cur.execute(
                        "DELETE FROM session_groups WHERE session_id = ?",
                        (existing_session_id,),
                    )
                    for group_id in sorted(wanted_groups):
                        cur.execute(
                            "INSERT INTO session_groups (session_id, group_id) VALUES (?, ?)",
                            (existing_session_id, group_id),
                        )
                    existing_session["raw_group_ids"] = set(wanted_groups)
                continue

        cur.execute(
            """
            INSERT INTO course_sessions
                (course_id, teacher_id, semester_id, type, weekly_lessons)
            VALUES (?, ?, ?, ?, ?)
            """,
            (course_id, teacher_id, semester_id, row.session_type, row.weekly_lessons),
        )
        session_id = int(cur.lastrowid)
        imported_sessions += 1

        for group_id in group_ids:
            cur.execute(
                """
                INSERT INTO session_groups (session_id, group_id)
                VALUES (?, ?)
                """,
                (session_id, group_id),
            )
            imported_group_links += 1
        if preserve_existing:
            existing_by_course_type.setdefault(
                (course_id, row.session_type), []
            ).append(
                {
                    "id": session_id,
                    "course_id": course_id,
                    "type": row.session_type,
                    "teacher_id": teacher_id,
                    "raw_group_ids": set(group_ids),
                    "raw_group_names": list(expanded_group_names),
                    "expanded_group_ids": set(group_ids),
                }
            )

    return imported_sessions, imported_group_links, updated_teachers, skipped_rows


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="Import course sessions from a workbook or exported CSV into a SQLite database."
    )
    parser.add_argument(
        "--year",
        required=True,
        help="School year start year like 2026",
    )
    parser.add_argument(
        "--source",
        "--workbook",
        dest="source",
        required=True,
        help="Path to the podela workbook (.xlsx) or exported CSV",
    )
    parser.add_argument(
        "--database",
        required=True,
        help="SQLite database path",
    )
    parser.add_argument(
        "--schema",
        required=True,
        help="Path to backend/schema.sql used when the database is empty",
    )
    parser.add_argument(
        "--failed-rows-file",
        default=None,
        help="Write skipped rows to this file in addition to stderr",
    )
    parser.add_argument(
        "--preserve-existing",
        action="store_true",
        help="Merge sessions without deleting existing timetable or attendance-linked sessions",
    )
    args = parser.parse_args(argv)

    source_path = Path(args.source)
    database_path = Path(args.database)
    schema_path = Path(args.schema)

    if not source_path.exists():
        print(f"Source file not found: {source_path}", file=sys.stderr)
        return 2

    start_year = parse_school_year_start_year(args.year)
    if start_year is None:
        print(f"Invalid year: {args.year!r}", file=sys.stderr)
        return 2

    rows = load_rows(source_path)
    if not rows:
        print("No course session rows found.", file=sys.stderr)
        return 1

    database_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(database_path)
    skipped_file_handle = None
    try:
        if args.failed_rows_file:
            failed_rows_path = Path(args.failed_rows_file)
            failed_rows_path.parent.mkdir(parents=True, exist_ok=True)
            skipped_file_handle = failed_rows_path.open("w", encoding="utf-8")
        conn.execute("PRAGMA foreign_keys = ON;")
        ensure_schema(conn, schema_path)
        with conn:
            cur = conn.cursor()
            planned_rows, semester_names_by_id, selected_rows, skipped_rows = plan_rows(
                cur,
                start_year,
                rows,
                skipped_file=skipped_file_handle,
            )
            atomic_group_names = {
                atomic_group_name
                for semester_rows in planned_rows.values()
                for row in semester_rows
                for atomic_group_name in expand_group_names(cur, row.group_names)
            }
            ensure_groups(cur, atomic_group_names)
            if not args.preserve_existing:
                for semester_id in sorted(planned_rows):
                    clear_semester_schedule(conn, semester_id)

            imported_sessions = 0
            imported_group_links = 0
            updated_teachers = 0
            semester_summaries: list[tuple[str, int, int, int]] = []
            for semester_id in sorted(planned_rows):
                semester_rows = planned_rows[semester_id]
                semester_name = semester_names_by_id[semester_id]
                semester_imported_sessions, semester_imported_group_links, semester_updated_teachers, semester_skipped = (
                    import_rows(
                        cur,
                    semester_rows,
                    semester_id,
                    semester_name,
                    start_year,
                    skipped_file=skipped_file_handle,
                        preserve_existing=args.preserve_existing,
                )
                )
                imported_sessions += semester_imported_sessions
                imported_group_links += semester_imported_group_links
                updated_teachers += semester_updated_teachers
                skipped_rows += semester_skipped
                semester_summaries.append(
                    (
                        semester_name,
                        semester_imported_sessions,
                        semester_imported_group_links,
                        semester_skipped,
                    )
                )
    except Exception as exc:
        conn.rollback()
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    finally:
        if skipped_file_handle is not None:
            skipped_file_handle.close()
        conn.close()

    print(f"YEAR={start_year}")
    print(f"ACADEMIC_YEAR={academic_year_label(start_year)}")
    print(f"ROWS={len(rows)}")
    print(f"SELECTED={selected_rows}")
    for semester_name, semester_imported_sessions, semester_imported_group_links, semester_skipped in semester_summaries:
        print(f"SEMESTER={semester_name}")
        print(f"IMPORTED={semester_imported_sessions}")
        print(f"SESSION_GROUPS={semester_imported_group_links}")
        print(f"SKIPPED={semester_skipped}")
    print(f"TOTAL_IMPORTED={imported_sessions}")
    print(f"TOTAL_SESSION_GROUPS={imported_group_links}")
    print(f"TOTAL_TEACHER_UPDATES={updated_teachers}")
    print(f"TOTAL_SKIPPED={skipped_rows}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
