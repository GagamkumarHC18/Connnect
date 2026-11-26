"""Role-checked shifts, timesheets, overtime and configurable payroll pages."""

import calendar
import csv
import json
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from functools import wraps
from io import BytesIO, StringIO

from flask import Blueprint, abort, current_app, flash, g, make_response, redirect, render_template, request, session, url_for
from sqlalchemy.exc import IntegrityError
from sqlalchemy import or_

from extensions import db
from models import User
from modules.attendance.models import AttendanceRecord
from modules.auth.models import UserNotification
from modules.workforce.models import (
    OvertimeReview, PayrollPolicy, PayrollRun, Payslip, SalaryStructure,
    ShiftAssignment, Timesheet, TimesheetLine, WorkShift, WorkforceAuditLog,
    assignment_for_day,
)


workforce_bp = Blueprint("workforce", __name__, url_prefix="/workforce")
WORKER_ROLES = {"company_employee", "contract_worker"}
MONEY = Decimal("0.01")


@workforce_bp.before_request
def require_active_account():
    user_id = session.get("user_id")
    user = db.session.get(User, user_id) if user_id else None
    if user is None or not user.is_active or user.approval_status != "approved" or user.role != session.get("role"):
        abort(401)
    g.workforce_user = user


def _hr_only():
    if g.workforce_user.role != "hr_admin":
        abort(403)


def _person_only():
    if g.workforce_user.role not in WORKER_ROLES:
        abort(403)


def _audit(action, entity_type, entity_id=None, subject_id=None, details=None):
    db.session.add(WorkforceAuditLog(
        actor_id=g.workforce_user.id, subject_user_id=subject_id,
        action=action, entity_type=entity_type, entity_id=entity_id,
        details=json.dumps(details, separators=(",", ":"), sort_keys=True) if details else None,
    ))


def _notify(user_id, title, message):
    db.session.add(UserNotification(user_id=user_id, title=title, message=message))


def _period(year, month):
    start = date(year, month, 1)
    end = date(year + (month == 12), 1 if month == 12 else month + 1, 1)
    return start, end


def _selected_period():
    value = request.values.get("month", datetime.now(timezone.utc).astimezone(__import__("zoneinfo").ZoneInfo(current_app.config.get("ATTENDANCE_TIMEZONE","Asia/Kolkata"))).strftime("%Y-%m"))
    try:
        parsed = datetime.strptime(value, "%Y-%m")
        return parsed.year, parsed.month
    except (ValueError, TypeError):
        return None, None


def _decimal(raw, label, minimum=Decimal("0"), optional=False):
    if optional and (raw is None or str(raw).strip() == ""):
        return None
    try:
        value = Decimal(str(raw).strip()).quantize(MONEY, rounding=ROUND_HALF_UP)
    except (InvalidOperation, ValueError, TypeError):
        raise ValueError(f"Enter a valid amount for {label}.")
    if not value.is_finite() or value < minimum or value > Decimal("999999999.99"):
        raise ValueError(f"{label} must be between {minimum} and 999999999.99.")
    return value


def _minutes_worked(record):
    from modules.attendance.routes import _minutes_worked as net_minutes
    return net_minutes(record)


def _standard_minutes():
    from modules.attendance.routes import _standard_minutes as standard_minutes
    return standard_minutes()


def _overtime_minutes(record):
    if record.user.role != "contract_worker" or record.check_out_at is None:
        return 0
    return max(0, _minutes_worked(record) - _standard_minutes())


def _review_status(record):
    if record.user.role != "contract_worker":
        return "not_applicable"
    minutes = _overtime_minutes(record)
    if minutes == 0:
        return "not_applicable"
    review = OvertimeReview.query.filter_by(attendance_id=record.id).first()
    return review.status if review else "pending"


def _payslip_amount(value):
    return Decimal(value or 0).quantize(MONEY, rounding=ROUND_HALF_UP)


