# Copyright (c) 2026 Filip Marić. See LICENCE.
from datetime import date, timedelta

import app as myapp
import occupancy as occmod


def test_occupancy_reservation(client, db, monkeypatch):

    monkeypatch.setattr(occmod, "attendance_is_open_now", lambda row, now=None: False)

    room_id = db.room("R1")
    future_date = (date.today() + timedelta(days=1)).isoformat()

    db.reservation(
        room_id=room_id,
        date=future_date,
        start=2,
        end=4,
        description="meeting",
    )

    r = client.get(f"/occupancy?date={future_date}")

    data = r.get_json()

    assert data["date"] == future_date
    assert str(room_id) in data["rooms"]

    events = data["rooms"][str(room_id)]

    assert events[0]["type"] == "reservation"
    assert events[0]["description"] == "meeting"
    assert events[0]["attendance_open"] is False
    assert events[0]["can_cancel"] is True


def test_occupancy_reservation_uses_teacher_name_with_username_fallback(client, db):
    room_id = db.room("R1")
    db.teacher("Known Owner", "known.owner")
    known_id = db.reservation(
        room_id=room_id,
        date="2026-06-18",
        start=2,
        end=3,
        description="known",
        username="known.owner",
    )
    unknown_id = db.reservation(
        room_id=room_id,
        date="2026-06-18",
        start=3,
        end=4,
        description="unknown",
        username="unknown.owner",
    )

    events = client.get("/occupancy?date=2026-06-18").get_json()["rooms"][str(room_id)]
    by_id = {event["id"]: event for event in events}

    assert by_id[known_id]["owner_name"] == "Known Owner"
    assert by_id[unknown_id]["owner_name"] == "unknown.owner"


def test_occupancy_reservation_past_date_cannot_cancel(client, db):
    room_id = db.room("R1")
    past_date = (date.today() - timedelta(days=1)).isoformat()

    db.reservation(
        room_id=room_id,
        date=past_date,
        start=2,
        end=4,
        description="meeting",
    )

    r = client.get(f"/occupancy?date={past_date}")
    data = r.get_json()
    events = data["rooms"][str(room_id)]
    assert events[0]["can_cancel"] is False


def test_occupancy_reservation_with_attendance_cannot_cancel(client, db):
    room_id = db.room("R1")

    res_id = db.reservation(
        room_id=room_id,
        date="2026-06-18",
        start=2,
        end=4,
        description="meeting",
    )
    db.execute(
        """
        INSERT INTO attendance_records (event_kind, event_id, event_date, username)
        VALUES (?, ?, ?, ?)
        """,
        ("reservation", res_id, "2026-06-18", "student1"),
    )

    r = client.get("/occupancy?date=2026-06-18")
    data = r.get_json()
    events = data["rooms"][str(room_id)]
    assert events[0]["can_cancel"] is False


def test_occupancy_includes_attendance_count(client, db):
    room_id = db.room("R1")
    reservation_id = db.reservation(
        room_id=room_id,
        date="2026-06-18",
        start=10,
        end=12,
        description="meeting",
    )
    db.execute(
        """
        INSERT INTO attendance_records (event_kind, event_id, event_date, username)
        VALUES (?, ?, ?, ?)
        """,
        ("reservation", reservation_id, "2026-06-18", "student1"),
    )

    response = client.get("/occupancy?date=2026-06-18")

    event = response.get_json()["rooms"][str(room_id)][0]
    assert event["attendance_count"] == 1

def test_occupancy_missing_date(client):
    r = client.get("/occupancy")

    assert r.status_code == 400


def test_server_time_returns_epoch_milliseconds(client):
    response = client.get("/server-time")

    assert response.status_code == 200
    assert isinstance(response.get_json()["now_ms"], int)


def test_occupancy_empty_colloquium_day_returns_empty_rooms(client, db):
    db.execute(
        "INSERT INTO days (date, kind, week_day) VALUES (?, ?, ?)",
        ("2026-11-24", "colloquium", -1),
    )

    response = client.get("/occupancy?date=2026-11-24")

    assert response.status_code == 200
    payload = response.get_json()
    assert payload.pop("server_now_ms") > 0
    assert payload == {
        "date": "2026-11-24",
        "kind": "colloquium",
        "week_day": 1,
        "rooms": {},
    }

def test_weekly_session(client, db):
    room = db.room("R1")
    teacher = db.teacher("Prof", "prof")
    course = db.course("NumericalMethods")
    semester = db.semester()

    session = db.course_session(course, teacher, semester)

    db.weekly_session(
        session_id=session,
        room_id=room,
        day_of_week=1,
        start_slot=2,
        end_slot=4
    )

    r = client.get("/occupancy?date=2026-03-09")

    data = r.get_json()

    assert str(room) in data["rooms"]    


