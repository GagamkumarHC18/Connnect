"""Small versioned migration runner for the attendance module.

Existing CONNECT tables continue to use the application's current initialization
path. Attendance schema changes are recorded independently and applied in order.
"""

from sqlalchemy import Column, MetaData, String, Table, insert, select


MIGRATIONS = ("0001_attendance_records_and_breaks", "0002_attendance_settings")


def upgrade_attendance_schema(engine):
    from modules.attendance.models import AttendanceBreak, AttendanceRecord, AttendanceSetting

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
            connection.execute(insert(versions).values(version=version))
