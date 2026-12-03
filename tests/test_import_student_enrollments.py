# Copyright (c) 2026 Filip Marić. See LICENCE.
import csv
import importlib
from pathlib import Path

import app as myapp
import pytest

from scripts.export.export_student_enrollments import export_student_enrollments

import_student_enrollments_main = importlib.import_module(
    "scripts.import.import_student_enrollments"
).main


@pytest.mark.parametrize("delimiter", [",", "\t"])
def test_import_student_enrollments_round_trip(tmp_path, db, capsys, delimiter):
    sem_fall = db.semester(name="2026/27. јесењи", start="2026-10-01", end="2027-02-28")
    sem_spring = db.semester(name="2026/27. пролећни", start="2027-03-01", end="2027-09-30")
    db.student("student1", "125/1997", "Maric", "Filip")
    db.student("student2", "126/1997", "Petrovic", "Mila")
    subject_a = db.subject("M1.01", "Analiza 1", "IS", "I", year=1)
    subject_b = db.subject("M2.02", "Programiranje", "2014", "I", year=2)
    group_1o1 = db.execute(
        "INSERT INTO groups (name, description) VALUES (?, ?)",
        ("1o1", None),
    )
    group_2o1 = db.execute(
        "INSERT INTO groups (name, description) VALUES (?, ?)",
        ("2o1", None),
    )
    db.execute(
        """
        INSERT INTO student_enrollments (student_username, semester_id, subject_id, group_id)
        VALUES (?, ?, ?, ?)
        """,
        ("student1", sem_fall, subject_a, group_1o1),
    )
    db.execute(
        """
        INSERT INTO student_enrollments (student_username, semester_id, subject_id, group_id)
        VALUES (?, ?, ?, ?)
        """,
        ("student1", sem_spring, subject_b, group_2o1),
    )
    db.execute(
        """
        INSERT INTO student_enrollments (student_username, semester_id, subject_id, group_id)
        VALUES (?, ?, ?, ?)
        """,
        ("student2", sem_fall, subject_a, group_1o1),
    )

    exported_path = tmp_path / "enrollments.csv"
    assert export_student_enrollments(Path(myapp.DATABASE), exported_path) == 0
    with exported_path.open(encoding="utf-8-sig", newline="") as handle:
        exported_rows = list(csv.DictReader(handle))
    assert exported_rows == [
        {
            "student_username": "student1",
            "semester_name": "2026/27. јесењи",
            "subject_code": "M1.01",
            "subject_name": "Analiza 1",
            "subject_accreditation": "IS",
            "subject_module": "I",
            "subject_year": "1",
            "group_name": "1o1",
            "virtual_course_(*_course)": "",
        },
        {
            "student_username": "student1",
            "semester_name": "2026/27. пролећни",
            "subject_code": "M2.02",
            "subject_name": "Programiranje",
            "subject_accreditation": "2014",
            "subject_module": "I",
            "subject_year": "2",
            "group_name": "2o1",
            "virtual_course_(*_course)": "",
        },
        {
            "student_username": "student2",
            "semester_name": "2026/27. јесењи",
            "subject_code": "M1.01",
            "subject_name": "Analiza 1",
            "subject_accreditation": "IS",
            "subject_module": "I",
            "subject_year": "1",
            "group_name": "1o1",
            "virtual_course_(*_course)": "",
        },
    ]

    def write_semester_csv(path, rows):
        fieldnames = [name for name in exported_rows[0] if name != "semester_name"]
        with path.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=fieldnames, delimiter=delimiter)
            writer.writeheader()
            writer.writerows({name: row[name] for name in fieldnames} for row in rows)

    fall_path = tmp_path / "fall.csv"
    spring_path = tmp_path / "spring.csv"
    fall_rows = [row for row in exported_rows if row["semester_name"].endswith("јесењи")]
    spring_rows = [row for row in exported_rows if row["semester_name"].endswith("пролећни")]
    write_semester_csv(fall_path, fall_rows)
    write_semester_csv(spring_path, spring_rows)

    db.execute("DELETE FROM student_enrollments")
    all_args = [
        Path(myapp.DATABASE).as_posix(), str(fall_path), str(spring_path),
        "--academic-year", "2026/27", "--semester", "all",
    ]
    assert import_student_enrollments_main(all_args) == 0

    stored = myapp.query_db(
        """
        SELECT se.student_username,
               ssem.academic_year_start,
               ssem.season,
               s.code AS subject_code,
               s.name AS subject_name,
               s.accreditation AS subject_accreditation,
               s.module AS subject_module,
               s.year AS subject_year,
               g.name AS group_name,
               se.is_virtual
        FROM student_enrollments se
        JOIN semesters ssem ON ssem.id = se.semester_id
        JOIN subjects s ON s.id = se.subject_id
        JOIN groups g ON g.id = se.group_id
        ORDER BY se.student_username,
                 ssem.academic_year_start,
                 CASE ssem.season
                     WHEN 'јесењи' THEN 0
                     WHEN 'пролећни' THEN 1
                     ELSE 2
                 END,
                 s.code,
                 g.name
        """
    )
    assert [
        {
            "student_username": row["student_username"],
            "semester_name": f"{row['academic_year_start']}/{(int(row['academic_year_start']) + 1) % 100:02d}. {row['season']}",
            "subject_code": row["subject_code"],
            "subject_name": row["subject_name"],
            "subject_accreditation": str(row["subject_accreditation"]),
            "subject_module": row["subject_module"],
            "subject_year": str(row["subject_year"]),
            "group_name": row["group_name"],
            "virtual_course_(*_course)": "да" if row["is_virtual"] else "",
        }
        for row in stored
    ] == exported_rows

    auto_args = [
        Path(myapp.DATABASE).as_posix(), str(exported_path),
        "--academic-year", "2026/27",
    ]
    capsys.readouterr()
    assert import_student_enrollments_main(auto_args) == 0
    assert "0 deleted, 3 unchanged" in capsys.readouterr().out

    fall_rows[0]["group_name"] = "2o1"
    write_semester_csv(fall_path, fall_rows[:1])
    fall_args = [
        Path(myapp.DATABASE).as_posix(), str(fall_path),
        "--academic-year", "2026/27", "--semester", "1",
    ]
    assert import_student_enrollments_main(fall_args) == 0
    scoped_rows = myapp.query_db(
        """
        SELECT se.student_username, sem.season, g.name AS group_name
        FROM student_enrollments se
        JOIN semesters sem ON sem.id = se.semester_id
        JOIN groups g ON g.id = se.group_id
        ORDER BY sem.season, se.student_username
        """
    )
    assert {(row["student_username"], row["season"], row["group_name"]) for row in scoped_rows} == {
        ("student1", "јесењи", "2o1"),
        ("student1", "пролећни", "2o1"),
    }

    auto_fall_path = tmp_path / "auto_fall.csv"
    auto_fall_args = [
        Path(myapp.DATABASE).as_posix(), str(auto_fall_path),
        "--academic-year", "2026/27",
    ]
    with auto_fall_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(
            handle, fieldnames=exported_rows[0].keys(), delimiter=delimiter
        )
        writer.writeheader()
        writer.writerows(fall_rows[:1])
    assert import_student_enrollments_main(auto_fall_args) == 0
    assert myapp.query_db("SELECT COUNT(*) AS count FROM student_enrollments")[0]["count"] == 2

    fall_rows[0]["semester_name"] = "2025/26. јесењи"
    with auto_fall_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(
            handle, fieldnames=exported_rows[0].keys(), delimiter=delimiter
        )
        writer.writeheader()
        writer.writerows(fall_rows[:1])
    assert import_student_enrollments_main(auto_fall_args) == 1
    assert myapp.query_db("SELECT COUNT(*) AS count FROM student_enrollments")[0]["count"] == 2

    fall_rows[0]["group_name"] = "unknown"
    write_semester_csv(fall_path, fall_rows[:1])
    assert import_student_enrollments_main(fall_args) == 1
    assert myapp.query_db("SELECT COUNT(*) AS count FROM student_enrollments")[0]["count"] == 2


