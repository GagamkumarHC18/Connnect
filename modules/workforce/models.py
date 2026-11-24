from datetime import datetime, timezone

from extensions import db
from models import User
from modules.attendance.models import AttendanceRecord
from sqlalchemy import or_


def _utc_now_naive():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def assignment_for_day(user_id, work_date):
    assignments = ShiftAssignment.query.join(WorkShift).filter(
        ShiftAssignment.user_id == user_id,
        ShiftAssignment.starts_on <= work_date,
        or_(ShiftAssignment.ends_on.is_(None), ShiftAssignment.ends_on >= work_date),
        WorkShift.active.is_(True),
    ).order_by(ShiftAssignment.starts_on.desc()).all()
    weekday = str(work_date.weekday())
    return next((item for item in assignments if weekday in item.weekdays.split(",")), None)


class WorkShift(db.Model):
    __tablename__ = "work_shifts"
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), nullable=False, unique=True)
    start_time = db.Column(db.Time, nullable=False)
    end_time = db.Column(db.Time, nullable=False)
    grace_minutes = db.Column(db.Integer, nullable=False, default=15)
    active = db.Column(db.Boolean, nullable=False, default=True)
    created_by = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=_utc_now_naive)


class ShiftAssignment(db.Model):
    __tablename__ = "shift_assignments"
    __table_args__ = (db.Index("ix_shift_assignment_user_dates", "user_id", "starts_on", "ends_on"),)
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    shift_id = db.Column(db.Integer, db.ForeignKey("work_shifts.id", ondelete="RESTRICT"), nullable=False)
    starts_on = db.Column(db.Date, nullable=False)
    ends_on = db.Column(db.Date, nullable=True)
    weekdays = db.Column(db.String(20), nullable=False, default="0,1,2,3,4,5,6")
    assigned_by = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=_utc_now_naive)
    user = db.relationship(User, foreign_keys=[user_id])
    shift = db.relationship(WorkShift)


class OvertimeReview(db.Model):
    __tablename__ = "overtime_reviews"
    id = db.Column(db.Integer, primary_key=True)
    attendance_id = db.Column(db.Integer, db.ForeignKey("attendance_records.id", ondelete="CASCADE"), nullable=False, unique=True, index=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    status = db.Column(db.String(16), nullable=False, default="pending", index=True)
    minutes = db.Column(db.Integer, nullable=False)
    reviewed_by = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    reviewed_at = db.Column(db.DateTime, nullable=True)
    note = db.Column(db.String(500), nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=_utc_now_naive)
    attendance = db.relationship(AttendanceRecord)
    user = db.relationship(User, foreign_keys=[user_id])


class Timesheet(db.Model):
    __tablename__ = "timesheets"
    __table_args__ = (db.UniqueConstraint("user_id", "year", "month", name="uq_timesheet_user_period"),)
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    year = db.Column(db.Integer, nullable=False)
    month = db.Column(db.Integer, nullable=False)
    status = db.Column(db.String(16), nullable=False, default="draft", index=True)
    submitted_at = db.Column(db.DateTime, nullable=True)
    reviewed_by = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    reviewed_at = db.Column(db.DateTime, nullable=True)
    review_note = db.Column(db.String(500), nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=_utc_now_naive)
    user = db.relationship(User, foreign_keys=[user_id])
    lines = db.relationship("TimesheetLine", back_populates="timesheet", cascade="all, delete-orphan", order_by="TimesheetLine.work_date")


class TimesheetLine(db.Model):
    __tablename__ = "timesheet_lines"
    __table_args__ = (db.UniqueConstraint("timesheet_id", "attendance_id", name="uq_timesheet_line_attendance"),)
    id = db.Column(db.Integer, primary_key=True)
    timesheet_id = db.Column(db.Integer, db.ForeignKey("timesheets.id", ondelete="CASCADE"), nullable=False, index=True)
    attendance_id = db.Column(db.Integer, db.ForeignKey("attendance_records.id", ondelete="RESTRICT"), nullable=False)
    work_date = db.Column(db.Date, nullable=False)
    working_minutes = db.Column(db.Integer, nullable=False)
    break_minutes = db.Column(db.Integer, nullable=False)
    approved_overtime_minutes = db.Column(db.Integer, nullable=False, default=0)
    attendance_status = db.Column(db.String(16), nullable=False)
    timesheet = db.relationship(Timesheet, back_populates="lines")
    attendance = db.relationship(AttendanceRecord)


class SalaryStructure(db.Model):
    __tablename__ = "salary_structures"
    __table_args__ = (db.UniqueConstraint("user_id", "effective_from", name="uq_salary_user_effective"),)
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    effective_from = db.Column(db.Date, nullable=False)
    effective_to = db.Column(db.Date, nullable=True)
    basic = db.Column(db.Numeric(12, 2), nullable=False)
    hra = db.Column(db.Numeric(12, 2), nullable=False, default=0)
    allowances = db.Column(db.Numeric(12, 2), nullable=False, default=0)
    other_deductions = db.Column(db.Numeric(12, 2), nullable=False, default=0)
    overtime_hourly_rate = db.Column(db.Numeric(12, 2), nullable=True)
    epf_eligible = db.Column(db.Boolean, nullable=False, default=False)
    esi_eligible = db.Column(db.Boolean, nullable=False, default=False)
    created_by = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=_utc_now_naive)
    user = db.relationship(User, foreign_keys=[user_id])


