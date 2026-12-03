#!/usr/bin/env python3
# Copyright (c) 2026 Filip Marić. See LICENCE.

"""Import student enrollments from a CSV file."""

from __future__ import annotations

import argparse
import csv
import re
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import db as mydb
from scripts.lib.timetable_common import normalize_group_name, split_composite_group
from semester_utils import (
    academic_year_label,
    parse_academic_year_label,
    parse_school_year_start_year,
    parse_semester_display_name,
    semester_id_for_academic_year_and_season,
)


REQUIRED_HEADERS = {
    "student_username",
    "subject_code",
    "subject_accreditation",
    "subject_module",
    "group_name",
}

SEMESTER_ALIASES = {
    "1": "јесењи",
    "јесењи": "јесењи",
    "jesenji": "јесењи",
    "fall": "јесењи",
    "autumn": "јесењи",
    "2": "пролећни",
    "пролећни": "пролећни",
    "prolecni": "пролећни",
    "spring": "пролећни",
}

HYPATIA_MODULE_RE = re.compile(r"^[12]([А-ЯЂЈЉЊЋЏ]+)\.(\d{2})$", re.IGNORECASE)
SPECIAL_HYPATIA_MODULE_RE = re.compile(r"^(ЕМ\s*-\s*МАСС)\.(\d{2})$", re.IGNORECASE)
UNSUPPORTED_HYPATIA_SUBJECT_CODES = {
    "МАСС1.07",
    "МАСС1.08",
    "МАССИ2.02",
    "МАССИ2.03",
    "МАССИ2.04",
    "МАССИ2.09",
}
VIRTUAL_COLUMN = "virtual_course_(*_course)"
GROUP_ALIASES = {
    "5mmlk": ("5m", "5l", "5lm"),
    "5mlk": ("5l", "5lm"),
}


def _normalize(value):
    return (value or "").strip()


def _parse_virtual_flag(value):
    normalized = _normalize(value).casefold()
    if not normalized:
        return 0
    if normalized in {"1", "da", "да", "јесте", "yes", "true", "x", "*"}:
        return 1
    if normalized in {"0", "ne", "не", "није", "no", "false"}:
        return 0
    raise ValueError(f"invalid virtual flag: {value!r}")


def _record_skip(row_number, reason):
    print(f"SKIP\trow={row_number}\treason={reason}", file=sys.stderr)


def _resolve_student_username(cur, raw_value):
    value = _normalize(raw_value)
    if not value:
        raise ValueError("student_username is required")
    row = cur.execute(
        "SELECT username FROM students WHERE username = ?",
        (value,),
    ).fetchone()
    if row is None:
        raise ValueError(f"unknown student {value}")
    return row[0]


def _resolve_student_index(cur, username):
    row = cur.execute(
        "SELECT student_index FROM students WHERE username = ?",
        (username,),
    ).fetchone()
    return row[0] if row is not None else ""


def _resolve_academic_year(value):
    start_year = parse_school_year_start_year(value)
    if start_year is None:
        start_year = parse_academic_year_label(value)
    if start_year is None:
        raise ValueError(f"Invalid academic year: {value!r}")
    return academic_year_label(start_year)


def _resolve_semester(value):
    normalized = _normalize(value).casefold()
    if normalized == "all":
        return ("јесењи", "пролећни")
    season = SEMESTER_ALIASES.get(normalized)
    if season is None:
        raise ValueError(f"Invalid semester: {value!r}")
    return (season,)