def test_import_student_enrollments_maps_hypatia_modules(tmp_path, db, capsys):
    semester_id = db.semester(name="2026/27. јесењи", start="2026-10-01", end="2027-02-28")
    db.student("student1", "125/1997", "Maric", "Filip")
    known_subject = db.subject("МА02", "Математика 2", 2015, "АФ")
    db.subject("MLM2", "Master subject", 2022, "МЛМ")
    unsupported_subject = db.subject("МАСС1.07", "Стручна пракса", 2023, "МАСС")
    group_id = db.execute("INSERT INTO groups (name) VALUES (?)", ("1af",))
    db.execute(
        """
        INSERT INTO student_enrollments (student_username, semester_id, subject_id, group_id)
        VALUES (?, ?, ?, ?)
        """,
        ("student1", semester_id, unsupported_subject, group_id),
    )

    csv_path = tmp_path / "hypatia.csv"
    fieldnames = [
        "student_username", "semester_name", "subject_code",
        "subject_accreditation", "subject_module", "group_name",
        "virtual_course_(*_course)",
    ]
    rows = [
        {
            "student_username": "student1",
            "semester_name": "2026/27. јесењи",
            "subject_code": "МА02",
            "subject_accreditation": "2015",
            "subject_module": "1АФ.15",
            "group_name": "1af",
            "virtual_course_(*_course)": "да",
        },
        {
            "student_username": "student1",
            "semester_name": "2026/27. јесењи",
            "subject_code": "MLM2",
            "subject_accreditation": "2022",
            "subject_module": "2МЛМ.22",
            "group_name": "1af",
        },
        {
            "student_username": "student1",
            "semester_name": "2026/27. јесењи",
            "subject_code": "МАСС1.07",
            "subject_accreditation": "2023",
            "subject_module": "ЕМ - МАСС.23",
            "group_name": "",
        },
    ]

    def write_rows():
        with csv_path.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=fieldnames, delimiter="\t")
            writer.writeheader()
            writer.writerows(rows)

    write_rows()
    args = [Path(myapp.DATABASE).as_posix(), str(csv_path), "--academic-year", "2026/27"]
    assert import_student_enrollments_main(args) == 0
    output = capsys.readouterr()
    assert "2 inserted" in output.out
    assert "1 skipped" in output.out
    assert "unsupported subject module" in output.err
    assert myapp.query_db("SELECT COUNT(*) AS count FROM student_enrollments")[0]["count"] == 3
    assert myapp.query_db(
        "SELECT is_virtual FROM student_enrollments WHERE subject_id = ?", (known_subject,)
    )[0]["is_virtual"] == 1

    rows[0]["subject_module"] = "1АФ.22"
    write_rows()
    assert import_student_enrollments_main(args) == 1
    assert myapp.query_db("SELECT COUNT(*) AS count FROM student_enrollments")[0]["count"] == 3


