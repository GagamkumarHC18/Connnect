import base64
from datetime import date, datetime, timezone
from io import BytesIO

import pytest

from app import create_app
from extensions import db
from models import User
from modules.attendance.migrations import upgrade_attendance_schema
from modules.attendance.models import (
    AttendanceBreak, AttendanceDevice, AttendanceRecord, AttendanceSetting, BiometricConsent,
    BiometricAuditEvent, FaceBiometricEnrollment, FingerprintDemoCredential,
    PunchDeviceEvent, PunchDeviceSyncLog,
)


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


@pytest.fixture(autouse=True)
def clear_rate_limit_state(attendance_app):
    """Clear the in-memory rate limit state before each test."""
    with attendance_app.app_context():
        from modules.attendance.biometric_routes import _rate_limit_state
        _rate_limit_state.clear()
    yield
    with attendance_app.app_context():
        from modules.attendance.biometric_routes import _rate_limit_state
        _rate_limit_state.clear()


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


def test_face_service_status_reports_missing_key_then_initializes_models(attendance_app, attendance_client, monkeypatch):
    user_id = add_user(attendance_app, "company_employee", "face-config")
    login_as(attendance_client, user_id, "company_employee")
    monkeypatch.delenv("BIOMETRIC_ENCRYPTION_KEY", raising=False)
    attendance_app.config["BIOMETRIC_ENCRYPTION_KEY"] = None
    unavailable = attendance_client.get("/api/biometric/status")
    assert unavailable.status_code == 200
    assert unavailable.json["face_available"] is False
    assert "BIOMETRIC_ENCRYPTION_KEY is missing" in unavailable.json["face_service_error"]

    attendance_app.config["BIOMETRIC_ENCRYPTION_KEY"] = base64.urlsafe_b64encode(b"C" * 32).decode("ascii")
    ready = attendance_client.get("/api/biometric/status")
    assert ready.status_code == 200
    assert ready.json["face_available"] is True
    assert ready.json["face_service_error"] is None


def login_as(client, user_id, role):
    with client.session_transaction() as web_session:
        web_session["user_id"] = user_id
        web_session["role"] = role


@pytest.mark.parametrize("role,path,phrase", [
    ("company_employee", "/workforce/shifts", "These are the shifts HR assigned to you."),
    ("contract_worker", "/workforce/shifts", "These are the shifts HR assigned to you."),
])
def test_workforce_person_pages_are_role_scoped(attendance_app, attendance_client, role, path, phrase):
    user_id = add_user(attendance_app, role)
    login_as(attendance_client, user_id, role)
    for page in (path, "/workforce/timesheets", "/workforce/salary"):
        response = attendance_client.get(page)
        assert response.status_code == 200
    assert phrase.encode() in attendance_client.get(path).data
    hr_page = attendance_client.get("/workforce/payroll")
    assert hr_page.status_code == 403


def test_workforce_hr_pages_reject_non_hr_and_anonymous(attendance_app, attendance_client):
    assert attendance_client.get("/workforce/payroll").status_code == 401
    employee_id = add_user(attendance_app, "company_employee")
    login_as(attendance_client, employee_id, "company_employee")
    assert attendance_client.get("/workforce/overtime").status_code == 403
    assert attendance_client.get("/workforce/reports/attendance.csv").status_code == 403


def test_hr_can_create_and_assign_shift_and_review_workforce_pages(attendance_app, attendance_client):
    hr_id = add_user(attendance_app, "hr_admin")
    employee_id = add_user(attendance_app, "company_employee", "rostered")
    login_as(attendance_client, hr_id, "hr_admin")
    for path in ("/workforce/shifts", "/workforce/overtime", "/workforce/timesheets", "/workforce/payroll"):
        assert attendance_client.get(path).status_code == 200
    saved = attendance_client.post("/workforce/shifts", data={
        "action": "create", "name": "Morning", "start_time": "08:00",
        "end_time": "16:00", "grace_minutes": "10",
    }, follow_redirects=True)
    assert saved.status_code == 200
    from modules.workforce.models import WorkShift, ShiftAssignment
    with attendance_app.app_context():
        shift = WorkShift.query.filter_by(name="Morning").one()
        shift_id = shift.id
    assigned = attendance_client.post("/workforce/shifts/assign", data={
        "user_id": str(employee_id), "shift_id": str(shift_id),
        "starts_on": "2026-01-12", "weekdays": ["0"],
    }, follow_redirects=True)
    assert assigned.status_code == 200
    with attendance_app.app_context():
        assert ShiftAssignment.query.filter_by(user_id=employee_id, shift_id=shift_id).count() == 1


def test_unassigned_employee_can_check_in_without_default_shift(attendance_app, attendance_client):
    employee_id = add_user(attendance_app, "company_employee", "no-shift")
    attendance_app.attendance_test_clock["now"] = datetime(2026, 1, 12, 6, 0, tzinfo=timezone.utc)
    login_as(attendance_client, employee_id, "company_employee")
    response = attendance_client.post("/api/attendance/check-in")
    assert response.status_code == 201
    assert response.json["attendance"]["status"] == "present"