def _resolve_subject_id(cur, code, accreditation, module):
    code_value = _normalize(code)
    accreditation_value = _normalize(accreditation)
    module_value = _normalize(module)
    if not code_value:
        raise ValueError("subject_code is required")
    if not accreditation_value:
        raise ValueError("subject_accreditation is required")
    if not module_value:
        raise ValueError("subject_module is required")

    hypatia_module = HYPATIA_MODULE_RE.fullmatch(module_value)
    if hypatia_module is not None:
        if not accreditation_value.isdigit() or int(accreditation_value) % 100 != int(hypatia_module[2]):
            raise ValueError(
                f"module {module_value} does not match accreditation {accreditation_value}"
            )
        module_value = hypatia_module[1]

    rows = cur.execute(
        """
        SELECT id
        FROM subjects
        WHERE code = ?
          AND lower(trim(CAST(accreditation AS TEXT))) = lower(trim(?))
          AND lower(trim(module)) = lower(trim(?))
        ORDER BY id
        """,
        (code_value, accreditation_value, module_value),
    ).fetchall()
    subject_ids = [int(row[0]) for row in rows]
    if not subject_ids:
        raise ValueError(
            f"unknown subject: code={code_value} accreditation={accreditation_value} module={module_value}"
        )
    if len(subject_ids) > 1:
        raise ValueError(
            f"ambiguous subject: code={code_value} accreditation={accreditation_value} module={module_value}"
        )
    return subject_ids[0]


def _canonical_module(value):
    module = _normalize(value)
    match = HYPATIA_MODULE_RE.fullmatch(module)
    if match:
        return match.group(1)
    match = SPECIAL_HYPATIA_MODULE_RE.fullmatch(module)
    return match.group(1) if match else module


def _group_module_matches(group_name, group_module, subject_module):
    wanted = normalize_group_name(subject_module)
    if not wanted:
        return True
    modules = {
        normalize_group_name(part)
        for part in re.split(r"[,;/]", _normalize(group_module))
        if normalize_group_name(part)
    }
    if wanted in modules:
        return True

    # Existing databases may store the short module letter in groups.module,
    # while the CSV uses Hypatia's full module code. The group suffix is the
    # authoritative spelling for that case, for example 5lm -> МЛМ.
    suffix = re.sub(r"^\d+", "", normalize_group_name(group_name))
    wanted_suffix = wanted[1:] if wanted.startswith("m") and len(wanted) > 1 else wanted
    if not modules and suffix.startswith("o"):
        return True
    return bool(wanted_suffix and suffix.startswith(wanted_suffix))


def _group_tokens(cur):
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


def _build_group_context(cur):
    rows = cur.execute(
        "SELECT id, name, study_year, module, accreditation FROM groups"
    ).fetchall()
    by_name = {normalize_group_name(row["name"]): row for row in rows}
    return by_name, set(by_name), _group_tokens(cur)


