from datetime import date, datetime, time, timezone

import pytest

from app import create_app
from extensions import db
from models import User
from modules.attendance.models import AttendanceRecord
from modules.reports import HolidayCalendar, CODE_PRESENT, CODE_ABSENT, CODE_WEEKLY_OFF, CODE_HOLIDAY, CODE_UNSCHEDULED
from modules.reports import upgrade_reports_schema
from modules.workforce.models import ShiftAssignment, WorkShift


@pytest.fixture()
def reports_app():
    app = create_app({
        "TESTING": True,
        "SECRET_KEY": "reports-test-secret",
        "SQLALCHEMY_DATABASE_URI": "sqlite://",
        "SQLALCHEMY_TRACK_MODIFICATIONS": False,
        "ATTENDANCE_TIMEZONE": "Asia/Kolkata",
    })
    with app.app_context():
        db.create_all()
        upgrade_reports_schema(db.engine)
        yield app
        db.session.remove()
        db.drop_all()


@pytest.fixture()
def reports_client(reports_app):
    return reports_app.test_client()


def add_user(app, role, suffix, employee_id=None, approved=True, active=True):
    with app.app_context():
        email = f"{role}.{suffix}@example.test"
        user = User(
            full_name=f"{role.title()} {suffix}",
            email=email,
            role=role,
            is_email_verified=True,
            is_active=active,
            approval_status="approved" if approved else "pending",
            employee_id=employee_id,
        )
        user.set_password("StrongPass123")
        db.session.add(user)
        db.session.commit()
        return user.id


def login_as(client, user_id, role):
    with client.session_transaction() as web_session:
        web_session["user_id"] = user_id
        web_session["role"] = role
        web_session["user_name"] = role


def add_holiday(app, holiday_date, name, description=None, created_by=None):
    with app.app_context():
        h = HolidayCalendar(
            holiday_date=date.fromisoformat(holiday_date),
            name=name,
            description=description,
            created_by=created_by,
        )
        db.session.add(h)
        db.session.commit()
        return h.id


def add_attendance_record(app, user_id, work_date, check_in, check_out, status="present"):
    with app.app_context():
        record = AttendanceRecord(
            user_id=user_id,
            work_date=date.fromisoformat(work_date),
            check_in_at=datetime.fromisoformat(check_in).replace(tzinfo=timezone.utc).replace(tzinfo=None),
            check_out_at=datetime.fromisoformat(check_out).replace(tzinfo=timezone.utc).replace(tzinfo=None),
            status=status,
        )
        db.session.add(record)
        db.session.commit()
        return record.id


def add_shift(app, user_id, starts_on, ends_on=None, weekdays="0,1,2,3,4"):
    with app.app_context():
        shift = WorkShift(
            name="Day Shift",
            start_time=time(9, 0),
            end_time=time(18, 0),
            active=True,
        )
        db.session.add(shift)
        db.session.flush()
        assignment = ShiftAssignment(
            user_id=user_id,
            shift_id=shift.id,
            starts_on=date.fromisoformat(starts_on),
            ends_on=date.fromisoformat(ends_on) if ends_on else None,
            weekdays=weekdays,
        )
        db.session.add(assignment)
        db.session.commit()
        return shift.id, assignment.id


# ---------------------------------------------------------------------------
# Blueprint registration and page access
# ---------------------------------------------------------------------------

def test_reports_blueprint_registered(reports_app):
    rules = [r.rule for r in reports_app.url_map.iter_rules() if "reports" in r.rule]
    assert "/reports" in rules
    assert "/reports/daily" in rules
    assert "/reports/monthly" in rules
    assert "/reports/datewise" in rules
    assert "/reports/holidays" in rules
    assert "/reports/api/daily" in rules
    assert "/reports/api/monthly" in rules
    assert "/reports/api/datewise" in rules
    assert "/reports/api/holidays" in rules
    assert "/reports/api/export/csv" in rules


def test_reports_index_redirects_to_daily(reports_app, reports_client):
    hr_id = add_user(reports_app, "hr_admin", "hr")
    login_as(reports_client, hr_id, "hr_admin")
    response = reports_client.get("/reports", follow_redirects=True)
    assert response.status_code == 200
    assert b"DAILY ATTENDANCE REPORT" in response.data


def test_daily_page_renders(reports_app, reports_client):
    hr_id = add_user(reports_app, "hr_admin", "hr")
    login_as(reports_client, hr_id, "hr_admin")
    response = reports_client.get("/reports/daily")
    assert response.status_code == 200
    html = response.data.decode("utf-8")
    assert "DAILY ATTENDANCE REPORT" in html
    assert "Daily Report" in html
    assert "P = Present" in html or "Present" in html


def test_monthly_page_renders(reports_app, reports_client):
    hr_id = add_user(reports_app, "hr_admin", "hr")
    login_as(reports_client, hr_id, "hr_admin")
    response = reports_client.get("/reports/monthly?year=2026&month=1")
    assert response.status_code == 200
    html = response.data.decode("utf-8")
    assert "MONTHLY ATTENDANCE REPORT" in html
    assert "Monthly Report" in html