def test_employee_timesheet_and_hr_overtime_render_attendance_user_data(attendance_app, attendance_client):
    employee_id = add_user(attendance_app, "company_employee", "timesheet-record")
    worker_id = add_user(attendance_app, "contract_worker", "overtime-record")
    with attendance_app.app_context():
        db.session.add_all([
            AttendanceRecord(
                user_id=employee_id, work_date=date(2026, 1, 10),
                check_in_at=datetime(2026, 1, 10, 3, 0),
                check_out_at=datetime(2026, 1, 10, 12, 0), status="present",
            ),
            AttendanceRecord(
                user_id=worker_id, work_date=date(2026, 1, 10),
                check_in_at=datetime(2026, 1, 10, 0, 0),
                check_out_at=datetime(2026, 1, 10, 11, 0), status="present",
            ),
        ])
        db.session.commit()

    login_as(attendance_client, employee_id, "company_employee")
    assert attendance_client.get("/workforce/timesheets?month=2026-01").status_code == 200
    assert b"No attendance records" not in attendance_client.get("/workforce/timesheets?month=2026-01").data
    login_as(attendance_client, add_user(attendance_app, "hr_admin", "overtime-review"), "hr_admin")
    overtime = attendance_client.get("/workforce/overtime")
    assert overtime.status_code == 200
    assert b"contract_worker overtime-record" in overtime.data


def test_hr_controls_owner_only_payslip_download_permission(attendance_app, attendance_client):
    from modules.workforce.models import PayrollRun, Payslip

    employee_id = add_user(attendance_app, "company_employee", "payslip-owner")
    other_id = add_user(attendance_app, "contract_worker", "payslip-other")
    hr_id = add_user(attendance_app, "hr_admin", "payslip-hr")
    with attendance_app.app_context():
        run = PayrollRun(year=2026, month=1, status="released")
        db.session.add(run)
        db.session.flush()
        slip = Payslip(
            payroll_run_id=run.id, user_id=employee_id, role="company_employee",
            attendance_days=20, regular_minutes=9600, overtime_minutes=0,
            basic=1000, hra=0, allowances=0, overtime_pay=0, gross=1000,
            employee_epf=0, employee_esi=0, other_deductions=0, net_payable=1000,
            employer_epf=0, employer_esi=0,
        )
        db.session.add(slip)
        db.session.commit()
        slip_id = slip.id

    login_as(attendance_client, employee_id, "company_employee")
    page = attendance_client.get("/workforce/salary")
    assert b"Payslip download is not yet authorized by HR." in page.data
    assert attendance_client.get(f"/workforce/payslips/{slip_id}.pdf").status_code == 302
    assert attendance_client.get(f"/workforce/payslips/{slip_id + 100}.pdf").status_code == 404

    login_as(attendance_client, other_id, "contract_worker")
    assert attendance_client.get(f"/workforce/payslips/{slip_id}.pdf").status_code == 403

    login_as(attendance_client, hr_id, "hr_admin")
    granted = attendance_client.post("/workforce/payroll", data={
        "action": "toggle_payslip_download", "payslip_id": str(slip_id),
        "download_authorized": "on", "month": "2026-01",
    }, follow_redirects=True)
    assert granted.status_code == 200 and b"Download PDF" in granted.data

    login_as(attendance_client, employee_id, "company_employee")
    assert attendance_client.get(f"/workforce/payslips/{slip_id}.pdf").status_code == 200

    login_as(attendance_client, hr_id, "hr_admin")
    attendance_client.post("/workforce/payroll", data={
        "action": "toggle_payslip_download", "payslip_id": str(slip_id),
        "month": "2026-01",
    })
    login_as(attendance_client, employee_id, "company_employee")
    revoked = attendance_client.get(f"/workforce/payslips/{slip_id}.pdf")
    assert revoked.status_code == 302
    assert b"Payslip download is not yet authorized by HR." in attendance_client.get("/workforce/salary").data


@pytest.mark.parametrize("role", ["company_employee", "contract_worker"])
def test_one_time_biometric_setup_is_available_to_worker_roles_only(attendance_app, attendance_client, role):
    person_id = add_user(attendance_app, role, "biometric-setup")
    login_as(attendance_client, person_id, role)
    page = attendance_client.get("/biometric/setup")
    assert page.status_code == 200
    assert b"Set up face attendance" in page.data
    dashboard = attendance_client.get("/dashboard", follow_redirects=True)
    assert b"biometric/setup" not in dashboard.data
    assert b"Face registration" not in attendance_client.get("/settings").data
    with attendance_app.app_context():
        assert FaceBiometricEnrollment.query.filter_by(user_id=person_id).count() == 0


def test_hr_cannot_open_person_biometric_setup(attendance_app, attendance_client):
    hr_id = add_user(attendance_app, "hr_admin", "biometric-setup")
    login_as(attendance_client, hr_id, "hr_admin")
    assert attendance_client.get("/biometric/setup").status_code == 403


@pytest.mark.parametrize("role", ["company_employee", "contract_worker"])
def test_login_page_biometric_action_authenticates_then_opens_setup(attendance_app, attendance_client, role):
    user_id = add_user(attendance_app, role, "login-biometric")
    login_page = attendance_client.get(f"/login/{role}")
    assert login_page.status_code == 200
    assert b"Biometric Registration" in login_page.data
    assert b"Register Face" in login_page.data
    assert b"Register Fingerprint / Supported Device Authentication" in login_page.data
    response = attendance_client.post(f"/login/{role}", data={
        "email": f"{role}.login-biometric@example.test", "password": "StrongPass123",
        "intent": "biometric_setup",
    }, follow_redirects=True)
    assert response.status_code == 200
    assert b"Set up face attendance" in response.data
    with attendance_client.session_transaction() as web_session:
        assert web_session["user_id"] == user_id


def test_hr_login_does_not_offer_worker_biometric_registration(attendance_app, attendance_client):
    hr_id = add_user(attendance_app, "hr_admin", "login-biometric")
    assert b"set up face attendance" not in attendance_client.get("/login/hr_admin").data.lower()
    response = attendance_client.post("/login/hr_admin", data={
        "email": "hr_admin.login-biometric@example.test", "password": "StrongPass123",
        "intent": "biometric_setup",
    }, follow_redirects=True)
    assert response.status_code == 200 and b"HR Administrator Dashboard" in response.data
    with attendance_client.session_transaction() as web_session:
        assert web_session["user_id"] == hr_id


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