def test_weekly_session_attendance_open_flag(client, db, monkeypatch):
    schedule = db.schedule()

    schedule.lecture(
        course="NumericalMethods",
        teacher="Prof",
        room="R1",
        day=1,
        start=2,
        end=4
    )

    monkeypatch.setattr(occmod, "attendance_is_open_now", lambda row, now=None: True)
    r = client.get("/occupancy?date=2026-03-09")
    data = r.get_json()

    events = data["rooms"][str(schedule.rooms["R1"])]
    assert events[0]["attendance_open"] is True

def test_weekly_lecture(client, db):
    schedule = db.schedule()

    schedule.lecture(
        course="NumericalMethods",
        teacher="Prof",
        room="R1",
        day=1,
        start=2,
        end=4
    )

    r = client.get("/occupancy?date=2026-03-09")

    data = r.get_json()

    rooms = data["rooms"]

    assert len(rooms) == 1    

def test_multiple_rooms(client, db):
    s = db.schedule()

    s.lecture("NumericalMethods", teacher="Prof1", room="R1", day=1, start=2, end=4)
    s.lecture("Databases", teacher="Prof2", room="A2", day=1, start=3, end=5)

    r = client.get("/occupancy?date=2026-03-09")

    data = r.get_json()

    assert len(data["rooms"]) == 2    


def test_occupancy_can_filter_by_building(client, db):
    first_room = db.room("R1", building_name="A")
    second_room = db.room("R2", building_name="B")
    db.reservation(first_room, "2026-03-09", 2, 4, description="first")
    db.reservation(second_room, "2026-03-09", 2, 4, description="second")

    response = client.get("/occupancy?date=2026-03-09&building=A")

    assert response.status_code == 200
    rooms = response.get_json()["rooms"]
    assert set(rooms) == {str(first_room)}
    assert rooms[str(first_room)][0]["description"] == "first"

def test_canceled_class(client, db):
    s = db.schedule()

    room = s.room("R1")

    s.lecture("NumericalMethods", teacher="Prof", room="R1", day=1, start=2, end=4)

    db.execute(
        """INSERT INTO weekly_cancellations
           (weekly_session_id, date, username)
           VALUES (1,'2026-03-09','user')"""
    )

    r = client.get("/occupancy?date=2026-03-09")

    data = r.get_json()    
    events = data["rooms"][str(room)]

    assert events[0]["type"] == "weekly"
    assert events[0]["canceled"] is True


def test_occupancy_marks_overlapping_items_as_conflicts(client, db):
    room = db.room("R1")
    teacher = db.teacher("Prof", "prof")
    course = db.course("NumericalMethods")
    semester = db.semester()
    session = db.course_session(course, teacher, semester)
    weekly_id = db.weekly_session(
        session_id=session,
        room_id=room,
        day_of_week=1,
        start_slot=2,
        end_slot=4,
    )
    db.execute(
        """
        INSERT INTO weekly_cancellations (weekly_session_id, date, username)
        VALUES (?, ?, ?)
        """,
        (weekly_id, "2026-03-09", "prof"),
    )
    db.reservation(
        room_id=room,
        date="2026-03-09",
        start=3,
        end=5,
        description="overlap",
    )

    events = client.get("/occupancy?date=2026-03-09").get_json()["rooms"][str(room)]

    assert len(events) == 1
    assert events[0]["type"] == "reservation"
    assert events[0]["conflict"] is False


def test_occupancy_marks_overlapping_active_weekly_sessions_as_conflicts(client, db):
    schedule = db.schedule()
    future_date = date.today() + timedelta(days=1)
    db.execute(
        "INSERT INTO days (date, kind, week_day) VALUES (?, ?, ?)",
        (future_date.isoformat(), "teaching", future_date.weekday()),
    )
    schedule.lecture("NumericalMethods", room="R1", day=future_date.weekday(), start=2, end=4)
    schedule.lecture("Databases", teacher="Prof2", room="R1", day=future_date.weekday(), start=3, end=5)

    events = client.get(f"/occupancy?date={future_date.isoformat()}").get_json()["rooms"]
    room_events = events[str(schedule.rooms["R1"])]

    assert len(room_events) == 2
    assert all(event["conflict"] is True for event in room_events)
    assert room_events[0]["conflict_details"] == [{
        "type": "weekly",
        "start": 3,
        "end": 5,
        "lecture_name": "Databases",
        "teacher": "Prof2",
        "groups": [],
    }]
    assert room_events[1]["conflict_details"][0]["lecture_name"] == "NumericalMethods"


