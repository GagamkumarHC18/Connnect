"""Versioned, additive workforce module migrations."""

from sqlalchemy import Column, MetaData, String, Table, insert, select


MIGRATIONS = ("0001_shifts_overtime_timesheets_payroll_audit",)


def upgrade_workforce_schema(engine):
    from modules.workforce.models import (
        OvertimeReview, PayrollPolicy, PayrollRun, Payslip, SalaryStructure,
        ShiftAssignment, Timesheet, TimesheetLine, WorkShift, WorkforceAuditLog,
    )

    metadata = MetaData()
    versions = Table(
        "connect_workforce_migrations", metadata,
        Column("version", String(100), primary_key=True),
    )
    versions.create(engine, checkfirst=True)
    with engine.begin() as connection:
        applied = set(connection.execute(select(versions.c.version)).scalars())
        for version in MIGRATIONS:
            if version in applied:
                continue
            for model in (
                WorkShift, ShiftAssignment, OvertimeReview, Timesheet, TimesheetLine,
                SalaryStructure, PayrollPolicy, PayrollRun, Payslip, WorkforceAuditLog,
            ):
                model.__table__.create(connection, checkfirst=True)
            connection.execute(insert(versions).values(version=version))