def test_datewise_page_renders(reports_app, reports_client):
    hr_id = add_user(reports_app, "hr_admin", "hr")
    login_as(reports_client, hr_id, "hr_admin")
    response = reports_client.get("/reports/datewise?from=2026-01-01&to=2026-01-07")
    assert response.status_code == 200
    html = response.data.decode("utf-8")
    assert "DATE-WISE ATTENDANCE REPORT" in html
    assert "Date-wise Report" in html


def test_holidays_page_renders(reports_app, reports_client):
    hr_id = add_user(reports_app, "hr_admin", "hr")
    login_as(reports_client, hr_id, "hr_admin")
    response = reports_client.get("/reports/holidays")
    assert response.status_code == 200
    html = response.data.decode("utf-8")
    assert "Company Holidays" in html


# ---------------------------------------------------------------------------
# HR-only enforcement
# ---------------------------------------------------------------------------

def test_reports_require_hr_admin(reports_app, reports_client):
    employee_id = add_user(reports_app, "company_employee", "emp", employee_id="E100")
    login_as(reports_client, employee_id, "company_employee")
    for path in ("/reports/daily", "/reports/monthly", "/reports/datewise", "/reports/holidays"):
        assert reports_client.get(path).status_code == 403


def test_reports_require_authentication(reports_app, reports_client):
    assert reports_client.get("/reports/daily").status_code == 401


# ---------------------------------------------------------------------------
# Holiday CRUD API
# ---------------------------------------------------------------------------

def test_holiday_create_read_update_delete(reports_app, reports_client):
    hr_id = add_user(reports_app, "hr_admin", "hr")
    login_as(reports_client, hr_id, "hr_admin")

    # Create
    res = reports_client.post("/reports/api/holidays", json={
        "holiday_date": "2026-01-26", "name": "Republic Day", "description": "National holiday",
    })
    assert res.status_code == 201
    holiday_id = res.get_json()["id"]

    # Read all
    res = reports_client.get("/reports/api/holidays")
    assert res.status_code == 200
    holidays = res.get_json()["holidays"]
    assert len(holidays) == 1
    assert holidays[0]["name"] == "Republic Day"

    # Update
    res = reports_client.patch(f"/reports/api/holidays/{holiday_id}", json={
        "name": "Republic Day 2026",
    })
    assert res.status_code == 200
    assert res.get_json()["name"] == "Republic Day 2026"

    # Delete
    res = reports_client.delete(f"/reports/api/holidays/{holiday_id}")
    assert res.status_code == 200
    assert res.get_json()["status"] == "deleted"

    # Confirm gone
    res = reports_client.get("/reports/api/holidays")
    assert len(res.get_json()["holidays"]) == 0


def test_holiday_duplicate_date_rejected(reports_app, reports_client):
    hr_id = add_user(reports_app, "hr_admin", "hr")
    login_as(reports_client, hr_id, "hr_admin")
    add_holiday(reports_app, "2026-01-26", "Republic Day")
    res = reports_client.post("/reports/api/holidays", json={
        "holiday_date": "2026-01-26", "name": "Gantantra Diwas",
    })
    assert res.status_code == 409


# ---------------------------------------------------------------------------
# Report data APIs with classification
# ---------------------------------------------------------------------------

def test_daily_api_returns_classified_data(reports_app, reports_client):
    hr_id = add_user(reports_app, "hr_admin", "hr")
    emp_id = add_user(reports_app, "company_employee", "emp", employee_id="E100")
    login_as(reports_client, hr_id, "hr_admin")

    # Employee with shift assignment working on 2026-01-12 (Monday)
    add_shift(reports_app, emp_id, "2026-01-01", weekdays="0,1,2,3,4")
    add_attendance_record(reports_app, emp_id, "2026-01-12", "2026-01-12T03:30:00", "2026-01-12T11:30:00", status="present")

    res = reports_client.get("/reports/api/daily?date=2026-01-12")
    assert res.status_code == 200
    data = res.get_json()
    assert data["date"] == "2026-01-12"
    people = data["people"]
    assert len(people) == 1
    assert people[0]["employee_id"] == "E100"
    assert people[0]["code"] == CODE_PRESENT
    assert people[0]["working_minutes"] == 480


def test_daily_api_absent_when_no_record(reports_app, reports_client):
    hr_id = add_user(reports_app, "hr_admin", "hr")
    emp_id = add_user(reports_app, "company_employee", "emp", employee_id="E100")
    login_as(reports_client, hr_id, "hr_admin")

    add_shift(reports_app, emp_id, "2026-01-01", weekdays="0,1,2,3,4")
    # No attendance record -> absent

    res = reports_client.get("/reports/api/daily?date=2026-01-12")
    assert res.status_code == 200
    data = res.get_json()
    assert data["people"][0]["code"] == CODE_ABSENT
    assert data["people"][0]["working_minutes"] == 0


