"""HR attendance reports and company holiday calendar.

Adds an additive company_holidays table and HR-only report endpoints.
Existing attendance, workforce and payroll tables are never modified.
"""

from datetime import date, datetime, timedelta, timezone

from sqlalchemy import Column, MetaData, String, Table, insert, inspect, select, or_

from extensions import db
from models import User


def _utc_now_naive():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _local_zone_name():
    from flask import current_app
    return current_app.config.get("ATTENDANCE_TIMEZONE", "Asia/Kolkata")


def _local_zone():
    from zoneinfo import ZoneInfo
    try:
        return ZoneInfo(_local_zone_name())
    except Exception:
        return timezone(timedelta(hours=5, minutes=30), name="Asia/Kolkata")


def _utc_to_local_naive(utc_dt):
    """Convert a naive UTC datetime to a naive local (Asia/Kolkata) datetime."""
    if utc_dt is None:
        return None
    aware = utc_dt.replace(tzinfo=timezone.utc).astimezone(_local_zone())
    return aware.replace(tzinfo=None)


def _local_now_naive():
    return datetime.now(timezone.utc).astimezone(_local_zone()).replace(tzinfo=None)


class HolidayCalendar(db.Model):
    """Approved company holidays used by attendance reports."""

    __tablename__ = "company_holidays"

    id = db.Column(db.Integer, primary_key=True)
    holiday_date = db.Column(db.Date, nullable=False, unique=True, index=True)
    name = db.Column(db.String(120), nullable=False)
    description = db.Column(db.String(500), nullable=True)
    created_by = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=_utc_now_naive)
    user = db.relationship("User", foreign_keys=[created_by])


# Attendance report codes
CODE_PRESENT = "P"
CODE_ABSENT = "A"
CODE_WEEKLY_OFF = "W"
CODE_OTHER_OFF = "O"
CODE_HOLIDAY = "H"
CODE_UNSCHEDULED = "U"

CODE_LABELS = {
    CODE_PRESENT: "Present",
    CODE_ABSENT: "Absent",
    CODE_WEEKLY_OFF: "Weekly Off",
    CODE_OTHER_OFF: "Other Approved Off",
    CODE_HOLIDAY: "Company Holiday",
    CODE_UNSCHEDULED: "Not Scheduled",
}

ALL_CODES = [CODE_PRESENT, CODE_ABSENT, CODE_WEEKLY_OFF, CODE_OTHER_OFF, CODE_HOLIDAY]


def _person_schedule(user_id, work_date):
    """Determine a person's schedule classification for a work date.

    Returns (schedule_kind, assignment) where schedule_kind is one of:
    - "working": the person has an active shift assignment covering this date
      and the weekday is a working day in that assignment.
    - "weekly_off": an active assignment covers this date but the weekday is
      not a working day in that assignment.
    - "not_scheduled": no active assignment covers this date.
    """
    from modules.workforce.models import ShiftAssignment, WorkShift

    assignments = ShiftAssignment.query.join(WorkShift).filter(
        ShiftAssignment.user_id == user_id,
        ShiftAssignment.starts_on <= work_date,
        or_(ShiftAssignment.ends_on.is_(None), ShiftAssignment.ends_on >= work_date),
        WorkShift.active.is_(True),
    ).order_by(ShiftAssignment.starts_on.desc()).all()

    if not assignments:
        return ("not_scheduled", None)

    weekday = str(work_date.weekday())
    working = next((a for a in assignments if weekday in a.weekdays.split(",")), None)
    if working:
        return ("working", working)
    return ("weekly_off", assignments[0])


def _classify_person_on_date(user, work_date, records_by_user_date, holiday_dates):
    """Classify one person on one date into an attendance code.

    Returns a dict with code, schedule, record details.
    """
    result = {
        "user_id": user.id,
        "full_name": user.full_name,
        "employee_id": user.employee_id,
        "role": user.role,
        "work_date": work_date.isoformat(),
        "code": CODE_UNSCHEDULED,
        "schedule": "not_scheduled",
        "schedule_label": CODE_LABELS[CODE_UNSCHEDULED],
        "status": None,
        "check_in_at": None,
        "check_out_at": None,
        "working_minutes": 0,
        "break_minutes": 0,
        "is_late": False,
        "holiday_worked": False,
    }

    if work_date in holiday_dates:
        result["code"] = CODE_HOLIDAY
        result["schedule"] = "holiday"
        result["schedule_label"] = CODE_LABELS[CODE_HOLIDAY]
        record = records_by_user_date.get((user.id, work_date))
        if record is not None:
            result["status"] = record.status
            result["check_in_at"] = record.check_in_at
            result["check_out_at"] = record.check_out_at
            result["working_minutes"] = _minutes_worked(record)
            result["break_minutes"] = _break_minutes(record)
            result["is_late"] = record.status == "late"
            result["holiday_worked"] = True
        return result

    schedule_kind, assignment = _person_schedule(user.id, work_date)
    result["schedule"] = schedule_kind

    if schedule_kind == "not_scheduled":
        result["code"] = CODE_UNSCHEDULED
        result["schedule_label"] = CODE_LABELS[CODE_UNSCHEDULED]
        return result

    if schedule_kind == "weekly_off":
        result["code"] = CODE_WEEKLY_OFF
        result["schedule_label"] = CODE_LABELS[CODE_WEEKLY_OFF]
        return result

    # schedule_kind == "working"
    result["schedule_label"] = "Working day"
    record = records_by_user_date.get((user.id, work_date))
    if record is None:
        result["code"] = CODE_ABSENT
        result["schedule_label"] = "Working day (absent)"
        return result

    result["code"] = CODE_PRESENT
    result["status"] = record.status
    result["check_in_at"] = record.check_in_at
    result["check_out_at"] = record.check_out_at
    result["working_minutes"] = _minutes_worked(record)
    result["break_minutes"] = _break_minutes(record)
    result["is_late"] = record.status == "late"
    return result


def _minutes_worked(record):
    cutoff = record.check_out_at
    if cutoff is None:
        return 0
    return max(0, int((cutoff - record.check_in_at).total_seconds() // 60))


def _break_minutes(record):
    cutoff = record.check_out_at
    total = 0
    for interval in record.breaks:
        end = interval.ended_at or cutoff
        if end > interval.started_at:
            total += int((end - interval.started_at).total_seconds() // 60)
    return max(0, total)


def _month_range(year, month):
    first = date(year, month, 1)
    if month == 12:
        next_first = date(year + 1, 1, 1)
    else:
        next_first = date(year, month + 1, 1)
    return first, next_first - timedelta(days=1)


def _date_range(start, end):
    dates = []
    current = start
    while current <= end:
        dates.append(current)
        current += timedelta(days=1)
    return dates


MIGRATIONS = ("0001_company_holiday_calendar",)


def upgrade_reports_schema(engine):
    """Additive migration: create the company_holidays table if missing."""
    metadata = MetaData()
    versions = Table(
        "connect_reports_migrations", metadata,
        Column("version", String(100), primary_key=True),
    )
    versions.create(engine, checkfirst=True)

    with engine.begin() as connection:
        applied = set(connection.execute(select(versions.c.version)).scalars())
        for version in MIGRATIONS:
            if version in applied:
                continue
            HolidayCalendar.__table__.create(connection, checkfirst=True)
            connection.execute(insert(versions).values(version=version))
