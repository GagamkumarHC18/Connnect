"""HR attendance report pages, APIs, holiday management and exports.

All endpoints in this blueprint require HR Admin authorization.
Stored timestamps remain naive UTC; displayed/exported timestamps use Asia/Kolkata.
"""

import csv
import io
from datetime import date, datetime, timedelta, timezone

from flask import Blueprint, abort, current_app, flash, jsonify, redirect, render_template, request, session, url_for
from openpyxl import Workbook
from openpyxl.styles import Font
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.units import mm
from reportlab.pdfgen import canvas
from sqlalchemy import or_

from extensions import db
from models import User
from modules.attendance.models import AttendanceRecord
from modules.reports import (
    CODE_ABSENT, CODE_HOLIDAY, CODE_OTHER_OFF, CODE_PRESENT, CODE_UNSCHEDULED,
    CODE_WEEKLY_OFF, CODE_LABELS, ALL_CODES,
    _classify_person_on_date, _break_minutes, _date_range, _local_now_naive, _local_zone,
    _minutes_worked, _month_range, _utc_to_local_naive,
    upgrade_reports_schema,
)
from modules.reports import HolidayCalendar
from modules.workforce.models import ShiftAssignment, WorkShift


reports_bp = Blueprint("reports", __name__, url_prefix="/reports")
WORKER_ROLES = {"company_employee", "contract_worker"}


def _hr_only():
    if session.get("user_id") is None:
        abort(401)
    user = db.session.get(User, session.get("user_id"))
    if user is None or not user.is_active or user.approval_status != "approved" or user.role != session.get("role"):
        abort(401)
    if user.role != "hr_admin":
        abort(403)
    return user


def _worker_people():
    return User.query.filter(
        User.role.in_(WORKER_ROLES),
        User.is_active.is_(True),
        User.approval_status == "approved",
    ).order_by(User.full_name.asc()).all()


def _records_for_dates(user_ids, start, end):
    if not user_ids:
        return {}
    rows = AttendanceRecord.query.filter(
        AttendanceRecord.user_id.in_(user_ids),
        AttendanceRecord.work_date >= start,
        AttendanceRecord.work_date <= end,
    ).all()
    data = {}
    for record in rows:
        data[(record.user_id, record.work_date)] = record
    return data


def _holiday_dates(start, end):
    rows = HolidayCalendar.query.filter(
        HolidayCalendar.holiday_date >= start,
        HolidayCalendar.holiday_date <= end,
    ).all()
    return {row.holiday_date for row in rows}


def _local_time_label(naive_utc_dt):
    if naive_utc_dt is None:
        return "—"
    local = naive_utc_dt.replace(tzinfo=timezone.utc).astimezone(_local_zone())
    return local.strftime("%I:%M %p")


def _local_date_label(naive_utc_dt):
    if naive_utc_dt is None:
        return "—"
    local = naive_utc_dt.replace(tzinfo=timezone.utc).astimezone(_local_zone())
    return local.strftime("%d %b %Y, %I:%M %p")


def _classify_people(people, dates, holiday_dates):
    """Classify every person on every date. Returns list of per-person day entries."""
    user_ids = [p.id for p in people]
    records = _records_for_dates(user_ids, dates[0], dates[-1]) if dates else {}
    people_by_id = {p.id: p for p in people}

    per_person = []
    for person in people:
        days = []
        totals = {code: 0 for code in ALL_CODES}
        totals["unclassified"] = 0
        for work_date in dates:
            entry = _classify_person_on_date(person, work_date, records, holiday_dates)
            days.append(entry)
            totals[entry["code"]] = totals.get(entry["code"], 0) + 1
            if entry["code"] == CODE_UNSCHEDULED:
                totals["unclassified"] += 1
        per_person.append({
            "user_id": person.id,
            "full_name": person.full_name,
            "employee_id": person.employee_id,
            "role": person.role,
            "days": days,
            "totals": totals,
        })
    return per_person


def _aggregate_totals(per_person):
    totals = {code: 0 for code in ALL_CODES}
    totals["unclassified"] = 0
    for person in per_person:
        for code, value in person["totals"].items():
            totals[code] = totals.get(code, 0) + value
    return totals


