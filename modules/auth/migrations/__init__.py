"""Non-destructive, versioned account approval migration."""

from sqlalchemy import Column, MetaData, String, Table, insert, inspect, select


MIGRATIONS = ("0001_registration_approval_and_settings",)


def upgrade_account_schema(engine):
    from modules.auth.models import LoginActivity, RegistrationApprovalEvent, UserNotification, UserPreference

    metadata = MetaData()
    versions = Table(
        "connect_account_migrations", metadata,
        Column("version", String(100), primary_key=True),
    )
    versions.create(engine, checkfirst=True)

    with engine.begin() as connection:
        applied = set(connection.execute(select(versions.c.version)).scalars())
        for version in MIGRATIONS:
            if version in applied:
                continue
            columns = {column["name"] for column in inspect(connection).get_columns("users")}
            additions = {
                "approval_status": "VARCHAR(16) NOT NULL DEFAULT 'approved'",
                "approval_reviewed_by": "INTEGER NULL",
                "approval_reviewed_at": "DATETIME NULL",
                "approval_note": "VARCHAR(500) NULL",
            }
            for name, definition in additions.items():
                if name not in columns:
                    connection.exec_driver_sql(f"ALTER TABLE users ADD COLUMN {name} {definition}")
            for model in (RegistrationApprovalEvent, UserNotification, UserPreference, LoginActivity):
                model.__table__.create(connection, checkfirst=True)
            connection.execute(insert(versions).values(version=version))