def test_occupancy_handles_conflict_with_special_weekly_session(client, db):
    schedule = db.schedule()
    future_date = date.today() + timedelta(days=1)
    db.execute(
        "INSERT INTO days (date, kind, week_day) VALUES (?, ?, ?)",
        (future_date.isoformat(), "teaching", future_date.weekday()),
    )
    schedule.lecture(
        "NumericalMethods",
        room="R1",
        day=future_date.weekday(),
        start=2,
        end=4,
    )
    room_id = schedule.rooms["R1"]
    item_id = db.execute(
        "INSERT INTO special_timetable_items (code, description) VALUES (?, ?)",
        ("semtest", "Test seminar"),
    )
    db.execute(
        """
        INSERT INTO special_weekly_sessions
            (item_id, semester_id, room_id, day_of_week, start_slot, end_slot, source_key)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (
            item_id,
            schedule.semester_id,
            room_id,
            future_date.weekday(),
            3,
            5,
            "semtest_pon_3_5_R1",
        ),
    )

    response = client.get(f"/occupancy?date={future_date.isoformat()}")

    assert response.status_code == 200
    room_events = response.get_json()["rooms"][str(room_id)]
    special = next(event for event in room_events if event["type"] == "special")
    assert special["conflict"] is True
    assert special["conflict_details"][0] == {
        "type": "weekly",
        "start": 2,
        "end": 4,
        "lecture_name": "NumericalMethods",
        "teacher": "Teacher",
        "groups": [],
    }


def test_occupancy_hides_canceled_special_session_overlapping_reservation(client, db):
    schedule = db.schedule()
    future_date = date.today() + timedelta(days=1)
    db.execute(
        "INSERT INTO days (date, kind, week_day) VALUES (?, ?, ?)",
        (future_date.isoformat(), "teaching", future_date.weekday()),
    )
    schedule.lecture(
        "NumericalMethods",
        room="R1",
        day=future_date.weekday(),
        start=8,
        end=9,
    )
    room_id = schedule.rooms["R1"]
    item_id = db.execute(
        "INSERT INTO special_timetable_items (code, description) VALUES (?, ?)",
        ("semcancel", "Canceled seminar"),
    )
    special_id = db.execute(
        """
        INSERT INTO special_weekly_sessions
            (item_id, semester_id, room_id, day_of_week, start_slot, end_slot, source_key)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (
            item_id,
            schedule.semester_id,
            room_id,
            future_date.weekday(),
            3,
            5,
            "semcancel_pon_3_5_R1",
        ),
    )
    db.execute(
        "INSERT INTO special_weekly_cancellations (special_weekly_session_id, date, username) VALUES (?, ?, ?)",
        (special_id, future_date.isoformat(), "admin"),
    )
    db.reservation(
        room_id=room_id,
        date=future_date.isoformat(),
        start=4,
        end=6,
        description="overlap",
    )

    response = client.get(f"/occupancy?date={future_date.isoformat()}")

    assert response.status_code == 200
    room_events = response.get_json()["rooms"][str(room_id)]
    assert not any(event["type"] == "special" for event in room_events)
    assert any(
        event["type"] == "reservation" and event["description"] == "overlap"
        for event in room_events
    )


def test_occupancy_does_not_mark_past_conflicts(client, db):
    schedule = db.schedule()
    schedule.lecture("NumericalMethods", room="R1", day=1, start=2, end=4)
    schedule.lecture("Databases", teacher="Prof2", room="R1", day=1, start=3, end=5)

    events = client.get("/occupancy?date=2026-03-09").get_json()["rooms"]
    room_events = events[str(schedule.rooms["R1"])]

    assert len(room_events) == 2
    assert all(event["conflict"] is False for event in room_events)


def test_weekly_session_outside_semester_is_hidden(client, db):
    schedule = db.schedule()

    schedule.room("R1")
    schedule.teacher("Prof", "prof")
    schedule.course("NumericalMethods")
    past_semester = db.semester(name="2025/26. јесењи", start="2025-10-01", end="2026-02-28")
    session = db.course_session(
        schedule.courses["NumericalMethods"],
        schedule.teachers["Prof"],
        past_semester,
    )
    db.weekly_session(
        session_id=session,
        room_id=schedule.rooms["R1"],
        day_of_week=1,
        start_slot=2,
        end_slot=4,
    )

    r = client.get("/occupancy?date=2026-03-09")
    data = r.get_json()

    assert data["rooms"] == {}