@reports_bp.before_request
def _require_active_hr_account():
    user_id = session.get("user_id")
    user = db.session.get(User, user_id) if user_id else None
    if user is None or not user.is_active or user.approval_status != "approved" or user.role != session.get("role"):
        abort(401)


@reports_bp.get("")
def index():
    _hr_only()
    return redirect(url_for("reports.daily"))


@reports_bp.get("/daily")
def daily():
    _hr_only()
    date_str = request.args.get("date")
    if date_str:
        try:
            view_date = date.fromisoformat(date_str)
        except ValueError:
            flash("Enter a valid date.", "danger")
            view_date = _local_now_naive().date()
    else:
        view_date = _local_now_naive().date()
    return render_template("hr_reports_daily.html", view_date=view_date, date_str=view_date.isoformat(), code_labels=CODE_LABELS)


@reports_bp.get("/monthly")
def monthly():
    _hr_only()
    year = request.args.get("year", type=int)
    month = request.args.get("month", type=int)
    now = _local_now_naive()
    if not year or not month:
        year, month = now.year, now.month
    first, last = _month_range(year, month)
    month_dates = _date_range(first, last)
    return render_template("hr_reports_monthly.html", year=year, month=month, code_labels=CODE_LABELS, month_dates=[d.isoformat() for d in month_dates])


@reports_bp.get("/datewise")
def datewise():
    _hr_only()
    from_str = request.args.get("from")
    to_str = request.args.get("to")
    now = _local_now_naive().date()
    start = end = now
    if from_str:
        try:
            start = date.fromisoformat(from_str)
        except ValueError:
            flash("Invalid start date.", "danger")
    if to_str:
        try:
            end = date.fromisoformat(to_str)
        except ValueError:
            flash("Invalid end date.", "danger")
    if end < start:
        start, end = end, start
    return render_template("hr_reports_datewise.html", start=start, end=end, from_str=start.isoformat(), to_str=end.isoformat(), code_labels=CODE_LABELS)


@reports_bp.get("/holidays")
def holidays():
    _hr_only()
    rows = HolidayCalendar.query.order_by(HolidayCalendar.holiday_date.asc()).all()
    return render_template("hr_reports_holidays.html", holidays=rows)


# ---------------------------------------------------------------------------
# Report data APIs
# ---------------------------------------------------------------------------

@reports_bp.get("/api/daily")
def api_daily():
    _hr_only()
    date_str = request.args.get("date")
    if not date_str:
        return jsonify_error("date is required (YYYY-MM-DD)", 400)
    try:
        view_date = date.fromisoformat(date_str)
    except ValueError:
        return jsonify_error("date must use YYYY-MM-DD format", 400)

    people = _worker_people()
    holiday_dates = _holiday_dates(view_date, view_date)
    per_person = _classify_people(people, [view_date], holiday_dates)

    days_payload = []
    for person in per_person:
        entry = person["days"][0]
        days_payload.append({
            "user_id": entry["user_id"],
            "full_name": entry["full_name"],
            "employee_id": entry["employee_id"],
            "role": entry["role"],
            "work_date": entry["work_date"],
            "code": entry["code"],
            "code_label": CODE_LABELS[entry["code"]],
            "schedule": entry["schedule"],
            "schedule_label": entry["schedule_label"],
            "status": entry["status"],
            "check_in_at": entry["check_in_at"].isoformat() + "Z" if entry["check_in_at"] else None,
            "check_out_at": entry["check_out_at"].isoformat() + "Z" if entry["check_out_at"] else None,
            "check_in_local": _local_time_label(entry["check_in_at"]),
            "check_out_local": _local_time_label(entry["check_out_at"]),
            "working_minutes": entry["working_minutes"],
            "break_minutes": entry["break_minutes"],
            "is_late": entry["is_late"],
            "holiday_worked": entry["holiday_worked"],
        })

    totals = _aggregate_totals(per_person)
    return jsonify({
        "date": view_date.isoformat(),
        "people": days_payload,
        "totals": totals,
    })


