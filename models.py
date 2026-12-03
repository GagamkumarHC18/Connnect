from datetime import datetime, timezone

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
    password_reset_token_hash = db.Column(db.String(128), nullable=True)
    password_reset_expires_at = db.Column(db.DateTime, nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None))
    last_login_at = db.Column(db.DateTime, nullable=True)

    def set_password(self, password):
        self.password_hash = generate_password_hash(password)

    def check_password(self, password):
        return check_password_hash(self.password_hash, password)


class PersonalInformation(db.Model):
    """Personal information for employees and contract workers.

    One-to-one with the User model. Full name and email are reused from User
    and are not duplicated here.
    """

    __tablename__ = "personal_information"

    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    phone_number = db.Column(db.String(20), nullable=False)
    date_of_birth = db.Column(db.Date, nullable=False)
    gender = db.Column(db.String(20), nullable=True)
    nationality = db.Column(db.String(60), nullable=True)
    address = db.Column(db.String(255), nullable=False)
    city = db.Column(db.String(80), nullable=False)
    state = db.Column(db.String(80), nullable=False)
    pincode = db.Column(db.String(20), nullable=False)
    emergency_contact_name = db.Column(db.String(120), nullable=True)
    emergency_contact_phone = db.Column(db.String(20), nullable=True)
    relationship = db.Column(db.String(60), nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None))
    updated_at = db.Column(db.DateTime, nullable=False, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None), onupdate=lambda: datetime.now(timezone.utc).replace(tzinfo=None))
    user = db.relationship("User", foreign_keys=[user_id], backref=db.backref("personal_information", uselist=False))

    REQUIRED_FIELDS = ["phone_number", "date_of_birth", "address", "city", "state", "pincode"]

    def completion_percentage(self):
        """Calculate completion percentage based on required fields only.

        Full Name and Email come from User and are always present.
        Optional fields do not reduce the percentage.
        """
        total = len(self.REQUIRED_FIELDS)
        completed = 0
        for field in self.REQUIRED_FIELDS:
            value = getattr(self, field, None)
            if value is not None and str(value).strip() != "":
                completed += 1
        if total == 0:
            return 100
        return int((completed / total) * 100)


class IdentityInformation(db.Model):
    """Identity information for employees and contract workers.

    Stores encrypted PAN data and identity document metadata. PAN and PAN name
    are never stored in plaintext. Duplicate PAN detection uses an HMAC hash.
    """

    __tablename__ = "identity_information"

    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    pan_number_encrypted = db.Column(db.Text, nullable=False)
    pan_name_encrypted = db.Column(db.Text, nullable=False)
    pan_masked = db.Column(db.String(20), nullable=False)
    pan_hash = db.Column(db.String(64), nullable=False, unique=True, index=True)
    document_filename = db.Column(db.String(255), nullable=True)
    document_original_name = db.Column(db.String(255), nullable=True)
    document_content_type = db.Column(db.String(100), nullable=True)
    document_size = db.Column(db.Integer, nullable=True)
    document_path = db.Column(db.String(500), nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None))
    updated_at = db.Column(db.DateTime, nullable=False, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None), onupdate=lambda: datetime.now(timezone.utc).replace(tzinfo=None))
    user = db.relationship("User", foreign_keys=[user_id], backref=db.backref("identity_information", uselist=False))

    @property
    def pan_last_four(self):
        return self.pan_masked[-4:] if self.pan_masked else ""


class EducationInformation(db.Model):
    """Education information for employees and contract workers.

    Supports multiple education records per user. Certificate documents are
    stored privately outside the static directory.
    """

    __tablename__ = "education_information"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    qualification = db.Column(db.String(120), nullable=True)
    course_or_degree = db.Column(db.String(120), nullable=True)
    institution_name = db.Column(db.String(200), nullable=True)
    university_or_board = db.Column(db.String(200), nullable=True)
    specialization = db.Column(db.String(120), nullable=True)
    year_of_passing = db.Column(db.Integer, nullable=True)
    grade_percentage_cgpa = db.Column(db.String(50), nullable=True)
    certificate_filename = db.Column(db.String(255), nullable=True)
    certificate_original_name = db.Column(db.String(255), nullable=True)
    certificate_content_type = db.Column(db.String(100), nullable=True)
    certificate_size = db.Column(db.Integer, nullable=True)
    certificate_path = db.Column(db.String(500), nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None))
    updated_at = db.Column(db.DateTime, nullable=False, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None), onupdate=lambda: datetime.now(timezone.utc).replace(tzinfo=None))
    user = db.relationship("User", foreign_keys=[user_id], backref=db.backref("education_records", lazy=True))

    REQUIRED_FIELDS = ["qualification", "course_or_degree", "institution_name", "university_or_board", "year_of_passing", "grade_percentage_cgpa"]

    def is_complete(self):
        """Return True if all required education fields are filled."""
        for field in self.REQUIRED_FIELDS:
            value = getattr(self, field, None)
            if value is None or str(value).strip() == "":
                return False
        return True


