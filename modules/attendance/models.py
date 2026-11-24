from datetime import datetime, timezone

from extensions import db


def _utc_now_naive():
    return datetime.now(timezone.utc).replace(tzinfo=None)


class AttendanceRecord(db.Model):
    """One workday's attendance for one CONNECT user."""

    __tablename__ = "attendance_records"
    __table_args__ = (
        db.UniqueConstraint("user_id", "work_date", name="uq_attendance_user_work_date"),
        db.Index("ix_attendance_work_date", "work_date"),
    )

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    work_date = db.Column(db.Date, nullable=False)
    check_in_at = db.Column(db.DateTime, nullable=False)
    check_out_at = db.Column(db.DateTime, nullable=True)
    status = db.Column(db.String(16), nullable=False, default="present")
    check_in_method = db.Column(db.String(24), nullable=False, default="manual")
    check_out_method = db.Column(db.String(24), nullable=True)
    check_in_verified = db.Column(db.Boolean, nullable=False, default=False)
    check_out_verified = db.Column(db.Boolean, nullable=False, default=False)
    created_at = db.Column(db.DateTime, nullable=False, default=_utc_now_naive)
    updated_at = db.Column(db.DateTime, nullable=False, default=_utc_now_naive, onupdate=_utc_now_naive)

    breaks = db.relationship(
        "AttendanceBreak", back_populates="attendance", cascade="all, delete-orphan",
        order_by="AttendanceBreak.started_at",
    )
    user = db.relationship("User")


class AttendanceBreak(db.Model):
    """A break interval belonging to an attendance record."""

    __tablename__ = "attendance_breaks"

    id = db.Column(db.Integer, primary_key=True)
    attendance_id = db.Column(
        db.Integer, db.ForeignKey("attendance_records.id", ondelete="CASCADE"),
        nullable=False, index=True,
    )
    started_at = db.Column(db.DateTime, nullable=False)
    ended_at = db.Column(db.DateTime, nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=_utc_now_naive)

    attendance = db.relationship("AttendanceRecord", back_populates="breaks")


class AttendanceSetting(db.Model):
    """Persisted HR-configurable attendance settings."""

    __tablename__ = "attendance_settings"

    key = db.Column(db.String(80), primary_key=True)
    value = db.Column(db.String(120), nullable=False)
    updated_at = db.Column(db.DateTime, nullable=False, default=_utc_now_naive, onupdate=_utc_now_naive)


class BiometricConsent(db.Model):
    __tablename__ = "biometric_consents"
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    policy_version = db.Column(db.String(32), nullable=False)
    consented_at = db.Column(db.DateTime, nullable=False, default=_utc_now_naive)
    withdrawn_at = db.Column(db.DateTime, nullable=True)


class FaceBiometricEnrollment(db.Model):
    __tablename__ = "face_biometric_enrollments"
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, unique=True, index=True)
    encrypted_template = db.Column(db.Text, nullable=False)
    status = db.Column(db.String(16), nullable=False, default="pending", index=True)
    created_at = db.Column(db.DateTime, nullable=False, default=_utc_now_naive)
    reviewed_by = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    reviewed_at = db.Column(db.DateTime, nullable=True)
    review_note = db.Column(db.String(500), nullable=True)


class BiometricAuditEvent(db.Model):
    __tablename__ = "biometric_audit_events"
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True)
    method = db.Column(db.String(24), nullable=False)
    event_type = db.Column(db.String(40), nullable=False, index=True)
    success = db.Column(db.Boolean, nullable=False)
    reason_code = db.Column(db.String(40), nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=_utc_now_naive, index=True)


class FingerprintDemoCredential(db.Model):
    __tablename__ = "fingerprint_demo_credentials"
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, unique=True, index=True)
    credential_hash = db.Column(db.String(255), nullable=False)
    created_at = db.Column(db.DateTime, nullable=False, default=_utc_now_naive)


class AttendanceDevice(db.Model):
    __tablename__ = "attendance_devices"
    id = db.Column(db.Integer, primary_key=True)
    device_identifier = db.Column(db.String(120), nullable=False, unique=True, index=True)
    name = db.Column(db.String(120), nullable=False)
    secret_hash = db.Column(db.String(64), nullable=False)
    active = db.Column(db.Boolean, nullable=False, default=True)
    created_by = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=_utc_now_naive)
    last_seen_at = db.Column(db.DateTime, nullable=True)


class PunchDeviceEvent(db.Model):
    __tablename__ = "punch_device_events"
    __table_args__ = (db.UniqueConstraint("device_id", "event_id", name="uq_punch_device_event"),)
    id = db.Column(db.Integer, primary_key=True)
    device_id = db.Column(db.Integer, db.ForeignKey("attendance_devices.id", ondelete="CASCADE"), nullable=False, index=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True)
    event_id = db.Column(db.String(120), nullable=False)
    event_type = db.Column(db.String(16), nullable=False)
    device_timestamp = db.Column(db.DateTime, nullable=False)
    received_at = db.Column(db.DateTime, nullable=False, default=_utc_now_naive)
    accepted = db.Column(db.Boolean, nullable=False)
    reason_code = db.Column(db.String(40), nullable=True)


class PunchDeviceSyncLog(db.Model):
    __tablename__ = "punch_device_sync_logs"
    id = db.Column(db.Integer, primary_key=True)
    device_id = db.Column(db.Integer, db.ForeignKey("attendance_devices.id", ondelete="SET NULL"), nullable=True, index=True)
    external_event_id = db.Column(db.String(120), nullable=True)
    accepted = db.Column(db.Boolean, nullable=False)
    reason_code = db.Column(db.String(40), nullable=False)
    received_at = db.Column(db.DateTime, nullable=False, default=_utc_now_naive)