@workforce_bp.route("/shifts", methods=["GET", "POST"])
def shifts():
    if request.method == "POST":
        _hr_only()
        action = request.form.get("action", "create")
        if action not in {"create", "edit"}:
            abort(400)
        name = request.form.get("name", "").strip()
        try:
            start_time = time.fromisoformat(request.form.get("start_time", ""))
            end_time = time.fromisoformat(request.form.get("end_time", ""))
            grace = int(request.form.get("grace_minutes", "15"))
        except (ValueError, TypeError):
            flash("Enter a shift name, valid start and end times, and a grace period.", "danger")
            return redirect(url_for("workforce.shifts"))
        if not name or len(name) > 100 or not 0 <= grace <= 240:
            flash("Shift name is required and grace time must be 0–240 minutes.", "danger")
            return redirect(url_for("workforce.shifts"))
        shift_id = request.form.get("shift_id", type=int)
        shift = db.session.get(WorkShift, shift_id) if action == "edit" else WorkShift(created_by=g.workforce_user.id)
        if shift is None:
            abort(404)
        shift.name, shift.start_time, shift.end_time, shift.grace_minutes = name, start_time, end_time, grace
        shift.active = request.form.get("active", "on") == "on"
        db.session.add(shift)
        try:
            db.session.flush()
            _audit("shift_created" if action == "create" else "shift_updated", "work_shift", shift.id)
            db.session.commit()
        except IntegrityError:
            db.session.rollback()
            flash("A shift with this name already exists.", "danger")
            return redirect(url_for("workforce.shifts"))
        flash("Shift saved.", "success")
        return redirect(url_for("workforce.shifts"))

    if g.workforce_user.role == "hr_admin":
        shifts_list = WorkShift.query.order_by(WorkShift.active.desc(), WorkShift.start_time).all()
        people = User.query.filter(User.role.in_(WORKER_ROLES), User.is_active.is_(True), User.approval_status == "approved").order_by(User.full_name).all()
        assignments = ShiftAssignment.query.order_by(ShiftAssignment.starts_on.desc()).limit(100).all()
        return render_template("workforce_shifts.html", is_hr=True, shifts=shifts_list, people=people, assignments=assignments, my_assignments=[])
    _person_only()
    today = date.today()
    assignments = ShiftAssignment.query.filter_by(user_id=g.workforce_user.id).order_by(ShiftAssignment.starts_on.desc()).all()
    current_assignments = [item for item in assignments if item.ends_on is None or item.ends_on >= today]
    return render_template("workforce_shifts.html", is_hr=False, shifts=[], people=[], assignments=[], my_assignments=current_assignments)


@workforce_bp.post("/shifts/assign")
def assign_shift():
    _hr_only()
    user = db.session.get(User, request.form.get("user_id", type=int))
    shift = db.session.get(WorkShift, request.form.get("shift_id", type=int))
    try:
        starts_on = date.fromisoformat(request.form.get("starts_on", ""))
        ends_raw = request.form.get("ends_on", "").strip()
        ends_on = date.fromisoformat(ends_raw) if ends_raw else None
    except ValueError:
        flash("Choose valid assignment dates.", "danger")
        return redirect(url_for("workforce.shifts"))
    weekdays = request.form.getlist("weekdays")
    if user is None or user.role not in WORKER_ROLES or not user.is_active or user.approval_status != "approved":
        flash("Choose an active, approved employee or contract worker.", "danger")
    elif shift is None or not shift.active:
        flash("Choose an active shift.", "danger")
    elif ends_on and ends_on < starts_on:
        flash("The end date must be the same as or after the start date.", "danger")
    elif not weekdays or any(day not in {str(i) for i in range(7)} for day in weekdays):
        flash("Choose at least one working day.", "danger")
    else:
        overlap_filters = [
            ShiftAssignment.user_id == user.id,
            or_(ShiftAssignment.ends_on.is_(None), ShiftAssignment.ends_on >= starts_on),
        ]
        if ends_on is not None:
            overlap_filters.append(ShiftAssignment.starts_on <= ends_on)
        existing = ShiftAssignment.query.filter(*overlap_filters).first()
        if existing:
            flash("This person already has a shift assigned during those dates. End the current assignment first.", "warning")
        else:
            assignment = ShiftAssignment(
                user_id=user.id, shift_id=shift.id, starts_on=starts_on, ends_on=ends_on,
                weekdays=",".join(sorted(set(weekdays))), assigned_by=g.workforce_user.id,
            )
            db.session.add(assignment)
            _notify(user.id, "New shift assigned", f"HR assigned you to {shift.name} starting {starts_on.isoformat()}.")
            db.session.flush()
            _audit("shift_assigned", "shift_assignment", assignment.id, user.id, {"shift_id": shift.id})
            db.session.commit()
            flash("Shift assigned and the person was notified.", "success")
    return redirect(url_for("workforce.shifts"))