def _resolve_group_id(
    cur,
    raw_value,
    *,
    subject_module="",
    subject_accreditation="",
    subject_year="",
    student_atomic_groups="",
    student_index="",
    group_context=None,
):
    value = _normalize(raw_value)
    if not value:
        raise ValueError("group_name is required")
    normalized_value = normalize_group_name(value)
    if group_context is None:
        group_context = _build_group_context(cur)
    by_name, known_names, group_tokens = group_context
    atomic_from_row = {
        normalize_group_name(part)
        for part in re.split(r"[,;|]", student_atomic_groups or "")
        if normalize_group_name(part)
    }
    candidates = split_composite_group(
        normalized_value,
        known_names,
        group_tokens,
        aliases=GROUP_ALIASES,
    )
    if candidates is None:
        if normalized_value in by_name:
            candidates = (normalized_value,)
        else:
            raise ValueError(f"unknown or ambiguous group {value}")

    # Composite labels often omit the accreditation suffix, while the
    # student's atomic-group list contains it (for example 4МРЛ -> 4r15).
    # Add those concrete atomic names before applying module/accreditation
    # filtering.
    expanded_candidates = list(candidates)
    for candidate in candidates:
        for atomic_name in sorted(atomic_from_row):
            suffix = atomic_name[len(candidate):] if atomic_name.startswith(candidate) else ""
            if suffix.startswith(("15", "17", "19", "22")):
                expanded_candidates.append(atomic_name)
    candidates = tuple(dict.fromkeys(expanded_candidates))

    requested_accreditation = _normalize(subject_accreditation)
    requested_module = _canonical_module(subject_module)
    requested_year = _normalize(subject_year)
    requested_year_value = (
        int(requested_year) if requested_year.isdigit() and int(requested_year) > 0 else None
    )

    matches = []
    for candidate in candidates:
        row = by_name.get(candidate)
        if row is None:
            continue
        if not _group_module_matches(row["name"], row["module"], requested_module):
            continue
        if requested_accreditation and row["accreditation"] not in (
            None,
            "",
            int(requested_accreditation) if requested_accreditation.isdigit() else requested_accreditation,
        ):
            continue
        matches.append(row)

    # subject_year is the course year in the enrollment export.  It is a
    # useful tie-breaker when a composite label contains accredited groups
    # from more than one study year (for example 3r4p224mpr15).
    if requested_year_value is not None:
        year_matches = [
            row for row in matches
            if row["study_year"] in (None, "", requested_year_value)
        ]
        if year_matches:
            matches = year_matches

    if atomic_from_row:
        preferred = [row for row in matches if normalize_group_name(row["name"]) in atomic_from_row]
        if len(preferred) == 1:
            return int(preferred[0]["id"])
        if preferred:
            matches = preferred

    # General first-year groups 1o12 and 1o34 are not distinguishable from
    # the course/module data. Use the numeric part of the student's index as
    # a deterministic fallback: odd -> first group, even -> second group.
    if normalized_value in {"1o12", "1o34"} and len(matches) > 1:
        index_match = re.match(r"\s*(\d+)", _normalize(student_index))
        if index_match:
            pair = ("1o1", "1o2") if normalized_value == "1o12" else ("1o3", "1o4")
            wanted = pair[int(index_match.group(1)) % 2 == 0]
            preferred = [
                row for row in matches
                if normalize_group_name(row["name"]) == wanted
            ]
            if len(preferred) == 1:
                return int(preferred[0]["id"])
    if len(matches) == 1:
        return int(matches[0]["id"])
    if not matches and normalized_value in by_name:
        return int(by_name[normalized_value]["id"])
    if not matches:
        raise ValueError(
            f"no atomic group matches {value}: module={subject_module} "
            f"accreditation={subject_accreditation} year={subject_year}"
        )
    raise ValueError(
        f"ambiguous atomic group {value}: "
        + ", ".join(row["name"] for row in matches)
    )


def _load_desired_rows(csv_path, require_semester_name):
    with csv_path.open("r", encoding="utf-8-sig", newline="") as handle:
        required = REQUIRED_HEADERS | ({"semester_name"} if require_semester_name else set())
        candidates = []
        for delimiter in (",", "\t"):
            handle.seek(0)
            fieldnames = {
                str(name).strip()
                for name in next(csv.reader(handle, delimiter=delimiter), [])
            }
            candidates.append((delimiter, fieldnames))
        delimiter, fieldnames = max(
            candidates, key=lambda candidate: len(required & candidate[1])
        )
        missing = sorted(required - fieldnames)
        if missing:
            raise ValueError(
                f"{csv_path.name} is missing required columns: {', '.join(missing)}"
            )
        handle.seek(0)
        reader = csv.DictReader(handle, delimiter=delimiter)
        return list(reader)


def _resolve_row_semester_id(raw_value, start_year, semester_ids_by_season):
    value = _normalize(raw_value)
    parsed = parse_semester_display_name(value)
    if parsed is not None:
        row_year, season = parsed
        if row_year != start_year:
            raise ValueError(f"semester_name {value!r} is outside the selected academic year")
        season = season.casefold()
    else:
        season = SEMESTER_ALIASES.get(value.casefold())
        if season is None:
            raise ValueError(f"invalid semester_name {value!r}")

    semester_id = semester_ids_by_season.get(season)
    if semester_id is None:
        raise ValueError(f"unknown semester for academic year: {season}")
    return semester_id


