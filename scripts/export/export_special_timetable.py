#!/usr/bin/env python3
# Copyright (c) 2026 Filip Marić. See LICENCE.
"""Export non-course weekly timetable entries in the compact import format."""

from __future__ import annotations

import argparse
import csv
import sqlite3
from pathlib import Path

DAY_CODES = {0: "pon", 1: "uto", 2: "sre", 3: "cet", 4: "pet", 5: "sub", 6: "ned"}


def export_special_timetable(database_path: Path, output_path: Path, semester: str) -> int:
    conn = sqlite3.connect(database_path)
    conn.row_factory = sqlite3.Row
    try:
        semester_row = conn.execute(
            "SELECT id FROM semesters WHERE academic_year_start = ? AND season = ?",
            (int(semester.split("/", 1)[0]), "јесењи" if "јесењ" in semester else "пролећни"),
        ).fetchone()
        if semester_row is None:
            raise ValueError(f"Semester not found: {semester}")
        rows = conn.execute(
            """
            SELECT i.code, ws.day_of_week, ws.start_slot, ws.end_slot, r.code AS room_code
            FROM special_weekly_sessions ws
            JOIN special_timetable_items i ON i.id = ws.item_id
            JOIN rooms r ON r.id = ws.room_id
            WHERE ws.semester_id = ?
            ORDER BY i.code, ws.day_of_week, ws.start_slot, ws.id
            """,
            (semester_row[0],),
        ).fetchall()
    finally:
        conn.close()

    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, delimiter="_")
        for row in rows:
            writer.writerow(
                [
                    row["code"],
                    DAY_CODES[row["day_of_week"]],
                    row["start_slot"],
                    row["end_slot"],
                    row["room_code"],
                ]
            )
    print(f"ENTRIES={len(rows)}")
    print(f"OUTPUT={output_path}")
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("database")
    parser.add_argument("output")
    parser.add_argument("--semester", required=True)
    args = parser.parse_args(argv)
    return export_special_timetable(Path(args.database), Path(args.output), args.semester)


if __name__ == "__main__":
    raise SystemExit(main())