def test_break_start_end_are_validated_and_deducted_from_working_time(attendance_app, attendance_client):
    user_id = add_user(attendance_app, "company_employee")
    login_as(attendance_client, user_id, "company_employee")
    assert attendance_client.post("/api/attendance/break/start").status_code == 409
    assert attendance_client.post("/api/attendance/check-in").status_code == 201
    start = attendance_client.post("/api/attendance/break/start")
    assert start.status_code == 201 and start.json["attendance"]["active_break"] is True
    assert attendance_client.post("/api/attendance/break/start").status_code == 409
    assert attendance_client.post("/api/attendance/check-out").status_code == 409
    attendance_app.attendance_test_clock["now"] = datetime(2026, 1, 12, 4, 0, tzinfo=timezone.utc)
    ended = attendance_client.post("/api/attendance/break/end")
    assert ended.status_code == 200
    assert ended.json["attendance"]["break_minutes"] == 30
    attendance_app.attendance_test_clock["now"] = datetime(2026, 1, 12, 7, 30, tzinfo=timezone.utc)
    closed = attendance_client.post("/api/attendance/check-out")
    assert closed.status_code == 200
    assert closed.json["attendance"]["working_minutes"] == 210
    assert closed.json["attendance"]["break_minutes"] == 30
    with attendance_app.app_context():
        assert AttendanceBreak.query.count() == 1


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
    for label in ("Face Attendance", "Punch Machine", "Attendance history", "filter-from", "filter-to"):
        assert label in html
    assert "Fingerprint Attendance" not in html
    assert "No liveness or photo/screen anti-spoof detection" in html
    assert 'name="csrf-token"' in html
    resolved = attendance_client.get("/attendance")
    assert resolved.status_code == 302 and resolved.headers["Location"].endswith(path)

    dashboard = attendance_client.get(dashboard_path)
    assert dashboard.status_code == 200
    dashboard_html = dashboard.get_data(as_text=True)
    assert f'href="{dashboard_link}"' in dashboard_html
    sidebar = dashboard_html.split('<nav class="sidebar-nav">', 1)[1].split("</nav>", 1)[0]
    assert "â" not in sidebar and "Ã" not in sidebar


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
    assert 'getUserMedia' in script
    assert 'navigator.mediaDevices' in script
    css = (root / "static" / "css" / "style.css").read_text(encoding="utf-8")
    assert "#24134D" in css and "#7C3AED" in css and "#A78BFA" in css and "#F5F3FF" in css
    assert "@media(max-width:991.98px)" in css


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
    # Unscheduled workers are not inferred absent. Only a roster can define
    # which people were expected to attend on a given day.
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