def _collect_desired_rows(
    cur,
    rows,
    fixed_semester_id,
    start_year,
    semester_ids_by_season,
    *,
    group_context=None,
    subject_cache=None,
    student_cache=None,
    group_cache=None,
):
    desired_rows = []
    skipped_rows = 0
    ignored_rows = []
    blocked_subject_ids = set()
    seen_semester_ids = set()
    group_context = group_context or _build_group_context(cur)
    subject_cache = subject_cache if subject_cache is not None else {}
    student_cache = student_cache if student_cache is not None else {}
    group_cache = group_cache if group_cache is not None else {}
    for row_number, row in enumerate(rows, start=2):
        subject_id = None
        normalized = {
            str(key).strip(): value
            for key, value in row.items()
            if key is not None
        }
        try:
            semester_id = fixed_semester_id
            if semester_id is None:
                semester_id = _resolve_row_semester_id(
                    normalized.get("semester_name"), start_year, semester_ids_by_season
                )
            seen_semester_ids.add(semester_id)
            subject_code = _normalize(normalized.get("subject_code"))
            accreditation = _normalize(normalized.get("subject_accreditation"))
            module = _normalize(normalized.get("subject_module"))
            is_virtual = _parse_virtual_flag(normalized.get(VIRTUAL_COLUMN))
            if (
                accreditation == "2023"
                and module == "ЕМ - МАСС.23"
                and subject_code in UNSUPPORTED_HYPATIA_SUBJECT_CODES
            ):
                _record_skip(row_number, f"unsupported subject module {module}")
                ignored_rows.append(
                    (_normalize(normalized.get("student_username")), semester_id, subject_code, accreditation)
                )
                continue
            subject_key = (subject_code, accreditation, module)
            subject_result = subject_cache.get(subject_key)
            if subject_result is None:
                try:
                    subject_result = _resolve_subject_id(
                        cur, subject_code, accreditation, module
                    )
                except ValueError as exc:
                    subject_result = ("error", str(exc))
                subject_cache[subject_key] = subject_result
            if isinstance(subject_result, tuple):
                raise ValueError(subject_result[1])
            subject_id = subject_result

            raw_student_username = _normalize(normalized.get("student_username"))
            student_result = student_cache.get(raw_student_username)
            if student_result is None:
                try:
                    student_username = _resolve_student_username(cur, raw_student_username)
                    student_result = (
                        student_username,
                        _resolve_student_index(cur, student_username),
                    )
                except ValueError as exc:
                    student_result = ("error", str(exc))
                student_cache[raw_student_username] = student_result
            if student_result[0] == "error":
                raise ValueError(student_result[1])
            student_username, student_index = student_result

            group_key = (
                _normalize(normalized.get("group_name")),
                module,
                accreditation,
                _normalize(normalized.get("subject_year")),
                _normalize(normalized.get("student_module_atomic_groups")),
                student_index,
            )
            group_result = group_cache.get(group_key)
            if group_result is None:
                try:
                    group_result = _resolve_group_id(
                        cur,
                        normalized.get("group_name"),
                        subject_module=module,
                        subject_accreditation=accreditation,
                        subject_year=normalized.get("subject_year"),
                        student_atomic_groups=normalized.get("student_module_atomic_groups"),
                        student_index=student_index,
                        group_context=group_context,
                    )
                except ValueError as exc:
                    group_result = ("error", str(exc))
                group_cache[group_key] = group_result
            if isinstance(group_result, tuple):
                raise ValueError(group_result[1])
            group_id = group_result
            desired_rows.append(
                (
                    student_username,
                    semester_id,
                    subject_id,
                    group_id,
                    is_virtual,
                )
            )
        except ValueError as exc:
            if "subject_id" in locals() and subject_id is not None:
                blocked_subject_ids.add(subject_id)
            _record_skip(row_number, str(exc))
            skipped_rows += 1
        finally:
            subject_id = None
    return desired_rows, skipped_rows, ignored_rows, blocked_subject_ids, seen_semester_ids


