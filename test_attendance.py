from datetime import date, datetime, timezone

import pytest

from app import create_app
from extensions import db
from models import User
from modules.attendance.migrations import upgrade_attendance_schema
from modules.attendance.models import AttendanceRecord, AttendanceSetting


@pytest.fixture()
def attendance_app():
    app = create_app({
        "TESTING": True,
        "SECRET_KEY": "attendance-test-secret",
        "SQLALCHEMY_DATABASE_URI": "sqlite://",
        "SQLALCHEMY_TRACK_MODIFICATIONS": False,
        "ATTENDANCE_TIMEZONE": "Asia/Kolkata",
        "ATTENDANCE_SHIFT_START": "09:00",
        "ATTENDANCE_GRACE_MINUTES": 15,
        "ATTENDANCE_HALF_DAY_MINUTES": 240,
    })
    clock = {"now": datetime(2026, 1, 12, 3, 30, tzinfo=timezone.utc)}
    app.config["ATTENDANCE_CLOCK"] = lambda: clock["now"]
    app.attendance_test_clock = clock
    with app.app_context():
        db.create_all()
        yield app
        db.session.remove()
        db.drop_all()


@pytest.fixture()
def attendance_client(attendance_app):
    return attendance_app.test_client()


def add_user(app, role, suffix="a"):
    with app.app_context():
        user = User(
            full_name=f"{role} {suffix}", email=f"{role}.{suffix}@example.test",
            role=role, is_email_verified=True, is_active=True,
        )
        user.set_password("StrongPass123")
        db.session.add(user)
        db.session.commit()
        return user.id


def login_as(client, user_id, role):
    with client.session_transaction() as web_session:
        web_session["user_id"] = user_id
        web_session["role"] = role


@pytest.mark.parametrize("role", ["company_employee", "contract_worker"])
def test_attendance_check_in_duplicate_and_personal_scope(attendance_app, attendance_client, role):
    user_id = add_user(attendance_app, role)
    other_id = add_user(attendance_app, role, "other")
    login_as(attendance_client, user_id, role)

    created = attendance_client.post("/api/attendance/check-in")
    assert created.status_code == 201
    assert created.json["attendance"]["work_date"] == "2026-01-12"
    assert created.json["attendance"]["status"] == "present"
    assert attendance_client.post("/api/attendance/check-in").status_code == 409

    history = attendance_client.get("/api/attendance/me")
    assert history.status_code == 200
    assert len(history.json["history"]) == 1
    assert b"user_id" not in history.data

    with attendance_app.app_context():
        assert AttendanceRecord.query.filter_by(user_id=other_id).count() == 0


def test_hr_cannot_use_employee_attendance_endpoint(attendance_app, attendance_client):
    user_id = add_user(attendance_app, "hr_admin")
    login_as(attendance_client, user_id, "hr_admin")
    assert attendance_client.get("/api/attendance/me").status_code == 403


def test_checkout_validation_and_worked_time_uses_checkin_and_checkout(attendance_app, attendance_client):
    user_id = add_user(attendance_app, "company_employee")
    login_as(attendance_client, user_id, "company_employee")
    assert attendance_client.post("/api/attendance/check-out").status_code == 409
    assert attendance_client.post("/api/attendance/check-in").status_code == 201
    clock = attendance_app.attendance_test_clock
    clock["now"] = datetime(2026, 1, 12, 7, 30, tzinfo=timezone.utc)
    result = attendance_client.post("/api/attendance/check-out")
    assert result.status_code == 200
    assert result.json["attendance"]["working_minutes"] == 240
    assert result.json["attendance"]["status"] == "present"
    assert attendance_client.post("/api/attendance/check-out").status_code == 409
    assert attendance_client.post("/api/attendance/break/start").status_code == 409


def test_late_status_and_overnight_checkout(attendance_app, attendance_client):
    from modules.workforce.models import ShiftAssignment, WorkShift

    user_id = add_user(attendance_app, "contract_worker")
    with attendance_app.app_context():
        shift = WorkShift(
            name="Late test shift", start_time=datetime.strptime("09:00", "%H:%M").time(),
            end_time=datetime.strptime("17:00", "%H:%M").time(), grace_minutes=15,
        )
        db.session.add(shift)
        db.session.flush()
        db.session.add(ShiftAssignment(
            user_id=user_id, shift_id=shift.id, starts_on=date(2026, 1, 12),
            weekdays="0",
        ))
        db.session.commit()
    login_as(attendance_client, user_id, "contract_worker")
    clock = attendance_app.attendance_test_clock
    clock["now"] = datetime(2026, 1, 12, 3, 46, tzinfo=timezone.utc)
    late = attendance_client.post("/api/attendance/check-in")
    assert late.status_code == 201
    assert late.json["attendance"]["status"] == "late"

    assert attendance_client.post("/api/attendance/check-out").status_code == 200

    with attendance_app.app_context():
        db.session.query(AttendanceRecord).delete()
        db.session.commit()

    clock["now"] = datetime(2026, 1, 12, 13, 0, tzinfo=timezone.utc)  # 18:30 local
    overnight = attendance_client.post("/api/attendance/check-in")
    assert overnight.status_code == 201
    assert overnight.json["attendance"]["work_date"] == "2026-01-12"
    clock["now"] = datetime(2026, 1, 12, 20, 0, tzinfo=timezone.utc)  # 01:30 next local day
    closed = attendance_client.post("/api/attendance/check-out")
    assert closed.status_code == 200
    assert closed.json["attendance"]["work_date"] == "2026-01-12"