def test_face_consent_enrollment_approval_failed_match_and_automatic_punch(attendance_app, attendance_client, monkeypatch):
    from modules.attendance import biometric_routes

    attendance_app.config["BIOMETRIC_ENCRYPTION_KEY"] = base64.urlsafe_b64encode(b"T" * 32).decode("ascii")
    user_id = add_user(attendance_app, "company_employee", "face")
    login_as(attendance_client, user_id, "company_employee")
    monkeypatch.setattr(biometric_routes, "extract_embedding", lambda _: [0.125] * 128)

    unconsented = attendance_client.post("/api/biometric/face/enroll", data={"image": (BytesIO(b"raw-frame"), "frame.jpg")})
    assert unconsented.status_code == 403
    assert attendance_client.post("/api/biometric/consent", json={"consent": True}).status_code == 201
    assert attendance_client.post("/api/biometric/consent", json={"consent": True}).status_code == 200
    enrolled = attendance_client.post("/api/biometric/face/enroll", data={"image": (BytesIO(b"raw-frame"), "frame.jpg")})
    assert enrolled.status_code == 201 and enrolled.json["status"] == "pending_hr_approval"
    assert attendance_client.post("/api/biometric/face/verify", data={"image": (BytesIO(b"raw-frame"), "frame.jpg")}).status_code == 403

    admin_id = add_user(attendance_app, "hr_admin", "face-review")
    login_as(attendance_client, admin_id, "hr_admin")
    rows = attendance_client.get("/api/biometric/admin/enrollments").json["enrollments"]
    enrollment = next(row for row in rows if row["user_id"] == user_id)
    assert attendance_client.patch(f"/api/biometric/admin/enrollments/{enrollment['id']}", json={"decision": "approved"}).status_code == 200
    assert attendance_client.patch(f"/api/biometric/admin/enrollments/{enrollment['id']}", json={"decision": "approved"}).status_code == 404

    login_as(attendance_client, user_id, "company_employee")
    other_user_id = add_user(attendance_app, "company_employee", "face-other")
    login_as(attendance_client, other_user_id, "company_employee")
    other_face = attendance_client.post("/api/biometric/face/verify", data={"image": (BytesIO(b"same-person"), "frame.jpg")})
    assert other_face.status_code == 403
    login_as(attendance_client, user_id, "company_employee")
    verification_frames = []
    def failed_match(_ref, probe):
        verification_frames.append(probe)
        return 0.1, False
    monkeypatch.setattr(biometric_routes, "compare_embeddings", failed_match)
    failed = attendance_client.post("/api/biometric/face/verify", data={"image": (BytesIO(b"bad-person"), "frame.jpg")})
    assert failed.status_code == 401 and failed.json["verified"] is False
    with attendance_app.app_context():
        assert AttendanceRecord.query.filter_by(user_id=user_id).count() == 0
        record = FaceBiometricEnrollment.query.filter_by(user_id=user_id).first()
        assert record.encrypted_template.startswith("v1.")
        assert "raw-frame" not in record.encrypted_template
        assert BiometricAuditEvent.query.filter_by(user_id=user_id, reason_code="no_match").count() == 1

    def successful_match(_ref, probe):
        verification_frames.append(probe)
        return 0.9, True
    monkeypatch.setattr(biometric_routes, "compare_embeddings", successful_match)
    punched_in = attendance_client.post("/api/biometric/face/verify", data={"image": (BytesIO(b"same-person"), "frame.jpg")})
    assert punched_in.status_code == 200 and punched_in.json["action"] == "check_in"
    attendance_app.attendance_test_clock["now"] = datetime(2026, 1, 12, 13, 30, tzinfo=timezone.utc)
    punched_out = attendance_client.post("/api/biometric/face/verify", data={"image": (BytesIO(b"same-person"), "frame.jpg")})
    assert punched_out.status_code == 200 and punched_out.json["action"] == "check_out"
    duplicate = attendance_client.post("/api/biometric/face/verify", data={"image": (BytesIO(b"same-person"), "frame.jpg")})
    assert duplicate.status_code == 409 and duplicate.json["attendance_recorded"] is False
    attendance_app.attendance_test_clock["now"] = datetime(2026, 1, 13, 3, 30, tzinfo=timezone.utc)
    next_day = attendance_client.post("/api/biometric/face/verify", data={"image": (BytesIO(b"next-day"), "frame.jpg")})
    assert next_day.status_code == 200 and next_day.json["action"] == "check_in"
    attendance_app.attendance_test_clock["now"] = datetime(2026, 1, 13, 13, 30, tzinfo=timezone.utc)
    next_day_out = attendance_client.post("/api/biometric/face/verify", data={"image": (BytesIO(b"next-day"), "frame.jpg")})
    assert next_day_out.status_code == 200 and next_day_out.json["action"] == "check_out"
    ready = attendance_client.get("/api/biometric/status")
    assert ready.json["biometric_registration_status"] == "approved"
    assert ready.json["attendance_verification_ready"] is True
    assert len(verification_frames) == 6
    with attendance_app.app_context():
        assert FaceBiometricEnrollment.query.filter_by(user_id=user_id).count() == 1
        assert BiometricConsent.query.filter_by(user_id=user_id, withdrawn_at=None).count() == 1
        assert BiometricAuditEvent.query.filter_by(user_id=user_id, event_type="enrollment_approved").count() == 1
        record = AttendanceRecord.query.filter_by(user_id=user_id, work_date=date(2026, 1, 12)).one()
        assert record.check_in_method == "face" and record.check_out_method == "face"
        assert record.check_in_verified is True and record.check_out_verified is True
        assert AttendanceRecord.query.filter_by(user_id=user_id).count() == 2
    withdrawn = attendance_client.post("/api/biometric/face/withdraw", json={})
    assert withdrawn.status_code == 200 and withdrawn.json["template_deleted"] is True
    with attendance_app.app_context():
        assert FaceBiometricEnrollment.query.filter_by(user_id=user_id).count() == 0


def test_hr_can_reject_face_enrollment_and_rejected_template_is_not_retained(attendance_app, attendance_client, monkeypatch):
    from modules.attendance import biometric_routes

    attendance_app.config["BIOMETRIC_ENCRYPTION_KEY"] = base64.urlsafe_b64encode(b"R" * 32).decode("ascii")
    user_id = add_user(attendance_app, "contract_worker", "face-pending")
    login_as(attendance_client, user_id, "contract_worker")
    monkeypatch.setattr(biometric_routes, "extract_embedding", lambda _: [0.25] * 128)
    assert attendance_client.post("/api/biometric/consent", json={"consent": True}).status_code == 201
    assert attendance_client.post("/api/biometric/face/enroll", data={"image": (BytesIO(b"frame"), "frame.jpg")}).status_code == 201
    admin_id = add_user(attendance_app, "hr_admin", "reject-face")
    login_as(attendance_client, admin_id, "hr_admin")
    enrollment = next(row for row in attendance_client.get("/api/biometric/admin/enrollments").json["enrollments"] if row["user_id"] == user_id)
    rejected = attendance_client.patch(f"/api/biometric/admin/enrollments/{enrollment['id']}", json={"decision": "rejected", "note": "Please re-enroll."})
    assert rejected.status_code == 200 and rejected.json["status"] == "rejected"
    login_as(attendance_client, user_id, "contract_worker")
    assert attendance_client.post("/api/biometric/face/verify", data={"image": (BytesIO(b"frame"), "frame.jpg")}).status_code == 403
    with attendance_app.app_context():
        template = FaceBiometricEnrollment.query.filter_by(user_id=user_id).one()
        assert template.encrypted_template == "" and template.status == "rejected"