class PayrollPolicy(db.Model):
    __tablename__ = "payroll_policies"
    id = db.Column(db.Integer, primary_key=True)
    effective_from = db.Column(db.Date, nullable=False, unique=True)
    epf_employee_rate = db.Column(db.Numeric(7, 5), nullable=True)
    epf_employer_rate = db.Column(db.Numeric(7, 5), nullable=True)
    epf_wage_cap = db.Column(db.Numeric(12, 2), nullable=True)
    epf_wage_basis = db.Column(db.String(12), nullable=True)
    esi_employee_rate = db.Column(db.Numeric(7, 5), nullable=True)
    esi_employer_rate = db.Column(db.Numeric(7, 5), nullable=True)
    esi_wage_limit = db.Column(db.Numeric(12, 2), nullable=True)
    esi_wage_basis = db.Column(db.String(12), nullable=True)
    confirmed_by = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    confirmed_at = db.Column(db.DateTime, nullable=True)
    note = db.Column(db.String(500), nullable=True)


class PayrollRun(db.Model):
    __tablename__ = "payroll_runs"
    __table_args__ = (db.UniqueConstraint("year", "month", name="uq_payroll_period"),)
    id = db.Column(db.Integer, primary_key=True)
    year = db.Column(db.Integer, nullable=False)
    month = db.Column(db.Integer, nullable=False)
    status = db.Column(db.String(16), nullable=False, default="draft", index=True)
    created_by = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    approved_by = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    approved_at = db.Column(db.DateTime, nullable=True)
    released_by = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    released_at = db.Column(db.DateTime, nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=_utc_now_naive)
    payslips = db.relationship("Payslip", back_populates="run", cascade="all, delete-orphan")


class Payslip(db.Model):
    __tablename__ = "payslips"
    __table_args__ = (db.UniqueConstraint("payroll_run_id", "user_id", name="uq_payslip_run_user"),)
    id = db.Column(db.Integer, primary_key=True)
    payroll_run_id = db.Column(db.Integer, db.ForeignKey("payroll_runs.id", ondelete="CASCADE"), nullable=False, index=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    role = db.Column(db.String(32), nullable=False)
    employee_id_snapshot = db.Column(db.String(20), nullable=True)
    designation_snapshot = db.Column(db.String(120), nullable=True)
    attendance_days = db.Column(db.Integer, nullable=False)
    regular_minutes = db.Column(db.Integer, nullable=False)
    overtime_minutes = db.Column(db.Integer, nullable=False)
    basic = db.Column(db.Numeric(12, 2), nullable=False)
    hra = db.Column(db.Numeric(12, 2), nullable=False)
    allowances = db.Column(db.Numeric(12, 2), nullable=False)
    overtime_pay = db.Column(db.Numeric(12, 2), nullable=False)
    gross = db.Column(db.Numeric(12, 2), nullable=False)
    employee_epf = db.Column(db.Numeric(12, 2), nullable=False)
    employee_esi = db.Column(db.Numeric(12, 2), nullable=False)
    other_deductions = db.Column(db.Numeric(12, 2), nullable=False)
    net_payable = db.Column(db.Numeric(12, 2), nullable=False)
    employer_epf = db.Column(db.Numeric(12, 2), nullable=False)
    employer_esi = db.Column(db.Numeric(12, 2), nullable=False)
    download_authorized = db.Column(db.Boolean, nullable=False, default=False, server_default=db.false())
    created_at = db.Column(db.DateTime, nullable=False, default=_utc_now_naive)
    run = db.relationship(PayrollRun, back_populates="payslips")
    user = db.relationship(User)


class WorkforceAuditLog(db.Model):
    __tablename__ = "workforce_audit_logs"
    id = db.Column(db.Integer, primary_key=True)
    actor_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True)
    subject_user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True)
    action = db.Column(db.String(40), nullable=False, index=True)
    entity_type = db.Column(db.String(40), nullable=False)
    entity_id = db.Column(db.Integer, nullable=True)
    details = db.Column(db.Text, nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=_utc_now_naive, index=True)
