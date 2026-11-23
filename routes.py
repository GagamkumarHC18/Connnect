from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from flask import Blueprint, abort, current_app, g, jsonify, request, session
from sqlalchemy import or_
from sqlalchemy.exc import IntegrityError

from extensions import db
from models import User
from modules.attendance.models import AttendanceRecord, AttendanceSetting


attendance_bp = Blueprint("attendance", __name__, url_prefix="/api/attendance")
SELF_ROLES = {"company_employee", "contract_worker"}
STAFF_ROLES = SELF_ROLES | {"hr_admin"}
DEFAULT_STANDARD_MINUTES = 480


def _now_utc():
    clock = current_app.config.get("ATTENDANCE_CLOCK")
    value = clock() if clock else datetime.now(timezone.utc)
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _local_zone():
    name = current_app.config.get("ATTENDANCE_TIMEZONE", "UTC")
    try:
        return ZoneInfo(name)
    except ZoneInfoNotFoundError:
        current_app.logger.warning("Timezone data for ATTENDANCE_TIMEZONE %r is unavailable; using a built-in fallback", name)
        fallback_zones = {"UTC": timezone.utc, "Asia/Kolkata": timezone(timedelta(hours=5, minutes=30), name="Asia/Kolkata")}
        return fallback_zones.get(name, timezone.utc)


def _db_time(value):
    return value.astimezone(timezone.utc).replace(tzinfo=None)