def _existing_keys_for_ignored_rows(cur, ignored_rows):
    protected_keys = set()
    for username, semester_id, code, accreditation in set(ignored_rows):
        rows = cur.execute(
            """
            SELECT se.student_username, se.semester_id, se.subject_id
            FROM student_enrollments se
            JOIN subjects s ON s.id = se.subject_id
            WHERE se.student_username = ? AND se.semester_id = ?
              AND s.code = ? AND CAST(s.accreditation AS TEXT) = ?
            """,
            (username, semester_id, code, accreditation),
        ).fetchall()
        protected_keys.update(
            (str(row[0]), int(row[1]), int(row[2])) for row in rows
        )
    return protected_keys


def _load_existing_rows(cur, semester_ids):
    placeholders = ", ".join("?" for _ in semester_ids)
    rows = cur.execute(
        f"""
        SELECT id, student_username, semester_id, subject_id, group_id, is_virtual
        FROM student_enrollments
        WHERE semester_id IN ({placeholders})
        ORDER BY id
        """,
        semester_ids,
    ).fetchall()
    return {
        (str(row["student_username"]), int(row["semester_id"]), int(row["subject_id"])): (
            int(row["id"]),
            int(row["group_id"]),
            int(row["is_virtual"]),
        )
        for row in rows
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description="Import student enrollments from CSV.")
    parser.add_argument("database", help="SQLite database path")
    parser.add_argument(
        "csv_files", nargs="+",
        help="CSV files; with --semester all, fall CSV then spring CSV",
    )
    parser.add_argument(
        "--academic-year", required=True, help="Academic year, e.g. 2026 or 2026/27"
    )
    parser.add_argument(
        "--semester",
        help="1/jesenji, 2/prolecni, or all; if omitted, use semester_name in each CSV row",
    )
    parser.add_argument(
        "--partial", action="store_true",
        help="Import resolvable rows without deleting existing enrollments",
    )
    parser.add_argument(
        "--sync-existing-subjects", action="store_true",
        help="Fully sync subjects whose source rows all resolve; leave unknown or blocked subjects untouched",
    )
    args = parser.parse_args(argv)

    try:
        academic_year = _resolve_academic_year(args.academic_year)
        start_year = parse_academic_year_label(academic_year)
        seasons = _resolve_semester(args.semester) if args.semester else None
        if seasons is not None and len(args.csv_files) != len(seasons):
            raise ValueError(
                f"{args.semester} requires {len(seasons)} CSV file(s)"
            )
        csv_paths = [Path(name).expanduser() for name in args.csv_files]
        for csv_path in csv_paths:
            if not csv_path.exists():
                raise FileNotFoundError(f"CSV file not found: {csv_path}")
    except (ValueError, FileNotFoundError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    conn = sqlite3.connect(args.database)
    conn.row_factory = sqlite3.Row
    try:
        with conn:
            mydb.ensure_student_enrollment_schema(conn)
            mydb.ensure_timetable_revision_schema(conn)
            cur = conn.cursor()

            semester_ids_by_season = {
                season: semester_id_for_academic_year_and_season(cur, academic_year, season)
                for season in ("јесењи", "пролећни")
            }
            desired_rows = []
            skipped_rows = 0
            ignored_rows = []
            blocked_subject_ids = set()
            seen_semester_ids = set()
            group_context = _build_group_context(cur)
            subject_cache = {}
            student_cache = {}
            group_cache = {}
            for index, csv_path in enumerate(csv_paths):
                season = seasons[index] if seasons is not None else None
                semester_id = semester_ids_by_season[season] if season else None
                if season and semester_id is None:
                    raise ValueError(f"Unknown semester: {academic_year}. {season}")
                raw_rows = _load_desired_rows(csv_path, require_semester_name=seasons is None)
                if not raw_rows:
                    raise ValueError(f"{csv_path} has no data rows")
                parsed_rows, skipped, ignored, blocked, seen_semesters = _collect_desired_rows(
                    cur,
                    raw_rows,
                    semester_id,
                    start_year,
                    semester_ids_by_season,
                    group_context=group_context,
                    subject_cache=subject_cache,
                    student_cache=student_cache,
                    group_cache=group_cache,
                )
                desired_rows.extend(parsed_rows)
                skipped_rows += skipped
                ignored_rows.extend(ignored)
                blocked_subject_ids.update(blocked)
                seen_semester_ids.update(seen_semesters)
            if skipped_rows and not (args.partial or args.sync_existing_subjects):
                raise ValueError(f"{skipped_rows} rows could not be resolved; no enrollments changed")
            if not desired_rows:
                raise ValueError("No resolvable enrollment rows; no enrollments changed")

            semester_ids = sorted(seen_semester_ids or {row[1] for row in desired_rows})

            desired_by_key = {}
            for student_username, semester_id, subject_id, group_id, is_virtual in desired_rows:
                key = (student_username, semester_id, subject_id)
                previous = desired_by_key.setdefault(key, (group_id, is_virtual))
                if previous != (group_id, is_virtual):
                    raise ValueError(f"Conflicting groups for enrollment {key}")

            if args.sync_existing_subjects:
                desired_by_key = {
                    key: enrollment_values
                    for key, enrollment_values in desired_by_key.items()
                    if key[2] not in blocked_subject_ids
                }
                sync_subject_ids = {key[2] for key in desired_by_key}
            else:
                sync_subject_ids = set()

            existing_rows = _load_existing_rows(cur, semester_ids)
            protected_keys = _existing_keys_for_ignored_rows(cur, ignored_rows)

            inserted_rows = 0
            updated_rows = 0
            deleted_rows = 0
            unchanged_rows = 0

            for key, (existing_id, existing_group_id, existing_is_virtual) in existing_rows.items():
                should_delete = (
                    not args.partial
                    and key not in desired_by_key
                    and key not in protected_keys
                    and (
                        not args.sync_existing_subjects
                        or key[2] in sync_subject_ids
                    )
                )
                if should_delete:
                    cur.execute(
                        "DELETE FROM student_enrollments WHERE id = ?",
                        (existing_id,),
                    )
                    deleted_rows += 1

            for (student_username, semester_id, subject_id), (group_id, is_virtual) in desired_by_key.items():
                existing_entry = existing_rows.get((student_username, semester_id, subject_id))
                if existing_entry is None:
                    cur.execute(
                        """
                        INSERT INTO student_enrollments (
                            student_username, semester_id, subject_id, group_id, is_virtual
                        ) VALUES (?, ?, ?, ?, ?)
                        """,
                        (student_username, semester_id, subject_id, group_id, is_virtual),
                    )
                    inserted_rows += 1
                    continue

                existing_id, existing_group_id, existing_is_virtual = existing_entry
                if existing_group_id != group_id or existing_is_virtual != is_virtual:
                    cur.execute(
                        """
                        UPDATE student_enrollments
                        SET group_id = ?, is_virtual = ?, updated_at = datetime('now')
                        WHERE id = ?
                        """,
                        (group_id, is_virtual, existing_id),
                    )
                    updated_rows += 1
                else:
                    unchanged_rows += 1

        print(
            "Synced student enrollments: "
            f"{inserted_rows} inserted, {updated_rows} updated, "
            f"{deleted_rows} deleted, {unchanged_rows} unchanged, "
            f"{skipped_rows + len(ignored_rows)} skipped from "
            f"{', '.join(str(path) for path in csv_paths)}."
        )
        return 0
    except Exception as exc:
        conn.rollback()
        print(f"ERROR: {exc}")
        return 1
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