@workforce_bp.route("/overtime", methods=["GET", "POST"])
def overtime_review():
    _hr_only()
    if request.method == "POST":
        attendance_id = request.form.get("attendance_id", type=int)
        record = db.session.get(AttendanceRecord, attendance_id)
        decision = request.form.get("decision", "")
        note = request.form.get("note", "").strip() or None
        minutes = _overtime_minutes(record) if record else 0
        if record is None or record.user.role != "contract_worker" or minutes <= 0 or record.check_out_at is None:
            flash("This record has no completed contract-worker overtime to review.", "danger")
        elif decision not in {"approved", "rejected"} or (note and len(note) > 500):
            flash("Choose Approve or Reject and keep the note under 500 characters.", "danger")
        else:
            review = OvertimeReview.query.filter_by(attendance_id=record.id).first()
            if review and review.status != "pending":
                flash("This overtime has already been reviewed.", "warning")
            else:
                if review is None:
                    review = OvertimeReview(attendance_id=record.id, user_id=record.user_id, minutes=minutes)
                    db.session.add(review)
                review.status, review.minutes = decision, minutes
                review.reviewed_by, review.reviewed_at, review.note = g.workforce_user.id, datetime.now(timezone.utc).replace(tzinfo=None), note
                _audit(f"overtime_{decision}", "overtime_review", record.id, record.user_id, {"minutes": minutes})
                _notify(record.user_id, f"Overtime {decision}", f"Your overtime for {record.work_date.isoformat()} was {decision}." + (f" HR note: {note}" if note else ""))
                db.session.commit()
                flash(f"Overtime {decision} and the worker was notified.", "success")
        return redirect(url_for("workforce.overtime_review"))
    records = AttendanceRecord.query.join(User).filter(
        User.role == "contract_worker", AttendanceRecord.check_out_at.is_not(None),
    ).order_by(AttendanceRecord.work_date.desc()).limit(300).all()
    rows = []
    for record in records:
        minutes = _overtime_minutes(record)
        if minutes <= 0:
            continue
        review = OvertimeReview.query.filter_by(attendance_id=record.id).first()
        rows.append({"record": record, "minutes": minutes, "review": review})
    return render_template("workforce_overtime.html", rows=rows)


def _timesheet_period_rows(user, year, month):
    start, end = _period(year, month)
    records = AttendanceRecord.query.filter(
        AttendanceRecord.user_id == user.id,
        AttendanceRecord.work_date >= start,
        AttendanceRecord.work_date < end,
    ).order_by(AttendanceRecord.work_date).all()
    return records