def _minutes_worked(record, now=None):
    """Gross elapsed time from check-in to check-out/current time; legacy breaks remain stored."""
    cutoff = record.check_out_at or _db_time(now or _now_utc())
    return max(0, int((cutoff - record.check_in_at).total_seconds() // 60))


def _standard_minutes():
    setting = db.session.get(AttendanceSetting, "standard_daily_minutes")
    if setting:
        try:
            minutes = int(setting.value)
            if 60 <= minutes <= 1440:
                return minutes
        except (TypeError, ValueError):
            current_app.logger.error("Invalid standard daily attendance setting; using 8 hours")
    return DEFAULT_STANDARD_MINUTES


def _attendance_json(record, now=None, include_overtime=False):
    minutes = _minutes_worked(record, now)
    payload = {
        "id": record.id,
        "work_date": record.work_date.isoformat(),
        "check_in_at": record.check_in_at.isoformat() + "Z",
        "check_out_at": record.check_out_at.isoformat() + "Z" if record.check_out_at else None,
        "status": record.status,
        "working_minutes": minutes,
    }
    if include_overtime:
        standard = _standard_minutes()
        payload["regular_minutes"] = min(minutes, standard)
        payload["overtime_minutes"] = max(0, minutes - standard)
    return payload


@attendance_bp.before_request
def require_attendance_user():
    user_id = session.get("user_id")
    user = db.session.get(User, user_id) if user_id else None
    if user is None or not user.is_active or user.role != session.get("role"):
        abort(401)
    if user.role not in STAFF_ROLES:
        abort(403)
    g.attendance_user = user


def _require_self_role():
    if g.attendance_user.role not in SELF_ROLES:
        abort(403)


def _require_hr():
    if g.attendance_user.role != "hr_admin":
        abort(403)


def _current_open_record(lock=False):
    query = AttendanceRecord.query.filter_by(user_id=g.attendance_user.id, check_out_at=None).order_by(AttendanceRecord.check_in_at.desc())
    if lock and db.engine.dialect.name != "sqlite":
        query = query.with_for_update()
    return query.first()


@attendance_bp.get("/me")
def my_attendance():
    _require_self_role()
    page = AttendanceRecord.query.filter_by(user_id=g.attendance_user.id)
    today = _now_utc().astimezone(_local_zone()).date()
    record_today = page.filter_by(work_date=today).first()
    records = page.order_by(AttendanceRecord.work_date.desc()).limit(90).all()
    worker = g.attendance_user.role == "contract_worker"
    active = _current_open_record()
    return jsonify({
        "today": _attendance_json(record_today, include_overtime=worker) if record_today else None,
        "active": _attendance_json(active, include_overtime=worker) if active else None,
        "history": [_attendance_json(row, include_overtime=worker) for row in records],
        "standard_daily_minutes": _standard_minutes() if worker else None,
    })


@attendance_bp.get("/overtime/me")
def my_overtime():
    _require_self_role()
    if g.attendance_user.role != "contract_worker":
        abort(403)
    raw_month = request.args.get("month", _now_utc().astimezone(_local_zone()).strftime("%Y-%m"))
    try:
        month_start = datetime.strptime(raw_month, "%Y-%m").date().replace(day=1)
    except ValueError:
        return jsonify({"error": "Month must use YYYY-MM format."}), 400
    month_end = (month_start.replace(day=28) + timedelta(days=4)).replace(day=1)
    records = AttendanceRecord.query.filter(
        AttendanceRecord.user_id == g.attendance_user.id,
        AttendanceRecord.work_date >= month_start,
        AttendanceRecord.work_date < month_end,
    ).order_by(AttendanceRecord.work_date.desc()).all()
    rows = [_attendance_json(record, include_overtime=True) for record in records]
    return jsonify({
        "month": month_start.strftime("%Y-%m"),
        "standard_daily_minutes": _standard_minutes(),
        "total_overtime_minutes": sum(row["overtime_minutes"] for row in rows),
        "records": rows,
    })


@attendance_bp.get("/admin/overview")
def admin_attendance_overview():
    _require_hr()
    today = _now_utc().astimezone(_local_zone()).date()
    start_text = request.args.get("from", today.isoformat())
    end_text = request.args.get("to", start_text)
    month_text = request.args.get("month")
    search = request.args.get("q", "").strip()
    user_id = request.args.get("user_id", type=int)
    try:
        if month_text:
            start = datetime.strptime(month_text, "%Y-%m").date().replace(day=1)
            end = (start.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
        else:
            start = date.fromisoformat(start_text)
            end = date.fromisoformat(end_text)
    except ValueError:
        return jsonify({"error": "Use valid ISO dates or a YYYY-MM month filter."}), 400
    if end < start or (end - start).days > 366:
        return jsonify({"error": "Date range must be valid and no longer than 367 days."}), 400

    people_query = User.query.filter(User.role.in_(SELF_ROLES))
    if search:
        like = f"%{search}%"
        people_query = people_query.filter(or_(User.full_name.ilike(like), User.employee_id.ilike(like)))
    if user_id:
        people_query = people_query.filter(User.id == user_id)
    people = people_query.order_by(User.full_name.asc()).all()
    person_ids = [person.id for person in people]

    records_query = AttendanceRecord.query.filter(
        AttendanceRecord.work_date >= start,
        AttendanceRecord.work_date <= end,
        AttendanceRecord.user_id.in_(person_ids or [-1]),
    )
    records = records_query.order_by(AttendanceRecord.work_date.desc(), AttendanceRecord.check_in_at.desc()).all()
    people_by_id = {person.id: person for person in people}
    rows = []
    for record in records:
        person = people_by_id.get(record.user_id)
        if person is None:
            continue
        row = _attendance_json(record, include_overtime=person.role == "contract_worker")
        row.update({"user_id": person.id, "full_name": person.full_name, "employee_id": person.employee_id, "role": person.role})
        rows.append(row)

    absent = []
    # Absence is inferred only for a single selected date because CONNECT has no work schedule/calendar yet.
    if start == end:
        attended = {row["user_id"] for row in rows}
        active_people = [person for person in people if person.is_active]
        absent = [{
            "user_id": person.id, "full_name": person.full_name, "employee_id": person.employee_id,
            "role": person.role, "work_date": start.isoformat(), "status": "absent",
            "check_in_at": None, "check_out_at": None, "working_minutes": 0,
            "regular_minutes": 0 if person.role == "contract_worker" else None,
            "overtime_minutes": 0 if person.role == "contract_worker" else None,
        } for person in active_people if person.id not in attended]

    return jsonify({
        "from": start.isoformat(), "to": end.isoformat(), "records": rows, "absent": absent,
        "people": [{"id": person.id, "full_name": person.full_name, "employee_id": person.employee_id, "role": person.role} for person in people],
        "standard_daily_minutes": _standard_minutes(),
        "total_contract_overtime_minutes": sum(row.get("overtime_minutes", 0) or 0 for row in rows),
    })


@attendance_bp.route("/admin/settings", methods=["GET", "POST"])
def admin_attendance_settings():
    _require_hr()
    if request.method == "GET":
        return jsonify({"standard_daily_minutes": _standard_minutes(), "standard_daily_hours": _standard_minutes() / 60})
    payload = request.get_json(silent=True) or request.form
    try:
        hours = Decimal(str(payload.get("standard_daily_hours", "")))
        minutes_value = hours * 60
        minutes = int(minutes_value)
        if hours <= 0 or hours > 24 or minutes_value != minutes or minutes % 15 != 0:
            raise ValueError
    except (InvalidOperation, ValueError, TypeError):
        return jsonify({"error": "Standard daily hours must be between 0.25 and 24, in 15-minute increments."}), 400
    setting = db.session.get(AttendanceSetting, "standard_daily_minutes")
    if setting is None:
        setting = AttendanceSetting(key="standard_daily_minutes", value=str(minutes))
        db.session.add(setting)
    else:
        setting.value = str(minutes)
    db.session.commit()
    return jsonify({"standard_daily_minutes": minutes, "standard_daily_hours": minutes / 60}), 200


@attendance_bp.post("/check-in")
def check_in():
    _require_self_role()
    now = _now_utc()
    local_now = now.astimezone(_local_zone())
    if _current_open_record(lock=True):
        return jsonify({"error": "An attendance record is already open."}), 409
    record = AttendanceRecord(user_id=g.attendance_user.id, work_date=local_now.date(), check_in_at=_db_time(now), status="present")
    try:
        shift_start = time.fromisoformat(current_app.config.get("ATTENDANCE_SHIFT_START", "09:00"))
        grace = int(current_app.config.get("ATTENDANCE_GRACE_MINUTES", 15))
        scheduled = datetime.combine(local_now.date(), shift_start, tzinfo=_local_zone())
        if local_now > scheduled + timedelta(minutes=grace):
            record.status = "late"
        db.session.add(record)
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        return jsonify({"error": "Attendance has already been recorded for today."}), 409
    except (TypeError, ValueError):
        db.session.rollback()
        current_app.logger.exception("Invalid attendance shift configuration")
        return jsonify({"error": "Attendance schedule is not configured correctly."}), 500
    return jsonify({"attendance": _attendance_json(record, now, include_overtime=g.attendance_user.role == "contract_worker")}), 201


@attendance_bp.post("/check-out")
def check_out():
    _require_self_role()
    record = _current_open_record(lock=True)
    if record is None:
        return jsonify({"error": "There is no active attendance record to check out."}), 409
    now = _now_utc()
    record.check_out_at = _db_time(now)
    half_day_minutes = int(current_app.config.get("ATTENDANCE_HALF_DAY_MINUTES", 240))
    if _minutes_worked(record, now) < half_day_minutes:
        record.status = "half_day"
    db.session.commit()
    return jsonify({"attendance": _attendance_json(record, now, include_overtime=g.attendance_user.role == "contract_worker")}), 200