def test_versioned_migration_is_idempotent_and_preserves_users(attendance_app):
    with attendance_app.app_context():
        user = User.query.filter_by(role="hr_admin").first()
        assert user is not None
        user_id = user.id
        upgrade_attendance_schema(db.engine)
        upgrade_attendance_schema(db.engine)
        assert db.session.get(User, user_id) is not None
        versions = db.session.execute(
            db.text("SELECT version FROM connect_attendance_migrations")
        ).scalars().all()
        assert versions == ["0001_attendance_records_and_breaks", "0002_attendance_settings", "0003_biometric_and_device_support"]


def test_attendance_routes_require_login(attendance_client):
    assert attendance_client.get("/api/attendance/me").status_code == 401
    assert attendance_client.post("/api/attendance/check-in").status_code == 401


@pytest.mark.parametrize(("role", "path", "dashboard_path", "dashboard_link"), [
    ("company_employee", "/attendance/employee", "/dashboard/employee", "/attendance/employee"),
    ("contract_worker", "/attendance/worker", "/dashboard/worker", "/attendance/worker"),
])
def test_role_attendance_page_and_dashboard_link(attendance_app, attendance_client, role, path, dashboard_path, dashboard_link):
    user_id = add_user(attendance_app, role)
    login_as(attendance_client, user_id, role)

    page = attendance_client.get(path)
    assert page.status_code == 200
    html = page.get_data(as_text=True)
    for label in ("Check in", "Check out", "Attendance history", "filter-from", "filter-to"):
        assert label in html
    assert "Start break" not in html and "End break" not in html
    assert "clear-filters" not in html
    assert 'name="csrf-token"' in html
    resolved = attendance_client.get("/attendance")
    assert resolved.status_code == 302 and resolved.headers["Location"].endswith(path)

    dashboard = attendance_client.get(dashboard_path)
    assert dashboard.status_code == 200
    assert f'href="{dashboard_link}"' in dashboard.get_data(as_text=True)


def test_attendance_pages_reject_wrong_role(attendance_app, attendance_client):
    user_id = add_user(attendance_app, "company_employee")
    login_as(attendance_client, user_id, "company_employee")
    assert attendance_client.get("/attendance/worker").status_code == 403
    assert attendance_client.get("/attendance/employee").status_code == 200


def test_attendance_frontend_has_history_filter_and_csrf_api_actions(attendance_app):
    from pathlib import Path

    root = Path(attendance_app.root_path)
    script = (root / "static" / "js" / "attendance.js").read_text(encoding="utf-8")
    assert 'fetch("/api/attendance/me"' in script
    assert 'X-CSRFToken' in script
    assert 'fetch(`/api/attendance/overtime/me?' in script
    assert 'row.work_date >= from' in script
    assert 'row.work_date <= to' in script
    for action in ('check-in', 'check-out'):
        assert f'data-action="{action}"' in (root / "templates" / "attendance.html").read_text(encoding="utf-8")
    assert 'data-action="break/start"' not in (root / "templates" / "attendance.html").read_text(encoding="utf-8")


def test_role_dashboards_show_only_attendance_and_overtime_options(attendance_app, attendance_client):
    worker_id = add_user(attendance_app, "contract_worker")
    login_as(attendance_client, worker_id, "contract_worker")
    worker_dash = attendance_client.get("/dashboard/worker")
    assert worker_dash.status_code == 200
    assert b"Overtime" in worker_dash.data and b"Attendance" in worker_dash.data
    assert attendance_client.get("/attendance/hr").status_code == 403

    employee_id = add_user(attendance_app, "company_employee")
    login_as(attendance_client, employee_id, "company_employee")
    employee_dash = attendance_client.get("/dashboard/employee")
    assert employee_dash.status_code == 200
    assert b"Attendance" in employee_dash.data and b"Overtime" not in employee_dash.data
    assert attendance_client.get("/api/attendance/overtime/me").status_code == 403
    assert attendance_client.get("/api/attendance/admin/overview").status_code == 403

    admin_id = add_user(attendance_app, "hr_admin")
    login_as(attendance_client, admin_id, "hr_admin")
    hr_dash = attendance_client.get("/dashboard/hr")
    assert hr_dash.status_code == 200
    assert b"Attendance Management" in hr_dash.data
    assert attendance_client.get("/attendance/hr").status_code == 200
    resolved = attendance_client.get("/attendance")
    assert resolved.status_code == 302 and resolved.headers["Location"].endswith("/attendance/hr")
    assert attendance_client.get("/api/attendance/me").status_code == 403