class ExperienceInformation(db.Model):
    """Experience information for employees and contract workers.

    Supports multiple previous employment records per user. Experience letter
    documents are stored privately outside the static directory.
    """

    __tablename__ = "experience_information"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    company_name = db.Column(db.String(200), nullable=False)
    designation = db.Column(db.String(150), nullable=False)
    employment_type = db.Column(db.String(50), nullable=False)
    start_date = db.Column(db.Date, nullable=False)
    end_date = db.Column(db.Date, nullable=True)
    currently_working = db.Column(db.Boolean, nullable=False, default=False)
    job_responsibilities = db.Column(db.Text, nullable=False)
    reason_for_leaving = db.Column(db.Text, nullable=True)
    document_filename = db.Column(db.String(255), nullable=True)
    document_original_name = db.Column(db.String(255), nullable=True)
    document_content_type = db.Column(db.String(100), nullable=True)
    document_size = db.Column(db.Integer, nullable=True)
    document_path = db.Column(db.String(500), nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None))
    updated_at = db.Column(db.DateTime, nullable=False, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None), onupdate=lambda: datetime.now(timezone.utc).replace(tzinfo=None))
    user = db.relationship("User", foreign_keys=[user_id], backref=db.backref("experience_records", lazy=True))

    REQUIRED_FIELDS = ["company_name", "designation", "employment_type", "start_date", "job_responsibilities"]

    def is_complete(self):
        """Return True if all required experience fields are filled.

        End date is required only when the person is not currently working.
        Optional experience letter uploads never affect completion.
        """
        for field in self.REQUIRED_FIELDS:
            value = getattr(self, field, None)
            if value is None or (isinstance(value, str) and value.strip() == ""):
                return False
        if not self.currently_working and self.end_date is None:
            return False
        return True


class BankInformation(db.Model):
    """Bank information for employees and contract workers.

    One-to-one with the User model. The account number is stored only as
    AES-GCM ciphertext (never plaintext); the last four digits are kept for
    masked display. A bank proof document is optional and stored privately.
    """

    __tablename__ = "bank_information"

    user_id = db.Column(db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    account_holder_name = db.Column(db.String(200), nullable=False)
    bank_name = db.Column(db.String(200), nullable=False)
    account_number_encrypted = db.Column(db.Text, nullable=False)
    account_number_last_four = db.Column(db.String(4), nullable=False)
    ifsc_code = db.Column(db.String(11), nullable=False)
    branch_name = db.Column(db.String(200), nullable=True)
    account_type = db.Column(db.String(20), nullable=True)
    document_filename = db.Column(db.String(255), nullable=True)
    document_original_name = db.Column(db.String(255), nullable=True)
    document_content_type = db.Column(db.String(100), nullable=True)
    document_size = db.Column(db.Integer, nullable=True)
    document_path = db.Column(db.String(500), nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None))
    updated_at = db.Column(db.DateTime, nullable=False, default=lambda: datetime.now(timezone.utc).replace(tzinfo=None), onupdate=lambda: datetime.now(timezone.utc).replace(tzinfo=None))
    user = db.relationship("User", foreign_keys=[user_id], backref=db.backref("bank_information", uselist=False))

    REQUIRED_FIELDS = ["account_holder_name", "bank_name", "account_number_encrypted", "ifsc_code"]

    @property
    def masked_account_number(self):
        last = self.account_number_last_four or ""
        return "*" * 8 + last

    def is_complete(self):
        """Return True if all required bank fields are present and valid.

        Optional branch, account type, and document uploads never affect
        completion. A row alone is not enough; required fields must be filled.
        """
        for field in self.REQUIRED_FIELDS:
            value = getattr(self, field, None)
            if value is None or (isinstance(value, str) and value.strip() == ""):
                return False
        return True