@reports_bp.get("/api/monthly")
def api_monthly():
    _hr_only()
    year = request.args.get("year", type=int)
    month = request.args.get("month", type=int)
    now = _local_now_naive()
    if not year or not month:
        year, month = now.year, now.month
    try:
        first, last = _month_range(year, month)
    except ValueError:
        return jsonify_error("Invalid year or month", 400)

    people = _worker_people()
    dates = _date_range(first, last)
    holiday_dates = _holiday_dates(first, last)
    per_person = _classify_people(people, dates, holiday_dates)

    month_payload = []
    for person in per_person:
        day_map = {}
        for entry in person["days"]:
            day_map[entry["work_date"]] = {
                "code": entry["code"],
                "status": entry["status"],
                "check_in_local": _local_time_label(entry["check_in_at"]),
                "check_out_local": _local_time_label(entry["check_out_at"]),
                "working_minutes": entry["working_minutes"],
                "is_late": entry["is_late"],
                "holiday_worked": entry["holiday_worked"],
            }
        month_payload.append({
            "user_id": person["user_id"],
            "full_name": person["full_name"],
            "employee_id": person["employee_id"],
            "role": person["role"],
            "daily": day_map,
            "totals": person["totals"],
        })

    totals = _aggregate_totals(per_person)
    return jsonify({
        "year": year,
        "month": month,
        "dates": [d.isoformat() for d in dates],
        "people": month_payload,
        "totals": totals,
    })


@reports_bp.get("/api/datewise")
def api_datewise():
    _hr_only()
    from_str = request.args.get("from")
    to_str = request.args.get("to")
    if not from_str or not to_str:
        return jsonify_error("from and to are required (YYYY-MM-DD)", 400)
    try:
        start = date.fromisoformat(from_str)
        end = date.fromisoformat(to_str)
    except ValueError:
        return jsonify_error("from and to must use YYYY-MM-DD format", 400)
    if end < start:
        start, end = end, start
    if (end - start).days > 366:
        return jsonify_error("Date range must not exceed 367 days", 400)

    people = _worker_people()
    dates = _date_range(start, end)
    holiday_dates = _holiday_dates(start, end)
    per_person = _classify_people(people, dates, holiday_dates)

    daily_payload = []
    by_date = {}
    for work_date in dates:
        by_date[work_date.isoformat()] = []

    for person in per_person:
        for entry in person["days"]:
            row = {
                "user_id": entry["user_id"],
                "full_name": entry["full_name"],
                "employee_id": entry["employee_id"],
                "role": entry["role"],
                "work_date": entry["work_date"],
                "code": entry["code"],
                "code_label": CODE_LABELS[entry["code"]],
                "schedule": entry["schedule"],
                "status": entry["status"],
                "check_in_at": entry["check_in_at"].isoformat() + "Z" if entry["check_in_at"] else None,
                "check_out_at": entry["check_out_at"].isoformat() + "Z" if entry["check_out_at"] else None,
                "check_in_local": _local_time_label(entry["check_in_at"]),
                "check_out_local": _local_time_label(entry["check_out_at"]),
                "working_minutes": entry["working_minutes"],
                "is_late": entry["is_late"],
            }
            daily_payload.append(row)
            by_date[entry["work_date"]].append(row)

    totals = _aggregate_totals(per_person)
    return jsonify({
        "from": start.isoformat(),
        "to": end.isoformat(),
        "daily": daily_payload,
        "by_date": by_date,
        "totals": totals,
    })


# ---------------------------------------------------------------------------
# Holiday management APIs (HR only)
# ---------------------------------------------------------------------------

@reports_bp.get("/api/holidays")
def api_holidays():
    _hr_only()
    rows = HolidayCalendar.query.order_by(HolidayCalendar.holiday_date.asc()).all()
    return jsonify({
        "holidays": [{
            "id": row.id,
            "holiday_date": row.holiday_date.isoformat(),
            "name": row.name,
            "description": row.description or "",
            "created_by": row.created_by,
            "created_at": row.created_at.isoformat() if row.created_at else None,
        } for row in rows]
    })


@reports_bp.post("/api/holidays")
def api_holiday_create():
    _hr_only()
    payload = request.get_json(silent=True) or {}
    raw_date = (payload.get("holiday_date") or "").strip()
    name = (payload.get("name") or "").strip()
    description = (payload.get("description") or "").strip()

    if not raw_date or not name:
        return jsonify_error("Holiday date and name are required.", 400)
    if len(name) > 120:
        return jsonify_error("Holiday name must be 120 characters or fewer.", 400)
    if len(description) > 500:
        return jsonify_error("Description must be 500 characters or fewer.", 400)
    try:
        holiday_date = date.fromisoformat(raw_date)
    except ValueError:
        return jsonify_error("Holiday date must use YYYY-MM-DD format.", 400)

    if HolidayCalendar.query.filter_by(holiday_date=holiday_date).first():
        return jsonify_error("A holiday already exists on this date.", 409)

    holiday = HolidayCalendar(
        holiday_date=holiday_date,
        name=name,
        description=description or None,
        created_by=session.get("user_id"),
    )
    db.session.add(holiday)
    db.session.commit()
    return jsonify({"id": holiday.id, "holiday_date": holiday.holiday_date.isoformat()}), 201


