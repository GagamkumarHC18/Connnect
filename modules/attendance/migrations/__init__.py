"""Small versioned migration runner for the attendance module.

Existing CONNECT tables continue to use the application's current initialization
path. Attendance schema changes are recorded independently and applied in order.
"""

from sqlalchemy import Column, MetaData, String, Table, insert, inspect, select


MIGRATIONS = ("0001_attendance_records_and_breaks", "0002_attendance_settings", "0003_biometric_and_device_support")


def upgrade_attendance_schema(engine):
    from modules.attendance.models import (
        AttendanceBreak, AttendanceDevice, AttendanceRecord, AttendanceSetting,
        BiometricAuditEvent, BiometricConsent, FaceBiometricEnrollment,
        FingerprintDemoCredential, PunchDeviceEvent, PunchDeviceSyncLog,
    )

    metadata = MetaData()
    versions = Table(
        "connect_attendance_migrations", metadata,
        Column("version", String(100), primary_key=True),
    )
    versions.create(engine, checkfirst=True)

    with engine.begin() as connection:
        applied = set(connection.execute(select(versions.c.version)).scalars())
        for version in MIGRATIONS:
            if version in applied:
                continue
            if version == "0001_attendance_records_and_breaks":
                AttendanceRecord.__table__.create(connection, checkfirst=True)
                AttendanceBreak.__table__.create(connection, checkfirst=True)
            elif version == "0002_attendance_settings":
                AttendanceSetting.__table__.create(connection, checkfirst=True)
            elif version == "0003_biometric_and_device_support":
                columns = {column["name"] for column in inspect(connection).get_columns("attendance_records")}
                additions = {
                    "check_in_method": "VARCHAR(24) NOT NULL DEFAULT 'manual'",
                    "check_out_method": "VARCHAR(24) NULL",
                    "check_in_verified": "BOOLEAN NOT NULL DEFAULT 0",
                    "check_out_verified": "BOOLEAN NOT NULL DEFAULT 0",
                }
                for name, definition in additions.items():
                    if name not in columns:
                        connection.exec_driver_sql(f"ALTER TABLE attendance_records ADD COLUMN {name} {definition}")
                for table in (
                    BiometricConsent, FaceBiometricEnrollment, BiometricAuditEvent,
                    FingerprintDemoCredential, AttendanceDevice, PunchDeviceEvent, PunchDeviceSyncLog,
                ):
                    table.__table__.create(connection, checkfirst=True)
            connection.execute(insert(versions).values(version=version))