@workforce_bp.route("/timesheets", methods=["GET", "POST"])
def timesheets():
    year, month = _selected_period()
    if year is None:
        flash("Choose a valid month.", "danger")
        return redirect(url_for("workforce.timesheets"))
    if g.workforce_user.role == "hr_admin":
        if request.method == "POST":
            _hr_only()
            sheet = db.session.get(Timesheet, request.form.get("timesheet_id", type=int))
            decision, note = request.form.get("decision", ""), request.form.get("note", "").strip() or None
            if sheet is None:
                abort(404)
            if sheet.status != "submitted" or decision not in {"approved", "rejected"} or (note and len(note) > 500):
                flash("Only submitted timesheets can be approved or rejected.", "warning")
            else:
                sheet.status, sheet.reviewed_by = decision, g.workforce_user.id
                sheet.reviewed_at, sheet.review_note = datetime.now(timezone.utc).replace(tzinfo=None), note
                _audit(f"timesheet_{decision}", "timesheet", sheet.id, sheet.user_id)
                _notify(sheet.user_id, f"Timesheet {decision}", f"Your {sheet.year}-{sheet.month:02d} timesheet was {decision}." + (f" HR note: {note}" if note else ""))
                db.session.commit()
                flash("Timesheet decision saved and the person was notified.", "success")
            return redirect(url_for("workforce.timesheets", month=f"{year:04d}-{month:02d}"))
        sheets = Timesheet.query.filter_by(year=year, month=month).order_by(Timesheet.status, Timesheet.user_id).all()
        return render_template("workforce_timesheet.html", is_hr=True, year=year, month=month, sheet=None, records=[], sheets=sheets)

    _person_only()
    user = g.workforce_user
    if request.method == "POST":
        if request.form.get("action") != "submit":
            abort(400)
        records = _timesheet_period_rows(user, year, month)
        if not records:
            flash("There are no attendance records for this month yet.", "warning")
            return redirect(url_for("workforce.timesheets", month=f"{year:04d}-{month:02d}"))
        if any(record.check_out_at is None for record in records):
            flash("Finish your open attendance record before sending this timesheet.", "warning")
            return redirect(url_for("workforce.timesheets", month=f"{year:04d}-{month:02d}"))
        sheet = Timesheet.query.filter_by(user_id=user.id, year=year, month=month).first()
        if sheet and sheet.status in {"submitted", "approved"}:
            flash("This timesheet has already been sent or approved.", "warning")
            return redirect(url_for("workforce.timesheets", month=f"{year:04d}-{month:02d}"))
        if sheet is None:
            sheet = Timesheet(user_id=user.id, year=year, month=month)
            db.session.add(sheet)
            db.session.flush()
        else:
            sheet.lines.clear()
        for record in records:
            overtime = _overtime_minutes(record)
            review = OvertimeReview.query.filter_by(attendance_id=record.id).first() if overtime else None
            if overtime and (review is None or review.status == "pending"):
                flash("HR must review this month's contract-worker overtime before you submit your timesheet.", "warning")
                db.session.rollback()
                return redirect(url_for("workforce.timesheets", month=f"{year:04d}-{month:02d}"))
            approved_overtime = overtime if review and review.status == "approved" else 0
            sheet.lines.append(TimesheetLine(
                attendance_id=record.id, work_date=record.work_date,
                working_minutes=_minutes_worked(record),
                break_minutes=sum(max(0, int(((item.ended_at or record.check_out_at) - item.started_at).total_seconds() // 60)) for item in record.breaks),
                approved_overtime_minutes=approved_overtime,
                attendance_status=record.status,
            ))
        sheet.status, sheet.submitted_at = "submitted", datetime.now(timezone.utc).replace(tzinfo=None)
        _notify(g.workforce_user.id, "Timesheet sent", f"Your {year}-{month:02d} timesheet was sent to HR for review.")
        db.session.flush()
        _audit("timesheet_submitted", "timesheet", sheet.id, user.id)
        db.session.commit()
        flash("Timesheet sent to HR for review.", "success")
        return redirect(url_for("workforce.timesheets", month=f"{year:04d}-{month:02d}"))
    sheet = Timesheet.query.filter_by(user_id=user.id, year=year, month=month).first()
    records = _timesheet_period_rows(user, year, month)
    record_rows = []
    for record in records:
        overtime = _overtime_minutes(record)
        review = OvertimeReview.query.filter_by(attendance_id=record.id).first() if overtime else None
        record_rows.append({
            "work_date": record.work_date,
            "check_in_at": record.check_in_at,
            "check_out_at": record.check_out_at,
            "break_minutes": sum(max(0, int(((item.ended_at or record.check_out_at or datetime.now(timezone.utc).replace(tzinfo=None)) - item.started_at).total_seconds() // 60)) for item in record.breaks),
            "working_minutes": _minutes_worked(record),
            "approved_overtime_minutes": overtime if review and review.status == "approved" else 0,
            "status": record.status,
        })
    return render_template("workforce_timesheet.html", is_hr=False, year=year, month=month, sheet=sheet, records=record_rows, sheets=[])


def _current_salary(user_id, first, last):
    return SalaryStructure.query.filter(
        SalaryStructure.user_id == user_id,
        SalaryStructure.effective_from <= first,
        or_(SalaryStructure.effective_to.is_(None), SalaryStructure.effective_to >= last),
    ).order_by(SalaryStructure.effective_from.desc()).first()


def _policy_for_period(first):
    return PayrollPolicy.query.filter(PayrollPolicy.effective_from <= first).order_by(PayrollPolicy.effective_from.desc()).first()


def _calculate_contribution(wage, rate, cap, name):
    if rate is None or cap is None:
        raise ValueError(f"Configure the {name} rate and wage limit before generating payroll.")
    if rate < 0 or rate > 1:
        raise ValueError(f"The configured {name} rate must be between 0 and 1.")
    base = min(wage, Decimal(cap))
    return (base * Decimal(rate)).quantize(MONEY, rounding=ROUND_HALF_UP)


def _generate_payroll(year, month):
    first, next_month = _period(year, month)
    last = next_month - timedelta(days=1)
    if PayrollRun.query.filter_by(year=year, month=month).first():
        raise ValueError("A payroll run already exists for this month. Duplicate runs are not allowed.")
    policy = _policy_for_period(first)
    if policy is None:
        raise ValueError("Set an effective payroll policy before generating payroll. Contribution rules are not pre-filled.")
    sheets = Timesheet.query.filter_by(year=year, month=month, status="approved").all()
    if not sheets:
        raise ValueError("There are no HR-approved timesheets for this month.")
    sheet_by_user = {sheet.user_id: sheet for sheet in sheets}
    people = User.query.filter(
        User.id.in_(sheet_by_user.keys()), User.role.in_(WORKER_ROLES),
        User.is_active.is_(True), User.approval_status == "approved",
    ).order_by(User.full_name).all()
    if len(people) != len(sheet_by_user):
        raise ValueError("One or more approved timesheets belong to an inactive or unapproved account.")

    slips = []
    for person in people:
        sheet = sheet_by_user[person.id]
        salary = _current_salary(person.id, first, last)
        if salary is None:
            raise ValueError(f"Add a salary structure covering the full month for {person.full_name}.")
        basic, hra = Decimal(salary.basic), Decimal(salary.hra)
        allowances, other = Decimal(salary.allowances), Decimal(salary.other_deductions)
        overtime_minutes = sum(line.approved_overtime_minutes for line in sheet.lines)
        overtime_pay = Decimal("0.00")
        if overtime_minutes:
            if salary.overtime_hourly_rate is None:
                raise ValueError(f"Set an overtime rate for {person.full_name} before generating payroll.")
            overtime_pay = (Decimal(salary.overtime_hourly_rate) * overtime_minutes / Decimal(60)).quantize(MONEY, rounding=ROUND_HALF_UP)
        gross = basic + hra + allowances + overtime_pay
        employee_epf = employer_epf = employee_esi = employer_esi = Decimal("0.00")
        if salary.epf_eligible:
            if policy.epf_wage_basis not in {"basic", "gross"}:
                raise ValueError("Choose the approved PF wage basis before generating eligible payroll.")
            epf_wage = basic if policy.epf_wage_basis == "basic" else gross
            employee_epf = _calculate_contribution(epf_wage, policy.epf_employee_rate, policy.epf_wage_cap, "employee PF")
            employer_epf = _calculate_contribution(epf_wage, policy.epf_employer_rate, policy.epf_wage_cap, "employer PF")
        if salary.esi_eligible:
            if policy.esi_wage_basis not in {"basic", "gross"}:
                raise ValueError("Choose the approved ESI wage basis before generating eligible payroll.")
            esi_wage = basic if policy.esi_wage_basis == "basic" else gross
            employee_esi = _calculate_contribution(esi_wage, policy.esi_employee_rate, policy.esi_wage_limit, "employee ESI")
            employer_esi = _calculate_contribution(esi_wage, policy.esi_employer_rate, policy.esi_wage_limit, "employer ESI")
        net = gross - employee_epf - employee_esi - other
        if net < 0:
            raise ValueError(f"Deductions exceed gross salary for {person.full_name}.")
        regular_minutes = sum(line.working_minutes for line in sheet.lines)
        slips.append(Payslip(
            user_id=person.id, role=person.role, employee_id_snapshot=person.employee_id,
            designation_snapshot=person.job_title, attendance_days=len(sheet.lines),
            regular_minutes=regular_minutes, overtime_minutes=overtime_minutes,
            basic=basic, hra=hra, allowances=allowances, overtime_pay=overtime_pay,
            gross=gross, employee_epf=employee_epf, employee_esi=employee_esi,
            other_deductions=other, net_payable=net, employer_epf=employer_epf, employer_esi=employer_esi,
        ))
    run = PayrollRun(year=year, month=month, status="draft", created_by=g.workforce_user.id)
    run.payslips.extend(slips)
    db.session.add(run)
    db.session.flush()
    _audit("payroll_generated", "payroll_run", run.id, details={"year": year, "month": month, "payslip_count": len(slips)})
    db.session.commit()
    return run


@workforce_bp.route("/payroll", methods=["GET", "POST"])
def payroll():
    _hr_only()
    year, month = _selected_period()
    if request.method == "POST":
        action = request.form.get("action", "")
        try:
            if action == "policy":
                effective = date.fromisoformat(request.form.get("effective_from", ""))
                policy = PayrollPolicy.query.filter_by(effective_from=effective).first() or PayrollPolicy(effective_from=effective)
                for field, key in (
                    ("epf_employee_rate", "epf_employee_rate"), ("epf_employer_rate", "epf_employer_rate"),
                    ("esi_employee_rate", "esi_employee_rate"), ("esi_employer_rate", "esi_employer_rate"),
                ):
                    raw = request.form.get(key, "").strip()
                    value = Decimal(raw) if raw else None
                    if value is not None and (not value.is_finite() or value < 0 or value > 1):
                        raise ValueError("Contribution rates must be fractions from 0 to 1, for example 0.12 for 12%.")
                    setattr(policy, field, value)
                policy.epf_wage_cap = _decimal(request.form.get("epf_wage_cap"), "PF wage limit", optional=True)
                policy.epf_wage_basis = request.form.get("epf_wage_basis") or None
                policy.esi_wage_limit = _decimal(request.form.get("esi_wage_limit"), "ESI wage limit", optional=True)
                policy.esi_wage_basis = request.form.get("esi_wage_basis") or None
                policy.note = request.form.get("policy_note", "").strip()[:500] or None
                policy.confirmed_by, policy.confirmed_at = g.workforce_user.id, datetime.now(timezone.utc).replace(tzinfo=None)
                db.session.add(policy)
                _audit("payroll_policy_saved", "payroll_policy", policy.id, details={"effective_from": effective.isoformat()})
                db.session.commit()
                flash("Payroll policy saved. Have HR verify these figures against current rules before running payroll.", "success")
            elif action == "salary":
                user = db.session.get(User, request.form.get("user_id", type=int))
                effective = date.fromisoformat(request.form.get("effective_from", ""))
                if user is None or user.role not in WORKER_ROLES or not user.is_active or user.approval_status != "approved":
                    raise ValueError("Choose an active, approved employee or contract worker.")
                salary = SalaryStructure(
                    user_id=user.id, effective_from=effective,
                    basic=_decimal(request.form.get("basic"), "Basic salary"),
                    hra=_decimal(request.form.get("hra"), "HRA"),
                    allowances=_decimal(request.form.get("allowances"), "Allowances"),
                    other_deductions=_decimal(request.form.get("other_deductions"), "Other deductions"),
                    overtime_hourly_rate=_decimal(request.form.get("overtime_hourly_rate"), "Overtime hourly rate", optional=True),
                    epf_eligible=request.form.get("epf_eligible") == "on",
                    esi_eligible=request.form.get("esi_eligible") == "on",
                    created_by=g.workforce_user.id,
                )
                overlap = SalaryStructure.query.filter(
                    SalaryStructure.user_id == user.id,
                    SalaryStructure.effective_from <= effective,
                    or_(SalaryStructure.effective_to.is_(None), SalaryStructure.effective_to >= effective),
                ).first()
                if overlap:
                    raise ValueError("A salary structure is already effective on this date. Choose a new effective date or close the previous structure.")
                db.session.add(salary)
                db.session.flush()
                _audit("salary_structure_created", "salary_structure", salary.id, user.id, {"effective_from": effective.isoformat()})
                db.session.commit()
                flash("Salary structure saved.", "success")
            elif action == "close_salary":
                salary = db.session.get(SalaryStructure, request.form.get("salary_id", type=int))
                close_date = date.fromisoformat(request.form.get("effective_to", ""))
                if salary is None or close_date < salary.effective_from:
                    raise ValueError("Choose a valid salary structure and end date.")
                salary.effective_to = close_date
                _audit("salary_structure_closed", "salary_structure", salary.id, salary.user_id)
                db.session.commit()
                flash("Salary structure end date saved.", "success")
            elif action == "toggle_payslip_download":
                slip = db.session.get(Payslip, request.form.get("payslip_id", type=int))
                if slip is None:
                    abort(404)
                if slip.run.status != "released":
                    raise ValueError("Payslip downloads can be authorized only after payroll is released.")
                slip.download_authorized = request.form.get("download_authorized") == "on"
                _audit(
                    "payslip_download_authorization_changed", "payslip", slip.id,
                    slip.user_id, {"authorized": slip.download_authorized},
                )
                db.session.commit()
                flash(
                    "Payslip download authorized." if slip.download_authorized
                    else "Payslip download authorization revoked.",
                    "success",
                )
            elif action == "generate":
                year = request.form.get("year", type=int)
                month = request.form.get("month", type=int)
                if not year or not month or not 1 <= month <= 12:
                    raise ValueError("Choose a valid payroll month.")
                run = _generate_payroll(year, month)
                flash(f"Draft payroll created for {year}-{month:02d} with {len(run.payslips)} payslips.", "success")
            elif action in {"approve", "release"}:
                run = db.session.get(PayrollRun, request.form.get("run_id", type=int))
                if run is None:
                    abort(404)
                if action == "approve" and run.status == "draft":
                    run.status, run.approved_by = "approved", g.workforce_user.id
                    run.approved_at = datetime.now(timezone.utc).replace(tzinfo=None)
                    _audit("payroll_approved", "payroll_run", run.id)
                elif action == "release" and run.status == "approved":
                    run.status, run.released_by = "released", g.workforce_user.id
                    run.released_at = datetime.now(timezone.utc).replace(tzinfo=None)
                    for slip in run.payslips:
                        _notify(slip.user_id, "Payslip available", f"Your {run.year}-{run.month:02d} payslip is ready to download.")
                    _audit("payroll_released", "payroll_run", run.id)
                else:
                    raise ValueError("Payroll must be approved before it can be released.")
                db.session.commit()
                flash("Payroll approved." if action == "approve" else "Payslips released and workers notified.", "success")
            else:
                raise ValueError("Choose a payroll action and try again.")
        except (ValueError, InvalidOperation) as exc:
            db.session.rollback()
            flash(str(exc), "danger")
        except IntegrityError:
            db.session.rollback()
            flash("That payroll record already exists or conflicts with an existing date.", "danger")
        return redirect(url_for("workforce.payroll", month=request.form.get("month") or datetime.now().strftime("%Y-%m")))

    if year is None:
        year, month = datetime.now().year, datetime.now().month
    run = PayrollRun.query.filter_by(year=year, month=month).first()
    policy = _policy_for_period(date(year, month, 1))
    people = User.query.filter(User.role.in_(WORKER_ROLES), User.is_active.is_(True), User.approval_status == "approved").order_by(User.full_name).all()
    salaries = SalaryStructure.query.order_by(SalaryStructure.user_id, SalaryStructure.effective_from.desc()).all()
    return render_template("workforce_payroll.html", year=year, month=month, run=run, policy=policy, people=people, salaries=salaries, runs=PayrollRun.query.order_by(PayrollRun.year.desc(), PayrollRun.month.desc()).limit(24).all())


@workforce_bp.get("/salary")
def my_salary():
    _person_only()
    slips = Payslip.query.join(PayrollRun).filter(
        Payslip.user_id == g.workforce_user.id, PayrollRun.status == "released",
    ).order_by(PayrollRun.year.desc(), PayrollRun.month.desc()).all()
    return render_template("workforce_salary.html", slips=slips, user=g.workforce_user)


@workforce_bp.get("/payslips/<int:payslip_id>.pdf")
def payslip_pdf(payslip_id):
    slip = db.session.get(Payslip, payslip_id)
    if slip is None:
        abort(404)
    if g.workforce_user.role != "hr_admin" and slip.user_id != g.workforce_user.id:
        abort(403)
    if slip.run.status != "released":
        abort(404)
    if g.workforce_user.role != "hr_admin" and not slip.download_authorized:
        flash("Payslip download is not yet authorized by HR.", "warning")
        return redirect(url_for("workforce.my_salary"))
    try:
        from reportlab.lib.pagesizes import A4
        from reportlab.pdfgen import canvas
    except ImportError:
        current_app.logger.exception("PDF renderer is unavailable")
        abort(503)
    output = BytesIO()
    pdf = canvas.Canvas(output, pagesize=A4)
    width, height = A4
    x, y = 52, height - 56
    pdf.setTitle(f"CONNECT payslip {slip.run.year}-{slip.run.month:02d}")
    pdf.setFont("Helvetica-Bold", 18)
    pdf.drawString(x, y, "CONNECT - Monthly Payslip")
    y -= 30
    pdf.setFont("Helvetica", 10)
    lines = [
        f"Payroll month: {slip.run.year}-{slip.run.month:02d}",
        f"Employee: {slip.user.full_name}",
        f"Employee ID: {slip.employee_id_snapshot or 'Not provided'}",
        f"Category: {'Contract Worker' if slip.role == 'contract_worker' else 'Company Employee'}",
        f"Designation: {slip.designation_snapshot or 'Not assigned'}",
        f"Attendance days: {slip.attendance_days}",
        f"Working hours: {slip.regular_minutes // 60}h {slip.regular_minutes % 60:02d}m",
        f"Approved overtime: {slip.overtime_minutes // 60}h {slip.overtime_minutes % 60:02d}m",
    ]
    for line in lines:
        pdf.drawString(x, y, line)
        y -= 18
    y -= 10
    pdf.setFont("Helvetica-Bold", 11)
    pdf.drawString(x, y, "Earnings (INR)")
    pdf.drawString(x + 290, y, "Deductions and contributions (INR)")
    y -= 20
    pdf.setFont("Helvetica", 10)
    earning_rows = [("Basic", slip.basic), ("HRA", slip.hra), ("Allowances", slip.allowances), ("Approved overtime", slip.overtime_pay), ("Gross", slip.gross)]
    deduction_rows = [("Employee PF", slip.employee_epf), ("Employee ESI", slip.employee_esi), ("Other deductions", slip.other_deductions), ("Employer PF (not deducted)", slip.employer_epf), ("Employer ESI (not deducted)", slip.employer_esi), ("Net payable", slip.net_payable)]
    for index in range(max(len(earning_rows), len(deduction_rows))):
        if index < len(earning_rows):
            label, amount = earning_rows[index]
            pdf.drawString(x, y, f"{label}: {amount:,.2f}")
        if index < len(deduction_rows):
            label, amount = deduction_rows[index]
            pdf.drawString(x + 290, y, f"{label}: {amount:,.2f}")
        y -= 18
    pdf.setFont("Helvetica-Oblique", 8)
    pdf.drawString(x, 45, "Generated by CONNECT. Contact HR if you believe this payslip is incorrect.")
    pdf.save()
    output.seek(0)
    response = make_response(output.getvalue())
    response.headers["Content-Type"] = "application/pdf"
    response.headers["Content-Disposition"] = f"attachment; filename=CONNECT-payslip-{slip.run.year}-{slip.run.month:02d}.pdf"
    response.headers["Cache-Control"] = "no-store"
    return response


@workforce_bp.get("/reports/attendance.csv")
def attendance_csv():
    _hr_only()
    year, month = _selected_period()
    if year is None:
        abort(400)
    start, end = _period(year, month)
    records = AttendanceRecord.query.join(User).filter(
        AttendanceRecord.work_date >= start,
        AttendanceRecord.work_date < end,
        User.role.in_(WORKER_ROLES),
    ).order_by(AttendanceRecord.work_date, User.full_name).all()
    text_output = StringIO()
    writer = csv.writer(text_output)
    writer.writerow(["Name", "Employee ID", "Category", "Date", "Check-in UTC", "Check-out UTC", "Working minutes", "Break minutes", "Status"])
    from modules.attendance.routes import _break_minutes
    for record in records:
        writer.writerow([
            record.user.full_name, record.user.employee_id or "", record.user.role,
            record.work_date.isoformat(), record.check_in_at.isoformat(),
            record.check_out_at.isoformat() if record.check_out_at else "",
            _minutes_worked(record), _break_minutes(record), record.status,
        ])
    response = make_response(text_output.getvalue())
    response.headers["Content-Type"] = "text/csv; charset=utf-8"
    response.headers["Content-Disposition"] = f"attachment; filename=CONNECT-attendance-{year}-{month:02d}.csv"
    response.headers["Cache-Control"] = "no-store"
    return response
