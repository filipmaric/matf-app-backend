# Copyright (c) 2026 Filip Marić. See LICENCE.


def login(client, username="alice", password="secret"):
    return client.post("/login", json={"username": username, "password": password})


def test_course_enrollment_page_is_admin_only(client, db):
    assert client.get("/admin/course-enrollments").status_code in {302, 401}

    login(client, "alice")
    assert client.get("/admin/course-enrollments").status_code == 403


def test_admin_course_enrollment_page_counts_distinct_students(client, db):
    semester = db.semester()
    db.execute(
        "INSERT INTO courses (name, code, semester) VALUES (?, ?, ?)",
        ("Анализа", "M1", semester),
    )
    subject_a = db.subject("M1.01", "Анализа", 2026, "М")
    subject_b = db.subject("M1.02", "Вежбе", 2026, "М")
    db.course_subject("M1", subject_a)
    db.course_subject("M1", subject_b)
    group = db.execute("INSERT INTO groups (name) VALUES (?)", ("1",))
    db.student("student1", "1/2026", "Икс", "А")
    db.student("student2", "2/2026", "Игрек", "Б")
    for username, subject in (("student1", subject_a), ("student1", subject_b), ("student2", subject_a)):
        db.execute(
            """
            INSERT INTO student_enrollments
                (student_username, semester_id, subject_id, group_id)
            VALUES (?, ?, ?, ?)
            """,
            (username, semester, subject, group),
        )
    db.execute("INSERT INTO administrators (username) VALUES (?)", ("alice",))
    login(client, "alice")

    response = client.get(f"/admin/course-enrollments?semester_id={semester}")

    assert response.status_code == 200
    body = response.get_data(as_text=True)
    assert "Анализа" in body
    assert ">2</td>" in body
    assert "courseEnrollments.js" in body
    assert "sortable-column" in body

    subject_response = client.get(f"/admin/course-enrollments?semester_id={semester}&view=subjects")
    subject_body = subject_response.get_data(as_text=True)
    assert subject_response.status_code == 200
    assert "Појединачни предмети" in subject_body
    assert "Шифре предмета" not in subject_body