def test_import_student_enrollments_selects_atomic_group_by_module_and_accreditation(
    tmp_path, db, capsys
):
    db.semester(name="2026/27. јесењи", start="2026-10-01", end="2027-02-28")
    db.student("student1", "125/1997", "Maric", "Filip")
    db.subject("MTEST", "Test", 2017, "И", year=1)
    accredited_subject_id = db.subject("MTEST2", "Accredited test", 2015, "МР", year=4)
    for name, study_year, module, accreditation in (
        ("4i", 4, "I", 2017),
        ("4r", 4, "MR", 2022),
        ("4m", 4, "MM", 2022),
        ("4r15", 4, "MR", 2015),
        ("4m15", 4, "MM", 2015),
        ("4l15", 4, "ML", 2015),
    ):
        db.execute(
            """
            INSERT INTO groups (name, study_year, module, accreditation)
            VALUES (?, ?, ?, ?)
            """,
            (name, study_year, module, accreditation),
        )

    csv_path = tmp_path / "enrollments.csv"
    with csv_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=[
                "student_username",
                "semester_name",
                "subject_code",
                "subject_accreditation",
                "subject_module",
                "subject_year",
                "group_name",
                "student_module_atomic_groups",
            ],
            delimiter="\t",
        )
        writer.writeheader()
        writer.writerow(
            {
                "student_username": "student1",
                "semester_name": "2026/27. јесењи",
                "subject_code": "MTEST",
                "subject_accreditation": "2017",
                "subject_module": "1И.17",
                "subject_year": "1",
                "group_name": "4irm",
                "student_module_atomic_groups": "4И17",
            }
        )
        writer.writerow(
            {
                "student_username": "student1",
                "semester_name": "2026/27. јесењи",
                "subject_code": "MTEST2",
                "subject_accreditation": "2015",
                "subject_module": "1МР.15",
                "subject_year": "4",
                "group_name": "4МРЛ",
                "student_module_atomic_groups": "4Р15",
            }
        )

    assert import_student_enrollments_main(
        [Path(myapp.DATABASE).as_posix(), str(csv_path), "--academic-year", "2026/27"]
    ) == 0
    capsys.readouterr()
    row = myapp.query_db(
        """
        SELECT s.code, g.name
        FROM student_enrollments se
        JOIN groups g ON g.id = se.group_id
        JOIN subjects s ON s.id = se.subject_id
        WHERE se.student_username = 'student1'
        ORDER BY s.code
        """,
    )
    assert [(item["code"], item["name"]) for item in row] == [
        ("MTEST", "4i"),
        ("MTEST2", "4r15"),
    ]