def test_revoked_face_requires_new_registration_and_approval(attendance_app, attendance_client, monkeypatch):
    from modules.attendance import biometric_routes
    attendance_app.config["BIOMETRIC_ENCRYPTION_KEY"] = base64.urlsafe_b64encode(b"V" * 32).decode("ascii")
    user_id = add_user(attendance_app, "contract_worker", "face-revoked")
    login_as(attendance_client, user_id, "contract_worker")
    monkeypatch.setattr(biometric_routes, "extract_embedding", lambda _: [0.25] * 128)
    monkeypatch.setattr(biometric_routes, "compare_embeddings", lambda _ref, _probe: (0.9, True))
    assert attendance_client.post("/api/biometric/consent", json={"consent": True}).status_code == 201
    frame = lambda: {"image": (BytesIO(b"frame"), "frame.jpg")}
    assert attendance_client.post("/api/biometric/face/enroll", data=frame()).status_code == 201
    hr_id = add_user(attendance_app, "hr_admin", "face-revoker")
    login_as(attendance_client, hr_id, "hr_admin")
    entry = attendance_client.get("/api/biometric/admin/enrollments").json["enrollments"][0]
    assert attendance_client.patch(f"/api/biometric/admin/enrollments/{entry['id']}", json={"decision": "approved"}).status_code == 200
    assert attendance_client.patch(f"/api/biometric/admin/enrollments/{entry['id']}", json={"decision": "revoked"}).status_code == 200
    login_as(attendance_client, user_id, "contract_worker")
    denied = attendance_client.post("/api/biometric/face/verify", data=frame())
    assert denied.status_code == 403
    assert attendance_client.post("/api/biometric/face/enroll", data=frame()).status_code == 201
    login_as(attendance_client, hr_id, "hr_admin")
    assert attendance_client.patch(f"/api/biometric/admin/enrollments/{entry['id']}", json={"decision": "approved"}).status_code == 200
    login_as(attendance_client, user_id, "contract_worker")
    verified = attendance_client.post("/api/biometric/face/verify", data=frame())
    assert verified.status_code == 200 and verified.json["action"] == "check_in"
    with attendance_app.app_context():
        enrollment = FaceBiometricEnrollment.query.filter_by(user_id=user_id).one()
        assert enrollment.status == "approved" and enrollment.encrypted_template.startswith("v1.")
        assert AttendanceRecord.query.filter_by(user_id=user_id).count() == 1


def test_fingerprint_demo_code_cannot_register_or_record_attendance(attendance_app, attendance_client):
    user_id = add_user(attendance_app, "contract_worker", "finger-demo")
    other_id = add_user(attendance_app, "contract_worker", "finger-other")
    login_as(attendance_client, user_id, "contract_worker")
    assert attendance_client.post("/api/biometric/fingerprint-demo/enroll", json={"demo_code": "worker-code-17"}).status_code == 410
    denied = attendance_client.post("/api/biometric/fingerprint-demo/verify", json={"demo_code": "worker-code-17"})
    assert denied.status_code == 403 and denied.json["verified"] is False
    with attendance_app.app_context():
        assert AttendanceRecord.query.filter_by(user_id=user_id).count() == 0

    attendance_app.attendance_test_clock["now"] = datetime(2026, 1, 12, 4, 30, tzinfo=timezone.utc)
    checked_again = attendance_client.post("/api/biometric/fingerprint-demo/verify", json={"demo_code": "worker-code-17"})
    assert checked_again.status_code == 403
    login_as(attendance_client, other_id, "contract_worker")
    other_account = attendance_client.post("/api/biometric/fingerprint-demo/verify", json={"demo_code": "worker-code-17"})
    assert other_account.status_code == 403
    with attendance_app.app_context():
        assert AttendanceRecord.query.filter_by(user_id=user_id).count() == 0
        assert FingerprintDemoCredential.query.filter_by(user_id=other_id).count() == 0


def test_punch_device_requires_auth_valid_timestamp_and_deduplicates_events(attendance_app, attendance_client):
    worker_id = add_user(attendance_app, "contract_worker", "device-worker")
    with attendance_app.app_context():
        worker = db.session.get(User, worker_id)
        worker.employee_id = "CW-DEV-009"
        db.session.commit()
    hr_id = add_user(attendance_app, "hr_admin", "device-admin")
    login_as(attendance_client, hr_id, "hr_admin")
    created = attendance_client.post("/api/biometric/admin/devices", json={"device_identifier": "GATE-A-01", "name": "North staff gate"})
    assert created.status_code == 201
    token = created.json["device_token"]
    device_id = created.json["device"]["id"]
    assert attendance_client.post("/api/punch-device/punch-in", json={}).status_code == 401
    auth = {"Authorization": f"Bearer {token}"}
    stale = attendance_client.post("/api/punch-device/punch-in", json={"event_id": "old-1", "employee_id": "CW-DEV-009", "timestamp": "2020-01-01T00:00:00Z"}, headers=auth)
    assert stale.status_code == 400
    event = {"event_id": "gate-a-001", "employee_id": "CW-DEV-009", "timestamp": "2026-01-12T03:30:00Z"}
    punched_in = attendance_client.post("/api/punch-device/punch-in", json=event, headers=auth)
    assert punched_in.status_code == 200 and punched_in.json["action"] == "check_in"
    duplicate = attendance_client.post("/api/punch-device/punch-in", json=event, headers=auth)
    assert duplicate.status_code == 409
    out_event = {"event_id": "gate-a-002", "employee_id": "CW-DEV-009", "timestamp": "2026-01-12T03:30:30Z"}
    punched_out = attendance_client.post("/api/punch-device/punch-out", json=out_event, headers=auth)
    assert punched_out.status_code == 200 and punched_out.json["action"] == "check_out"
    with attendance_app.app_context():
        record = AttendanceRecord.query.filter_by(user_id=worker_id).one()
        assert record.check_in_method == "punch_machine" and record.check_out_method == "punch_machine"
        device = db.session.get(AttendanceDevice, device_id)
        assert device.last_seen_at is not None and device.secret_hash != token and len(device.secret_hash) == 64
        assert PunchDeviceEvent.query.filter_by(device_id=device_id, accepted=True).count() == 2
        assert PunchDeviceSyncLog.query.filter_by(device_id=device_id, reason_code="stale_timestamp").count() == 1