@reports_bp.patch("/api/holidays/<int:holiday_id>")
def api_holiday_update(holiday_id):
    _hr_only()
    holiday = db.session.get(HolidayCalendar, holiday_id)
    if holiday is None:
        return jsonify_error("Holiday not found.", 404)
    payload = request.get_json(silent=True) or {}
    raw_date = payload.get("holiday_date")
    name = payload.get("name")
    description = payload.get("description")

    if raw_date is not None:
        raw_date = str(raw_date).strip()
        if not raw_date:
            return jsonify_error("Holiday date is required.", 400)
        try:
            holiday_date = date.fromisoformat(raw_date)
        except ValueError:
            return jsonify_error("Holiday date must use YYYY-MM-DD format.", 400)
        if holiday_date != holiday.holiday_date and HolidayCalendar.query.filter_by(holiday_date=holiday_date).first():
            return jsonify_error("A holiday already exists on this date.", 409)
        holiday.holiday_date = holiday_date

    if name is not None:
        name = str(name).strip()
        if not name:
            return jsonify_error("Holiday name is required.", 400)
        if len(name) > 120:
            return jsonify_error("Holiday name must be 120 characters or fewer.", 400)
        holiday.name = name

    if description is not None:
        description = str(description).strip()
        if len(description) > 500:
            return jsonify_error("Description must be 500 characters or fewer.", 400)
        holiday.description = description or None

    db.session.commit()
    return jsonify({"id": holiday.id, "holiday_date": holiday.holiday_date.isoformat(), "name": holiday.name})


@reports_bp.delete("/api/holidays/<int:holiday_id>")
def api_holiday_delete(holiday_id):
    _hr_only()
    holiday = db.session.get(HolidayCalendar, holiday_id)
    if holiday is None:
        return jsonify_error("Holiday not found.", 404)
    db.session.delete(holiday)
    db.session.commit()
    return jsonify({"status": "deleted"})


# ---------------------------------------------------------------------------
# Exports (CSV, XLSX, PDF) - HR only
# ---------------------------------------------------------------------------

def _export_payload():
    report = request.args.get("report")
    if report not in {"daily", "monthly", "datewise"}:
        return None, jsonify_error("report must be daily, monthly or datewise", 400)
    if report == "daily":
        date_str = request.args.get("date")
        if not date_str:
            return None, jsonify_error("date is required for daily report", 400)
        try:
            view_date = date.fromisoformat(date_str)
        except ValueError:
            return None, jsonify_error("date must use YYYY-MM-DD format", 400)
        people = _worker_people()
        holiday_dates = _holiday_dates(view_date, view_date)
        per_person = _classify_people(people, [view_date], holiday_dates)
        return {"report": "daily", "date": view_date, "people": per_person, "dates": [view_date], "totals": _aggregate_totals(per_person)}, None
    if report == "monthly":
        year = request.args.get("year", type=int)
        month = request.args.get("month", type=int)
        now = _local_now_naive()
        if not year or not month:
            year, month = now.year, now.month
        try:
            first, last = _month_range(year, month)
        except ValueError:
            return None, jsonify_error("Invalid year or month", 400)
        people = _worker_people()
        dates = _date_range(first, last)
        holiday_dates = _holiday_dates(first, last)
        per_person = _classify_people(people, dates, holiday_dates)
        return {"report": "monthly", "year": year, "month": month, "people": per_person, "dates": dates, "totals": _aggregate_totals(per_person)}, None
    # datewise
    from_str = request.args.get("from")
    to_str = request.args.get("to")
    if not from_str or not to_str:
        return None, jsonify_error("from and to are required for datewise report", 400)
    try:
        start = date.fromisoformat(from_str)
        end = date.fromisoformat(to_str)
    except ValueError:
        return None, jsonify_error("from and to must use YYYY-MM-DD format", 400)
    if end < start:
        start, end = end, start
    people = _worker_people()
    dates = _date_range(start, end)
    holiday_dates = _holiday_dates(start, end)
    per_person = _classify_people(people, dates, holiday_dates)
    return {"report": "datewise", "from": start, "to": end, "people": per_person, "dates": dates, "totals": _aggregate_totals(per_person)}, None