def test_contract_overtime_uses_checkin_checkout_and_monthly_history(attendance_app, attendance_client):
    worker_id = add_user(attendance_app, "contract_worker")
    login_as(attendance_client, worker_id, "contract_worker")
    assert attendance_client.post("/api/attendance/check-in").status_code == 201
    attendance_app.attendance_test_clock["now"] = datetime(2026, 1, 12, 13, 0, tzinfo=timezone.utc)
    result = attendance_client.post("/api/attendance/check-out")
    assert result.status_code == 200
    assert result.json["attendance"]["working_minutes"] == 570
    assert result.json["attendance"]["regular_minutes"] == 480
    assert result.json["attendance"]["overtime_minutes"] == 90
    month = attendance_client.get("/api/attendance/overtime/me?month=2026-01")
    assert month.status_code == 200
    assert month.json["total_overtime_minutes"] == 90
    assert month.json["records"][0]["work_date"] == "2026-01-12"


def test_hr_can_search_filter_attendance_configure_overtime_and_see_absence(attendance_app, attendance_client):
    employee_id = add_user(attendance_app, "company_employee", "present")
    worker_id = add_user(attendance_app, "contract_worker", "overtime")
    absent_id = add_user(attendance_app, "company_employee", "absent")
    login_as(attendance_client, employee_id, "company_employee")
    assert attendance_client.post("/api/attendance/check-in").status_code == 201
    login_as(attendance_client, worker_id, "contract_worker")
    assert attendance_client.post("/api/attendance/check-in").status_code == 201
    attendance_app.attendance_test_clock["now"] = datetime(2026, 1, 12, 13, 0, tzinfo=timezone.utc)
    assert attendance_client.post("/api/attendance/check-out").status_code == 200

    admin_id = add_user(attendance_app, "hr_admin")
    login_as(attendance_client, admin_id, "hr_admin")
    overview = attendance_client.get("/api/attendance/admin/overview?from=2026-01-12&to=2026-01-12")
    assert overview.status_code == 200
    assert len(overview.json["records"]) == 2
    assert all(item["user_id"] != absent_id for item in overview.json["absent"])
    overtime_row = next(row for row in overview.json["records"] if row["user_id"] == worker_id)
    assert overtime_row["overtime_minutes"] == 90

    search = attendance_client.get("/api/attendance/admin/overview?q=contract_worker+overtime&month=2026-01")
    assert search.status_code == 200
    assert all(row["user_id"] == worker_id for row in search.json["records"])
    settings = attendance_client.post("/api/attendance/admin/settings", json={"standard_daily_hours": 9.5})
    assert settings.status_code == 200
    assert settings.json["standard_daily_minutes"] == 570
    invalid_settings = attendance_client.post("/api/attendance/admin/settings", json={"standard_daily_hours": 9.1})
    assert invalid_settings.status_code == 400
    with attendance_app.app_context():
        value = db.session.get(AttendanceSetting, "standard_daily_minutes")
        assert value.value == "570"
    refreshed = attendance_client.get("/api/attendance/admin/overview?from=2026-01-12&to=2026-01-12")
    overtime_row = next(row for row in refreshed.json["records"] if row["user_id"] == worker_id)
    assert overtime_row["overtime_minutes"] == 0


def test_attendance_write_requires_csrf_token():
    app = create_app({
        "TESTING": False,
        "SECRET_KEY": "attendance-csrf-test-secret",
        "SQLALCHEMY_DATABASE_URI": "sqlite://",
        "SQLALCHEMY_TRACK_MODIFICATIONS": False,
    })
    with app.app_context():
        user = User(
            full_name="CSRF User", email="attendance-csrf@example.test",
            role="company_employee", is_email_verified=True, is_active=True,
        )
        user.set_password("StrongPass123")
        db.session.add(user)
        db.session.commit()
        user_id = user.id

    client = app.test_client()
    login_as(client, user_id, "company_employee")
    response = client.post("/api/attendance/check-in")
    assert response.status_code == 302
    with app.app_context():
        assert AttendanceRecord.query.count() == 0

        admin = User(full_name="CSRF HR", email="csrf-hr@example.test", role="hr_admin", is_email_verified=True, is_active=True)
        admin.set_password("StrongPass123")
        db.session.add(admin)
        db.session.commit()
        admin_id = admin.id
    login_as(client, admin_id, "hr_admin")
    page = client.get("/attendance/hr")
    import re
    token = re.search(r'<meta name="csrf-token" content="([^"]+)"', page.get_data(as_text=True)).group(1)
    rejected = client.post("/api/attendance/admin/settings", json={"standard_daily_hours": 9})
    assert rejected.status_code == 302
    accepted = client.post("/api/attendance/admin/settings", json={"standard_daily_hours": 9}, headers={"X-CSRFToken": token})
    assert accepted.status_code == 200