def test_face_rate_limit_four_failures_no_lockout(attendance_app, attendance_client, monkeypatch):
    """Four genuine mismatches must NOT trigger lockout."""
    from modules.attendance import biometric_routes

    attendance_app.config["BIOMETRIC_ENCRYPTION_KEY"] = base64.urlsafe_b64encode(b"L" * 32).decode("ascii")
    user_id = add_user(attendance_app, "company_employee", "rate-limit-4")
    login_as(attendance_client, user_id, "company_employee")
    monkeypatch.setattr(biometric_routes, "extract_embedding", lambda _: [0.125] * 128)

    assert attendance_client.post("/api/biometric/consent", json={"consent": True}).status_code == 201
    assert attendance_client.post("/api/biometric/face/enroll", data={"image": (BytesIO(b"frame"), "frame.jpg")}).status_code == 201

    admin_id = add_user(attendance_app, "hr_admin", "rate-limit-4-admin")
    login_as(attendance_client, admin_id, "hr_admin")
    enrollment = next(row for row in attendance_client.get("/api/biometric/admin/enrollments").json["enrollments"] if row["user_id"] == user_id)
    assert attendance_client.patch(f"/api/biometric/admin/enrollments/{enrollment['id']}", json={"decision": "approved"}).status_code == 200

    login_as(attendance_client, user_id, "company_employee")
    monkeypatch.setattr(biometric_routes, "compare_embeddings", lambda _ref, _probe: (0.1, False))

    for i in range(4):
        response = attendance_client.post("/api/biometric/face/verify", data={"image": (BytesIO(b"bad-face"), "frame.jpg")})
        assert response.status_code == 401, f"Attempt {i+1} should be 401, got {response.status_code}"
        assert response.json["verified"] is False
        assert "retry_after_seconds" not in response.json


def test_face_rate_limit_fifth_failure_returns_429(attendance_app, attendance_client, monkeypatch):
    """Fifth genuine mismatch returns HTTP 429 with retry_after_seconds and Retry-After header."""
    from modules.attendance import biometric_routes

    attendance_app.config["BIOMETRIC_ENCRYPTION_KEY"] = base64.urlsafe_b64encode(b"F" * 32).decode("ascii")
    user_id = add_user(attendance_app, "company_employee", "rate-limit-5")
    login_as(attendance_client, user_id, "company_employee")
    monkeypatch.setattr(biometric_routes, "extract_embedding", lambda _: [0.125] * 128)

    assert attendance_client.post("/api/biometric/consent", json={"consent": True}).status_code == 201
    assert attendance_client.post("/api/biometric/face/enroll", data={"image": (BytesIO(b"frame"), "frame.jpg")}).status_code == 201

    admin_id = add_user(attendance_app, "hr_admin", "rate-limit-5-admin")
    login_as(attendance_client, admin_id, "hr_admin")
    enrollment = next(row for row in attendance_client.get("/api/biometric/admin/enrollments").json["enrollments"] if row["user_id"] == user_id)
    assert attendance_client.patch(f"/api/biometric/admin/enrollments/{enrollment['id']}", json={"decision": "approved"}).status_code == 200

    login_as(attendance_client, user_id, "company_employee")
    monkeypatch.setattr(biometric_routes, "compare_embeddings", lambda _ref, _probe: (0.1, False))

    for _ in range(4):
        attendance_client.post("/api/biometric/face/verify", data={"image": (BytesIO(b"bad-face"), "frame.jpg")})

    response = attendance_client.post("/api/biometric/face/verify", data={"image": (BytesIO(b"bad-face"), "frame.jpg")})
    assert response.status_code == 429
    assert "retry_after_seconds" in response.json
    assert response.json["retry_after_seconds"] >= 290
    assert "Retry-After" in response.headers
    assert int(response.headers["Retry-After"]) >= 290


def test_face_rate_limit_lockout_expires_after_five_minutes(attendance_app, attendance_client, monkeypatch):
    """Lockout expires after five minutes; subsequent requests work again."""
    from modules.attendance import biometric_routes
    from datetime import timedelta

    attendance_app.config["BIOMETRIC_ENCRYPTION_KEY"] = base64.urlsafe_b64encode(b"E" * 32).decode("ascii")
    user_id = add_user(attendance_app, "company_employee", "rate-limit-expire")
    login_as(attendance_client, user_id, "company_employee")
    monkeypatch.setattr(biometric_routes, "extract_embedding", lambda _: [0.125] * 128)

    assert attendance_client.post("/api/biometric/consent", json={"consent": True}).status_code == 201
    assert attendance_client.post("/api/biometric/face/enroll", data={"image": (BytesIO(b"frame"), "frame.jpg")}).status_code == 201

    admin_id = add_user(attendance_app, "hr_admin", "rate-limit-expire-admin")
    login_as(attendance_client, admin_id, "hr_admin")
    enrollment = next(row for row in attendance_client.get("/api/biometric/admin/enrollments").json["enrollments"] if row["user_id"] == user_id)
    assert attendance_client.patch(f"/api/biometric/admin/enrollments/{enrollment['id']}", json={"decision": "approved"}).status_code == 200

    login_as(attendance_client, user_id, "company_employee")
    monkeypatch.setattr(biometric_routes, "compare_embeddings", lambda _ref, _probe: (0.1, False))

    for _ in range(5):
        attendance_client.post("/api/biometric/face/verify", data={"image": (BytesIO(b"bad-face"), "frame.jpg")})

    # Verify locked
    monkeypatch.setattr(biometric_routes, "compare_embeddings", lambda _ref, _probe: (0.9, True))
    response = attendance_client.post("/api/biometric/face/verify", data={"image": (BytesIO(b"good-face"), "frame.jpg")})
    assert response.status_code == 429

    # Expire the lock by manipulating internal state
    with attendance_app.app_context():
        from modules.attendance.biometric_routes import _rate_limit_state
        if user_id in _rate_limit_state:
            test_now = attendance_app.attendance_test_clock["now"]
            _rate_limit_state[user_id]["locked_until"] = test_now - timedelta(minutes=1)

    # After expiry, should succeed
    response = attendance_client.post("/api/biometric/face/verify", data={"image": (BytesIO(b"good-face"), "frame.jpg")})
    assert response.status_code == 200
    assert response.json["verified"] is True