def jsonify_error(message, status=400):
    from flask import jsonify
    return jsonify({"error": message}), status


@reports_bp.get("/api/export/csv")
def export_csv():
    _hr_only()
    payload, err = _export_payload()
    if err:
        return err
    report = payload["report"]
    people = payload["people"]
    dates = payload["dates"]

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["CONNECT HR Attendance Report", report.title(), "Generated (Asia/Kolkata time)"])
    writer.writerow([])

    if report == "daily":
        view_date = payload["date"]
        writer.writerow(["Date", view_date.isoformat()])
        writer.writerow([])
        writer.writerow(["Name", "Employee ID", "Role", "Code", "Code Meaning", "Schedule",
                         "Check-in (IST)", "Check-out (IST)", "Working Minutes", "Late"])
        for person in people:
            entry = person["days"][0]
            writer.writerow([
                person["full_name"], person["employee_id"] or "", person["role"],
                entry["code"], CODE_LABELS[entry["code"]], entry["schedule_label"],
                _local_time_label(entry["check_in_at"]), _local_time_label(entry["check_out_at"]),
                entry["working_minutes"], "Yes" if entry["is_late"] else "No",
            ])
        writer.writerow([])
        writer.writerow(["Totals"] + [payload["totals"].get(code, 0) for code in ALL_CODES] + ["unclassified: " + str(payload["totals"]["unclassified"])])
    elif report == "monthly":
        writer.writerow(["Year", payload["year"], "Month", payload["month"]])
        writer.writerow([])
        header = ["Name", "Employee ID", "Role"] + [d.strftime("%d") for d in dates] + ["P", "A", "W", "O", "H", "Unscheduled"]
        writer.writerow(header)
        for person in people:
            row = [person["full_name"], person["employee_id"] or "", person["role"]]
            day_map = {d["work_date"]: d["code"] for d in person["days"]}
            for d in dates:
                row.append(day_map.get(d.isoformat(), CODE_UNSCHEDULED))
            row += [person["totals"].get(c, 0) for c in ALL_CODES] + [person["totals"]["unclassified"]]
            writer.writerow(row)
        writer.writerow([])
        writer.writerow(["Totals"] + [""] * (len(dates) + 2) + [payload["totals"].get(c, 0) for c in ALL_CODES] + [payload["totals"]["unclassified"]])
    else:
        writer.writerow(["From", payload["from"].isoformat(), "To", payload["to"].isoformat()])
        writer.writerow([])
        writer.writerow(["Date", "Name", "Employee ID", "Role", "Code", "Code Meaning", "Schedule",
                         "Check-in (IST)", "Check-out (IST)", "Working Minutes", "Late"])
        for entry in sorted(payload["people"], key=lambda p: p["user_id"]):
            pass
        # datewise: flatten per-day
        for person in people:
            for entry in person["days"]:
                writer.writerow([
                    entry["work_date"], person["full_name"], person["employee_id"] or "",
                    person["role"], entry["code"], CODE_LABELS[entry["code"]],
                    entry["schedule_label"], _local_time_label(entry["check_in_at"]),
                    _local_time_label(entry["check_out_at"]), entry["working_minutes"],
                    "Yes" if entry["is_late"] else "No",
                ])
        writer.writerow([])
        writer.writerow(["Totals"] + [payload["totals"].get(code, 0) for code in ALL_CODES] + ["unclassified: " + str(payload["totals"]["unclassified"])])

    filename = f"CONNECT-attendance-{report}-{datetime.now(_local_zone()).strftime('%Y%m%d')}.csv"
    response = current_app.response_class(output.getvalue(), mimetype="text/csv; charset=utf-8")
    response.headers["Content-Disposition"] = f"attachment; filename={filename}"
    response.headers["Cache-Control"] = "no-store"
    return response


