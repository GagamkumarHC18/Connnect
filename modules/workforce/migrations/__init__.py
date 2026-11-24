"""Versioned, additive workforce module migrations."""

from sqlalchemy import Column, MetaData, String, Table, insert, select, inspect, text


MIGRATIONS = (
    "0001_shifts_overtime_timesheets_payroll_audit",
    "0002_payslip_download_authorization",
    "0003_payroll_wage_basis_columns",
)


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
        if MIGRATIONS[0] not in applied:
            for model in (
                WorkShift, ShiftAssignment, OvertimeReview, Timesheet, TimesheetLine,
                SalaryStructure, PayrollPolicy, PayrollRun, Payslip, WorkforceAuditLog,
            ):
                model.__table__.create(connection, checkfirst=True)
            connection.execute(insert(versions).values(version=MIGRATIONS[0]))
        if MIGRATIONS[1] not in applied:
            payslip_columns = {column["name"] for column in inspect(connection).get_columns("payslips")}
            if "download_authorized" not in payslip_columns:
                connection.execute(text(
                    "ALTER TABLE payslips ADD COLUMN download_authorized BOOLEAN NOT NULL DEFAULT FALSE"
                ))
            connection.execute(insert(versions).values(version=MIGRATIONS[1]))
        if MIGRATIONS[2] not in applied:
            payroll_policy_columns = {column["name"] for column in inspect(connection).get_columns("payroll_policies")}
            if "epf_wage_basis" not in payroll_policy_columns:
                connection.execute(text("ALTER TABLE payroll_policies ADD COLUMN epf_wage_basis VARCHAR(12)"))
            if "esi_wage_basis" not in payroll_policy_columns:
                connection.execute(text("ALTER TABLE payroll_policies ADD COLUMN esi_wage_basis VARCHAR(12)"))
            connection.execute(insert(versions).values(version=MIGRATIONS[2]))