def test_face_rate_limit_invalid_images_do_not_count(attendance_app, attendance_client, monkeypatch):
    """Invalid images (400) must not count toward the five failures."""
    from modules.attendance import biometric_routes
    from modules.attendance.face_engine import FaceInputError

    attendance_app.config["BIOMETRIC_ENCRYPTION_KEY"] = base64.urlsafe_b64encode(b"I" * 32).decode("ascii")
    user_id = add_user(attendance_app, "company_employee", "rate-limit-invalid")
    login_as(attendance_client, user_id, "company_employee")
    monkeypatch.setattr(biometric_routes, "extract_embedding", lambda _: [0.125] * 128)

    assert attendance_client.post("/api/biometric/consent", json={"consent": True}).status_code == 201
    assert attendance_client.post("/api/biometric/face/enroll", data={"image": (BytesIO(b"frame"), "frame.jpg")}).status_code == 201

    admin_id = add_user(attendance_app, "hr_admin", "rate-limit-invalid-admin")
    login_as(attendance_client, admin_id, "hr_admin")
    enrollment = next(row for row in attendance_client.get("/api/biometric/admin/enrollments").json["enrollments"] if row["user_id"] == user_id)
    assert attendance_client.patch(f"/api/biometric/admin/enrollments/{enrollment['id']}", json={"decision": "approved"}).status_code == 200

    login_as(attendance_client, user_id, "company_employee")
    monkeypatch.setattr(biometric_routes, "compare_embeddings", lambda _ref, _probe: (0.1, False))

    # Clear any existing rate limit state for this user
    with attendance_app.app_context():
        from modules.attendance.biometric_routes import _rate_limit_state
        _rate_limit_state.pop(user_id, None)

    # Mock extract_embedding to raise FaceInputError for invalid images
    call_count = {"count": 0}
    def mock_extract_invalid(image_bytes):
        call_count["count"] += 1
        if call_count["count"] <= 3:
            raise FaceInputError("Invalid image")
        return [0.125] * 128
    monkeypatch.setattr(biometric_routes, "extract_embedding", mock_extract_invalid)

    # Three invalid images - should return 400, not count
    for _ in range(3):
        response = attendance_client.post("/api/biometric/face/verify", data={"image": (BytesIO(b"x" * 100), "tiny.jpg")})
        assert response.status_code == 400
        assert "retry_after_seconds" not in response.json

    # Verify rate limit state is still clean
    with attendance_app.app_context():
        from modules.attendance.biometric_routes import _rate_limit_state
        assert user_id not in _rate_limit_state or _rate_limit_state[user_id]["failures"] == 0

    # Now genuine mismatches still need 5
    monkeypatch.setattr(biometric_routes, "extract_embedding", lambda _: [0.125] * 128)
    for i in range(4):
        response = attendance_client.post("/api/biometric/face/verify", data={"image": (BytesIO(b"bad-face"), "frame.jpg")})
        assert response.status_code == 401

    response = attendance_client.post("/api/biometric/face/verify", data={"image": (BytesIO(b"bad-face"), "frame.jpg")})
    assert response.status_code == 429


def test_face_rate_limit_server_errors_do_not_count(attendance_app, attendance_client, monkeypatch):
    """Server errors (503) must not count toward the five failures."""
    from modules.attendance import biometric_routes

    attendance_app.config["BIOMETRIC_ENCRYPTION_KEY"] = base64.urlsafe_b64encode(b"S" * 32).decode("ascii")
    user_id = add_user(attendance_app, "company_employee", "rate-limit-server")
    login_as(attendance_client, user_id, "company_employee")

    assert attendance_client.post("/api/biometric/consent", json={"consent": True}).status_code == 201

    # Remove key to force 503, but mock extract_embedding to succeed
    monkeypatch.delenv("BIOMETRIC_ENCRYPTION_KEY", raising=False)
    attendance_app.config["BIOMETRIC_ENCRYPTION_KEY"] = None
    monkeypatch.setattr(biometric_routes, "extract_embedding", lambda _: [0.125] * 128)

    # Multiple server errors should not count - need a fresh user without existing enrollment
    server_user_id = add_user(attendance_app, "company_employee", "rate-limit-server-err")
    login_as(attendance_client, server_user_id, "company_employee")
    assert attendance_client.post("/api/biometric/consent", json={"consent": True}).status_code == 201

    for _ in range(5):
        response = attendance_client.post("/api/biometric/face/enroll", data={"image": (BytesIO(b"frame"), "frame.jpg")})
        assert response.status_code == 503
        assert "retry_after_seconds" not in response.json

    # Restore key and enroll the original user
    attendance_app.config["BIOMETRIC_ENCRYPTION_KEY"] = base64.urlsafe_b64encode(b"S" * 32).decode("ascii")
    login_as(attendance_client, user_id, "company_employee")
    assert attendance_client.post("/api/biometric/face/enroll", data={"image": (BytesIO(b"frame"), "frame.jpg")}).status_code == 201

    admin_id = add_user(attendance_app, "hr_admin", "rate-limit-server-admin")
    login_as(attendance_client, admin_id, "hr_admin")
    enrollment = next(row for row in attendance_client.get("/api/biometric/admin/enrollments").json["enrollments"] if row["user_id"] == user_id)
    assert attendance_client.patch(f"/api/biometric/admin/enrollments/{enrollment['id']}", json={"decision": "approved"}).status_code == 200

    login_as(attendance_client, user_id, "company_employee")
    monkeypatch.setattr(biometric_routes, "compare_embeddings", lambda _ref, _probe: (0.1, False))

    # Still need 5 genuine failures
    for _ in range(4):
        response = attendance_client.post("/api/biometric/face/verify", data={"image": (BytesIO(b"bad-face"), "frame.jpg")})
        assert response.status_code == 401

    response = attendance_client.post("/api/biometric/face/verify", data={"image": (BytesIO(b"bad-face"), "frame.jpg")})
    assert response.status_code == 429