@reports_bp.get("/api/export/xlsx")
def export_xlsx():
    _hr_only()
    payload, err = _export_payload()
    if err:
        return err
    report = payload["report"]
    people = payload["people"]
    dates = payload["dates"]

    wb = Workbook()
    ws = wb.active
    ws.title = "Attendance Report"

    ws.append(["CONNECT HR Attendance Report", report.title()])
    ws.append(["Generated (Asia/Kolkata time)", datetime.now(_local_zone()).strftime("%Y-%m-%d %H:%M %p")])
    ws.append([])

    if report == "daily":
        view_date = payload["date"]
        ws.append(["Date", view_date.isoformat()])
        ws.append([])
        header = ["Name", "Employee ID", "Role", "Code", "Code Meaning", "Schedule",
                  "Check-in (IST)", "Check-out (IST)", "Working Minutes", "Late"]
        ws.append(header)
        for cell in ws[ws.max_row]:
            cell.font = Font(bold=True)
        for person in people:
            entry = person["days"][0]
            ws.append([
                person["full_name"], person["employee_id"] or "", person["role"],
                entry["code"], CODE_LABELS[entry["code"]], entry["schedule_label"],
                _local_time_label(entry["check_in_at"]), _local_time_label(entry["check_out_at"]),
                entry["working_minutes"], "Yes" if entry["is_late"] else "No",
            ])
        ws.append([])
        ws.append(["Totals"] + [payload["totals"].get(code, 0) for code in ALL_CODES] + ["unclassified: " + str(payload["totals"]["unclassified"])])
    elif report == "monthly":
        ws.append(["Year", payload["year"], "Month", payload["month"]])
        ws.append([])
        header = ["Name", "Employee ID", "Role"] + [d.strftime("%d") for d in dates] + ["P", "A", "W", "O", "H", "Unscheduled"]
        ws.append(header)
        for cell in ws[ws.max_row]:
            cell.font = Font(bold=True)
        for person in people:
            row = [person["full_name"], person["employee_id"] or "", person["role"]]
            day_map = {d["work_date"]: d["code"] for d in person["days"]}
            for d in dates:
                row.append(day_map.get(d.isoformat(), CODE_UNSCHEDULED))
            row += [person["totals"].get(c, 0) for c in ALL_CODES] + [person["totals"]["unclassified"]]
            ws.append(row)
        ws.append([])
        ws.append(["Totals"] + [""] * (len(dates) + 2) + [payload["totals"].get(code, 0) for code in ALL_CODES] + [payload["totals"]["unclassified"]])
    else:
        ws.append(["From", payload["from"].isoformat(), "To", payload["to"].isoformat()])
        ws.append([])
        header = ["Date", "Name", "Employee ID", "Role", "Code", "Code Meaning", "Schedule",
                  "Check-in (IST)", "Check-out (IST)", "Working Minutes", "Late"]
        ws.append(header)
        for cell in ws[ws.max_row]:
            cell.font = Font(bold=True)
        flat = []
        for person in people:
            for entry in person["days"]:
                flat.append((entry["work_date"], person, entry))
        for work_date, person, entry in sorted(flat, key=lambda x: (x[0], x[1]["full_name"])):
            ws.append([
                entry["work_date"], person["full_name"], person["employee_id"] or "",
                person["role"], entry["code"], CODE_LABELS[entry["code"]],
                entry["schedule_label"], _local_time_label(entry["check_in_at"]),
                _local_time_label(entry["check_out_at"]), entry["working_minutes"],
                "Yes" if entry["is_late"] else "No",
            ])
        ws.append([])
        ws.append(["Totals"] + [payload["totals"].get(code, 0) for code in ALL_CODES] + ["unclassified: " + str(payload["totals"]["unclassified"])])

    output = io.BytesIO()
    wb.save(output)
    output.seek(0)
    filename = f"CONNECT-attendance-{report}-{datetime.now(_local_zone()).strftime('%Y%m%d')}.xlsx"
    response = current_app.response_class(output.getvalue(), mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    response.headers["Content-Disposition"] = f"attachment; filename={filename}"
    response.headers["Cache-Control"] = "no-store"
    return response


@reports_bp.get("/api/export/pdf")
def export_pdf():
    _hr_only()
    payload, err = _export_payload()
    if err:
        return err
    report = payload["report"]
    people = payload["people"]
    dates = payload["dates"]

    output = io.BytesIO()
    page = landscape(A4) if report == "monthly" else A4
    pdf = canvas.Canvas(output, pagesize=page)
    width, height = page
    x, y = 12 * mm, height - 12 * mm

    pdf.setFont("Helvetica-Bold", 14)
    pdf.drawString(x, y, f"CONNECT HR Attendance Report ({report.title()})")
    y -= 7 * mm
    pdf.setFont("Helvetica", 9)
    pdf.drawString(x, y, f"Generated: {datetime.now(_local_zone()).strftime('%d %b %Y, %I:%M %p')} IST")
    y -= 7 * mm

    if report == "daily":
        view_date = payload["date"]
        pdf.setFont("Helvetica-Bold", 10)
        pdf.drawString(x, y, f"Date: {view_date.isoformat()}")
        y -= 6 * mm
        pdf.setFont("Helvetica-Bold", 8)
        headers = ["Name", "ID", "Role", "Code", "Schedule", "Check-in", "Check-out", "Min", "Late"]
        col_x = [x, x + 45 * mm, x + 70 * mm, x + 95 * mm, x + 118 * mm, x + 150 * mm, x + 180 * mm, x + 210 * mm, x + 230 * mm]
        for i, h in enumerate(headers):
            pdf.drawString(col_x[i], y, h)
        y -= 5 * mm
        pdf.setFont("Helvetica", 8)
        for person in people:
            entry = person["days"][0]
            vals = [person["full_name"], person["employee_id"] or "", person["role"],
                    entry["code"], entry["schedule_label"][:16],
                    _local_time_label(entry["check_in_at"]), _local_time_label(entry["check_out_at"]),
                    str(entry["working_minutes"]), "Yes" if entry["is_late"] else "No"]
            for i, v in enumerate(vals):
                pdf.drawString(col_x[i], y, str(v)[:28])
            y -= 5 * mm
            if y < 20 * mm:
                pdf.showPage(); y = height - 12 * mm
    elif report == "monthly":
        year = payload["year"]
        month = payload["month"]
        pdf.setFont("Helvetica-Bold", 11)
        pdf.drawString(x, y, f"Monthly Attendance Report — {year:04d}-{month:02d}")
        y -= 6 * mm
        pdf.setFont("Helvetica", 9)
        pdf.drawString(x, y, f"Generated: {datetime.now(_local_zone()).strftime('%d %b %Y, %I:%M %p')} IST")
        y -= 8 * mm

        CODE_COLORS = None  # text-only PDF
        date_sections = []
        first_half = [d for d in dates if d.day <= 15]
        second_half = [d for d in dates if d.day > 15]
        if first_half:
            date_sections.append(("Days 1–15", first_half))
        if second_half:
            date_sections.append(("Days 16–end", second_half))

        col_name_w = 38 * mm
        col_id_w = 18 * mm
        col_role_w = 22 * mm
        col_day_w = 5 * mm
        col_tot_w = 7 * mm

        def draw_section_header(section_title, section_dates):
            nonlocal y
            pdf.setFont("Helvetica-Bold", 9)
            pdf.drawString(x, y, section_title)
            y -= 5 * mm
            pdf.setFont("Helvetica-Bold", 7)
            headers = ["Name", "ID", "Role"] + [d.strftime("%d") for d in section_dates] + ["P", "A", "W", "O", "H", "U"]
            col_xs = [x, x + col_name_w, x + col_name_w + col_id_w]
            cx = x + col_name_w + col_id_w + col_role_w
            for _ in section_dates:
                col_xs.append(cx)
                cx += col_day_w
            for tot_code in ["P", "A", "W", "O", "H", "U"]:
                col_xs.append(cx)
                cx += col_tot_w
            for i, h in enumerate(headers):
                pdf.drawString(col_xs[i], y, h)
            y -= 4 * mm
            return col_xs, cx

        def draw_person_row(person, section_dates, col_xs):
            nonlocal y
            day_map = {d["work_date"]: d["code"] for d in person["days"]}
            vals = [person["full_name"], person["employee_id"] or "", person["role"]]
            for d in section_dates:
                vals.append(day_map.get(d.isoformat(), CODE_UNSCHEDULED))
            vals += [str(person["totals"].get(c, 0)) for c in ["P", "A", "W", "O", "H", "U"]]
            pdf.setFont("Helvetica", 7)
            for i, v in enumerate(vals):
                pdf.drawString(col_xs[i], y, str(v)[:20])
            y -= 4 * mm

        for section_title, section_dates in date_sections:
            if y < 40 * mm:
                pdf.showPage()
                y = height - 12 * mm
                pdf.setFont("Helvetica-Bold", 11)
                pdf.drawString(x, y, f"Monthly Attendance Report — {year:04d}-{month:02d} (cont.)")
                y -= 6 * mm
            col_xs, _ = draw_section_header(section_title, section_dates)
            pdf.setFont("Helvetica", 7)
            for person in people:
                if y < 20 * mm:
                    pdf.showPage()
                    y = height - 12 * mm
                    col_xs, _ = draw_section_header(section_title + " (cont.)", section_dates)
                draw_person_row(person, section_dates, col_xs)
            y -= 4 * mm

        # Code legend
        y -= 2 * mm
        pdf.setFont("Helvetica-Bold", 9)
        pdf.drawString(x, y, "Code legend:")
        y -= 4 * mm
        pdf.setFont("Helvetica", 8)
        legend_items = [("P", "Present"), ("A", "Absent"), ("W", "Weekly Off"), ("H", "Company Holiday"), ("U", "Not Scheduled")]
        for code, label in legend_items:
            pdf.drawString(x, y, f"{code} = {label}")
            x += 22 * mm
            if x > width - 30 * mm:
                x = 12 * mm
                y -= 4 * mm
        x = 12 * mm
        y -= 6 * mm

        # Overall totals
        pdf.setFont("Helvetica-Bold", 9)
        pdf.drawString(x, y, "Overall Totals:")
        y -= 4 * mm
        pdf.setFont("Helvetica", 8)
        for code in ALL_CODES + ["unclassified"]:
            label = CODE_LABELS.get(code, "Unscheduled") if code != "unclassified" else "Unscheduled"
            pdf.drawString(x, y, f"{label}: {payload['totals'].get(code, 0)}")
            y -= 4 * mm
    else:
        pdf.setFont("Helvetica-Bold", 10)
        pdf.drawString(x, y, f"From: {payload['from'].isoformat()}  To: {payload['to'].isoformat()}")
        y -= 6 * mm
        pdf.setFont("Helvetica-Bold", 8)
        headers = ["Date", "Name", "Code", "Schedule", "Check-in", "Check-out", "Min"]
        col_x = [x, x + 30 * mm, x + 75 * mm, x + 92 * mm, x + 122 * mm, x + 152 * mm, x + 182 * mm]
        for i, h in enumerate(headers):
            pdf.drawString(col_x[i], y, h)
        y -= 5 * mm
        pdf.setFont("Helvetica", 8)
        flat = []
        for person in people:
            for entry in person["days"]:
                flat.append((entry["work_date"], person, entry))
        for work_date, person, entry in sorted(flat, key=lambda x: (x[0], x[1]["full_name"])):
            vals = [entry["work_date"], person["full_name"][:20], entry["code"],
                    entry["schedule_label"][:14], _local_time_label(entry["check_in_at"]),
                    _local_time_label(entry["check_out_at"]), str(entry["working_minutes"])]
            for i, v in enumerate(vals):
                pdf.drawString(col_x[i], y, str(v)[:22])
            y -= 4 * mm
            if y < 20 * mm:
                pdf.showPage(); y = height - 12 * mm

    y -= 4 * mm
    pdf.setFont("Helvetica-Bold", 9)
    pdf.drawString(x, y, "Totals:")
    y -= 4 * mm
    pdf.setFont("Helvetica", 8)
    for code in ALL_CODES + ["unclassified"]:
        label = CODE_LABELS.get(code, "Unscheduled") if code != "unclassified" else "Unscheduled"
        pdf.drawString(x, y, f"{label}: {payload['totals'].get(code, 0)}")
        y -= 4 * mm

    pdf.save()
    output.seek(0)
    filename = f"CONNECT-attendance-{report}-{datetime.now(_local_zone()).strftime('%Y%m%d')}.pdf"
    response = current_app.response_class(output.getvalue(), mimetype="application/pdf")
    response.headers["Content-Disposition"] = f"attachment; filename={filename}"
    response.headers["Cache-Control"] = "no-store"
    return response