def test_import_student_enrollments_partial_mode_keeps_existing_rows(tmp_path, db, capsys):
    semester_id = db.semester(name="2026/27. јесењи", start="2026-10-01", end="2027-02-28")
    db.student("student1", "125/1997", "Maric", "Filip")
    db.subject("МА02", "Математика 2", 2015, "АФ")
    old_subject = db.subject("OLD", "Existing subject", 2015, "АФ")
    group_id = db.execute("INSERT INTO groups (name) VALUES (?)", ("1af",))
    db.execute(
        """
        INSERT INTO student_enrollments (student_username, semester_id, subject_id, group_id)
        VALUES (?, ?, ?, ?)
        """,
        ("student1", semester_id, old_subject, group_id),
    )

    csv_path = tmp_path / "hypatia.csv"
    with csv_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, delimiter="\t")
        writer.writerow([
            "student_username", "semester_name", "subject_code",
            "subject_accreditation", "subject_module", "group_name",
        ])
        writer.writerow(["student1", "2026/27. јесењи", "МА02", "2015", "1АФ.15", "1аф"])
        writer.writerow(["student1", "2026/27. јесењи", "UNKNOWN", "2015", "1АФ.15", "1аф"])

    assert import_student_enrollments_main([
        Path(myapp.DATABASE).as_posix(), str(csv_path),
        "--academic-year", "2026/27", "--partial",
    ]) == 0
    output = capsys.readouterr()
    assert "1 inserted" in output.out
    assert "0 deleted" in output.out
    assert "1 skipped" in output.out
    assert [row["code"] for row in myapp.query_db(
        """
        SELECT s.code FROM student_enrollments se
        JOIN subjects s ON s.id = se.subject_id
        ORDER BY s.code
        """
    )] == ["OLD", "МА02"]


def test_sync_existing_subjects_deletes_only_from_fully_resolved_subjects(tmp_path, db, capsys):
    semester_id = db.semester(name="2026/27. јесењи", start="2026-10-01", end="2027-02-28")
    db.student("student1", "125/1997", "Maric", "Filip")
    db.student("student2", "126/1997", "Petrovic", "Mila")
    known_subject = db.subject("KNOWN", "Known subject", 2015, "АФ")
    unknown_subject = db.subject("UNKNOWN", "Unknown subject", 2015, "АФ")
    group_id = db.execute("INSERT INTO groups (name) VALUES (?)", ("1af",))
    db.execute(
        "INSERT INTO student_enrollments (student_username, semester_id, subject_id, group_id) VALUES (?, ?, ?, ?)",
        ("student2", semester_id, known_subject, group_id),
    )
    db.execute(
        "INSERT INTO student_enrollments (student_username, semester_id, subject_id, group_id) VALUES (?, ?, ?, ?)",
        ("student2", semester_id, unknown_subject, group_id),
    )

    csv_path = tmp_path / "enrollments.csv"
    with csv_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, delimiter="\t")
        writer.writerow([
            "student_username", "semester_name", "subject_code",
            "subject_accreditation", "subject_module", "group_name",
        ])
        writer.writerow(["student1", "2026/27. јесењи", "KNOWN", "2015", "1АФ.15", "1af"])
        writer.writerow(["student1", "2026/27. јесењи", "MISSING", "2015", "1АФ.15", "1af"])

    assert import_student_enrollments_main([
        Path(myapp.DATABASE).as_posix(), str(csv_path),
        "--academic-year", "2026/27", "--sync-existing-subjects",
    ]) == 0
    output = capsys.readouterr().out
    assert "1 inserted" in output
    assert "1 deleted" in output
    assert [row["code"] for row in myapp.query_db(
        """
        SELECT s.code FROM student_enrollments se
        JOIN subjects s ON s.id = se.subject_id
        ORDER BY s.code
        """
    )] == ["KNOWN", "UNKNOWN"]