def test_daily_api_weekly_off(reports_app, reports_client):
    hr_id = add_user(reports_app, "hr_admin", "hr")
    emp_id = add_user(reports_app, "company_employee", "emp", employee_id="E100")
    login_as(reports_client, hr_id, "hr_admin")

    # Weekdays Mon-Fri only, so Saturday 2026-01-10 is weekly off
    add_shift(reports_app, emp_id, "2026-01-01", weekdays="0,1,2,3,4")
    res = reports_client.get("/reports/api/daily?date=2026-01-10")
    assert res.status_code == 200
    assert res.get_json()["people"][0]["code"] == CODE_WEEKLY_OFF


def test_daily_api_holiday_classification(reports_app, reports_client):
    hr_id = add_user(reports_app, "hr_admin", "hr")
    emp_id = add_user(reports_app, "company_employee", "emp", employee_id="E100")
    login_as(reports_client, hr_id, "hr_admin")

    add_shift(reports_app, emp_id, "2026-01-01", weekdays="0,1,2,3,4")
    add_holiday(reports_app, "2026-01-26", "Republic Day")

    res = reports_client.get("/reports/api/daily?date=2026-01-26")
    assert res.status_code == 200
    assert res.get_json()["people"][0]["code"] == CODE_HOLIDAY


def test_monthly_api_returns_data(reports_app, reports_client):
    hr_id = add_user(reports_app, "hr_admin", "hr")
    emp_id = add_user(reports_app, "company_employee", "emp", employee_id="E100")
    login_as(reports_client, hr_id, "hr_admin")

    add_shift(reports_app, emp_id, "2026-01-01", weekdays="0,1,2,3,4")
    add_attendance_record(reports_app, emp_id, "2026-01-05", "2026-01-05T03:30:00", "2026-01-05T11:30:00", status="present")

    res = reports_client.get("/reports/api/monthly?year=2026&month=1")
    assert res.status_code == 200
    data = res.get_json()
    assert data["year"] == 2026
    assert data["month"] == 1
    assert len(data["people"]) == 1
    assert data["people"][0]["daily"]["2026-01-05"]["code"] == CODE_PRESENT


def test_datewise_api_returns_data(reports_app, reports_client):
    hr_id = add_user(reports_app, "hr_admin", "hr")
    emp_id = add_user(reports_app, "company_employee", "emp", employee_id="E100")
    login_as(reports_client, hr_id, "hr_admin")

    add_shift(reports_app, emp_id, "2026-01-01", weekdays="0,1,2,3,4")
    add_attendance_record(reports_app, emp_id, "2026-01-05", "2026-01-05T03:30:00", "2026-01-05T11:30:00", status="present")

    res = reports_client.get("/reports/api/datewise?from=2026-01-01&to=2026-01-07")
    assert res.status_code == 200
    data = res.get_json()
    assert data["from"] == "2026-01-01"
    assert data["to"] == "2026-01-07"
    assert any(r["code"] == CODE_PRESENT for r in data["daily"])


def test_csv_export_daily(reports_app, reports_client):
    hr_id = add_user(reports_app, "hr_admin", "hr")
    emp_id = add_user(reports_app, "company_employee", "emp", employee_id="E100")
    login_as(reports_client, hr_id, "hr_admin")

    add_shift(reports_app, emp_id, "2026-01-01", weekdays="0,1,2,3,4")
    add_attendance_record(reports_app, emp_id, "2026-01-12", "2026-01-12T03:30:00", "2026-01-12T11:30:00", status="present")

    res = reports_client.get("/reports/api/export/csv?report=daily&date=2026-01-12")
    assert res.status_code == 200
    assert "text/csv" in res.content_type
    body = res.get_data(as_text=True)
    assert "CONNECT HR Attendance Report" in body
    assert "E100" in body


def test_xlsx_export_monthly(reports_app, reports_client):
    hr_id = add_user(reports_app, "hr_admin", "hr")
    emp_id = add_user(reports_app, "company_employee", "emp", employee_id="E100")
    login_as(reports_client, hr_id, "hr_admin")

    add_shift(reports_app, emp_id, "2026-01-01", weekdays="0,1,2,3,4")
    res = reports_client.get("/reports/api/export/xlsx?report=monthly&year=2026&month=1")
    assert res.status_code == 200
    assert "spreadsheetml" in res.content_type


def test_pdf_export_datewise(reports_app, reports_client):
    hr_id = add_user(reports_app, "hr_admin", "hr")
    emp_id = add_user(reports_app, "company_employee", "emp", employee_id="E100")
    login_as(reports_client, hr_id, "hr_admin")

    add_shift(reports_app, emp_id, "2026-01-01", weekdays="0,1,2,3,4")
    res = reports_client.get("/reports/api/export/pdf?report=datewise&from=2026-01-01&to=2026-01-07")
    assert res.status_code == 200
    assert res.content_type == "application/pdf"
