from datetime import datetime

from werkzeug.security import generate_password_hash, check_password_hash

from extensions import db


class User(db.Model):
    __tablename__ = "users"

    id = db.Column(db.Integer, primary_key=True)
    full_name = db.Column(db.String(120), nullable=False)
    email = db.Column(db.String(190), unique=True, nullable=False, index=True)
    phone = db.Column(db.String(20), unique=True, nullable=True)
    employee_id = db.Column(db.String(20), unique=True, nullable=True, index=True)
    job_title = db.Column(db.String(120), nullable=True, default="")
    profile_photo = db.Column(db.String(255), nullable=True, default=None)
    password_hash = db.Column(db.String(255), nullable=False)
    role = db.Column(
        db.Enum("contract_worker", "company_employee", "hr_admin", name="user_role"),
        nullable=False,
    )
    is_email_verified = db.Column(db.Boolean, nullable=False, default=False)
    is_active = db.Column(db.Boolean, nullable=False, default=True)
    # Existing accounts are treated as approved; public registration sets this to pending.
    approval_status = db.Column(db.String(16), nullable=False, default="approved", server_default="approved", index=True)
    approval_reviewed_by = db.Column(db.Integer, nullable=True)
    approval_reviewed_at = db.Column(db.DateTime, nullable=True)
    approval_note = db.Column(db.String(500), nullable=True)
    otp_hash = db.Column(db.String(64), nullable=True)
    otp_expires_at = db.Column(db.DateTime, nullable=True)
    otp_attempts = db.Column(db.Integer, nullable=False, default=0)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
    last_login_at = db.Column(db.DateTime, nullable=True)

    def set_password(self, password):
        self.password_hash = generate_password_hash(password)

    def check_password(self, password):
        return check_password_hash(self.password_hash, password)
