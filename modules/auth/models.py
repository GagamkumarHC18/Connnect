from datetime import datetime, timezone

from extensions import db
from models import User


def _now_utc_naive():
    return datetime.now(timezone.utc).replace(tzinfo=None)


class RegistrationApprovalEvent(db.Model):
    __tablename__ = "registration_approval_events"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    reviewer_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    decision = db.Column(db.String(16), nullable=False)
    note = db.Column(db.String(500), nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=_now_utc_naive, index=True)


class UserNotification(db.Model):
    __tablename__ = "user_notifications"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    title = db.Column(db.String(120), nullable=False)
    message = db.Column(db.String(500), nullable=False)
    created_at = db.Column(db.DateTime, nullable=False, default=_now_utc_naive, index=True)
    read_at = db.Column(db.DateTime, nullable=True)


class UserPreference(db.Model):
    __tablename__ = "user_preferences"

    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    email_notifications = db.Column(db.Boolean, nullable=False, default=True)
    attendance_updates = db.Column(db.Boolean, nullable=False, default=True)
    security_alerts = db.Column(db.Boolean, nullable=False, default=True)
    updated_at = db.Column(db.DateTime, nullable=False, default=_now_utc_naive, onupdate=_now_utc_naive)


class LoginActivity(db.Model):
    __tablename__ = "login_activity"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    event_type = db.Column(db.String(24), nullable=False)
    ip_address = db.Column(db.String(45), nullable=True)
    user_agent = db.Column(db.String(255), nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=_now_utc_naive, index=True)
    user = db.relationship(User, foreign_keys=[user_id])