def test_face_rate_limit_successful_verification_resets_failures(attendance_app, attendance_client, monkeypatch):
    """A successful verification resets the failure counter."""
    from modules.attendance import biometric_routes

    attendance_app.config["BIOMETRIC_ENCRYPTION_KEY"] = base64.urlsafe_b64encode(b"R" * 32).decode("ascii")
    user_id = add_user(attendance_app, "company_employee", "rate-limit-reset")
    login_as(attendance_client, user_id, "company_employee")
    monkeypatch.setattr(biometric_routes, "extract_embedding", lambda _: [0.125] * 128)

    assert attendance_client.post("/api/biometric/consent", json={"consent": True}).status_code == 201
    assert attendance_client.post("/api/biometric/face/enroll", data={"image": (BytesIO(b"frame"), "frame.jpg")}).status_code == 201

    admin_id = add_user(attendance_app, "hr_admin", "rate-limit-reset-admin")
    login_as(attendance_client, admin_id, "hr_admin")
    enrollment = next(row for row in attendance_client.get("/api/biometric/admin/enrollments").json["enrollments"] if row["user_id"] == user_id)
    assert attendance_client.patch(f"/api/biometric/admin/enrollments/{enrollment['id']}", json={"decision": "approved"}).status_code == 200

    login_as(attendance_client, user_id, "company_employee")
    monkeypatch.setattr(biometric_routes, "compare_embeddings", lambda _ref, _probe: (0.1, False))

    # Three failures
    for _ in range(3):
        response = attendance_client.post("/api/biometric/face/verify", data={"image": (BytesIO(b"bad-face"), "frame.jpg")})
        assert response.status_code == 401

    # Successful verification
    monkeypatch.setattr(biometric_routes, "compare_embeddings", lambda _ref, _probe: (0.9, True))
    response = attendance_client.post("/api/biometric/face/verify", data={"image": (BytesIO(b"good-face"), "frame.jpg")})
    assert response.status_code == 200
    assert response.json["verified"] is True

    # Failures reset - need 5 more to lock
    monkeypatch.setattr(biometric_routes, "compare_embeddings", lambda _ref, _probe: (0.1, False))
    for _ in range(4):
        response = attendance_client.post("/api/biometric/face/verify", data={"image": (BytesIO(b"bad-face"), "frame.jpg")})
        assert response.status_code == 401

    response = attendance_client.post("/api/biometric/face/verify", data={"image": (BytesIO(b"bad-face"), "frame.jpg")})
    assert response.status_code == 429


def test_face_rate_limit_locked_user_cannot_punch(attendance_app, attendance_client, monkeypatch):
    """A locked user cannot record attendance even with a valid face."""
    from modules.attendance import biometric_routes

    attendance_app.config["BIOMETRIC_ENCRYPTION_KEY"] = base64.urlsafe_b64encode(b"K" * 32).decode("ascii")
    user_id = add_user(attendance_app, "company_employee", "rate-limit-locked")
    login_as(attendance_client, user_id, "company_employee")
    monkeypatch.setattr(biometric_routes, "extract_embedding", lambda _: [0.125] * 128)

    assert attendance_client.post("/api/biometric/consent", json={"consent": True}).status_code == 201
    assert attendance_client.post("/api/biometric/face/enroll", data={"image": (BytesIO(b"frame"), "frame.jpg")}).status_code == 201

    admin_id = add_user(attendance_app, "hr_admin", "rate-limit-locked-admin")
    login_as(attendance_client, admin_id, "hr_admin")
    enrollment = next(row for row in attendance_client.get("/api/biometric/admin/enrollments").json["enrollments"] if row["user_id"] == user_id)
    assert attendance_client.patch(f"/api/biometric/admin/enrollments/{enrollment['id']}", json={"decision": "approved"}).status_code == 200

    login_as(attendance_client, user_id, "company_employee")
    monkeypatch.setattr(biometric_routes, "compare_embeddings", lambda _ref, _probe: (0.1, False))

    # Trigger lockout
    for _ in range(5):
        attendance_client.post("/api/biometric/face/verify", data={"image": (BytesIO(b"bad-face"), "frame.jpg")})

    # Now try with valid face - should still get 429
    monkeypatch.setattr(biometric_routes, "compare_embeddings", lambda _ref, _probe: (0.9, True))
    response = attendance_client.post("/api/biometric/face/verify", data={"image": (BytesIO(b"good-face"), "frame.jpg")})
    assert response.status_code == 429
    assert "retry_after_seconds" in response.json
    # 429 response from rate limit check does not include "verified" field
    assert "verified" not in response.json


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
