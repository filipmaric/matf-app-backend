#!/usr/bin/env python3
# Copyright (c) 2026 Filip Marić. See LICENCE.

"""Import students.csv into the local student directory table."""

import argparse
import codecs
import csv
from pathlib import Path
import sqlite3
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import db as mydb

def normalize_text(value):
    """Trim surrounding whitespace and collapse empty values to an empty string."""
    return (value or "").strip()


REQUIRED_COLUMNS = {"Индекс", "Презиме", "Име", "Кориснички налог"}


def detect_encoding(csv_path):
    with open(csv_path, "rb") as handle:
        prefix = handle.read(4)
    if prefix.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return "utf-16"
    if prefix.startswith(codecs.BOM_UTF8):
        return "utf-8-sig"
    return "utf-8"


def detect_delimiter(header):
    for delimiter in (",", "\t"):
        columns = next(csv.reader([header], delimiter=delimiter))
        if REQUIRED_COLUMNS.issubset(columns):
            return delimiter
    raise ValueError("Missing required columns or unsupported CSV delimiter (expected comma or tab)")


def load_students(csv_path, encoding="auto"):
    """Read student rows from the exported CSV file."""
    if encoding == "auto":
        encoding = detect_encoding(csv_path)
    with open(csv_path, "r", encoding=encoding, newline="") as handle:
        delimiter = detect_delimiter(handle.readline())
        handle.seek(0)
        reader = csv.DictReader(handle, delimiter=delimiter)

        students = []
        for row in reader:
            username = normalize_text(row.get("Кориснички налог"))
            student_index = normalize_text(row.get("Индекс"))
            surname = normalize_text(row.get("Презиме"))
            given_name = normalize_text(row.get("Име"))
            if not username:
                continue
            if not student_index or not surname or not given_name:
                continue
            students.append(
                {
                    "username": username,
                    "student_index": student_index,
                    "surname": surname,
                    "given_name": given_name,
                }
            )
    return students


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Import students.csv into the student directory table."
    )
    parser.add_argument("database", help="SQLite database path")
    parser.add_argument(
        "--csv-file",
        required=True,
        help="Path to students.csv",
    )
    parser.add_argument(
        "--encoding",
        default="auto",
        help="CSV file encoding (defaults to auto-detecting UTF-8 or UTF-16)",
    )
    args = parser.parse_args(argv)

    csv_path = Path(args.csv_file)
    if not csv_path.exists():
        print(f"CSV file not found: {csv_path}", file=sys.stderr)
        return 2

    try:
        students = load_students(csv_path, encoding=args.encoding)
    except Exception as exc:
        print(f"Failed to read CSV: {exc}", file=sys.stderr)
        return 1

    conn = sqlite3.connect(args.database)
    try:
        mydb.init_db(conn)
        mydb.ensure_student_directory_schema(conn)
        with conn:
            cur = conn.cursor()
            inserted = 0
            updated = 0
            unchanged = 0
            for student in students:
                existing = cur.execute(
                    """
                    SELECT student_index, surname, given_name
                    FROM students
                    WHERE username = ?
                    """,
                    (student["username"],),
                ).fetchone()
                values = (
                    student["student_index"],
                    student["surname"],
                    student["given_name"],
                )
                if existing is None:
                    cur.execute(
                        """
                        INSERT INTO students (
                            username, student_index, surname, given_name
                        ) VALUES (?, ?, ?, ?)
                        """,
                        (student["username"], *values),
                    )
                    inserted += 1
                elif tuple(existing) == values:
                    unchanged += 1
                else:
                    cur.execute(
                        """
                        UPDATE students
                        SET student_index = ?, surname = ?, given_name = ?
                        WHERE username = ?
                        """,
                        (*values, student["username"]),
                    )
                    updated += 1
        print(f"Imported {len(students)} students into {args.database}")
        print(f"INSERTED={inserted}")
        print(f"UPDATED={updated}")
        print(f"UNCHANGED={unchanged}")
        print(f"TOTAL={len(students)}")
        return 0
    except Exception as exc:
        conn.rollback()
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
