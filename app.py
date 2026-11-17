import base64
import logging
import os
import re
import secrets
import smtplib
import ssl
import hashlib
import uuid
from datetime import datetime, timedelta
from functools import wraps
from email.message import EmailMessage
from pathlib import Path

from flask import (
    Flask, render_template, render_template_string, redirect, url_for, request, flash,
    session, current_app, abort, has_app_context, g
)
from flask_wtf import CSRFProtect
from flask_wtf.csrf import CSRFError
from dotenv import load_dotenv
from sqlalchemy import inspect, text, or_
from werkzeug.security import check_password_hash
from werkzeug.utils import secure_filename

from extensions import db
from models import User

load_dotenv(Path(__file__).resolve().parent / ".env", override=True)

ROLE_LABELS = {
    "contract_worker": "Contract Worker",
    "company_employee": "Company Employee",
    "hr_admin": "HR Administrator",
}


def hash_otp(code, secret):
    return hashlib.sha256(f"{secret}:{code}".encode("utf-8")).hexdigest()


def is_valid_email(email):
    return bool(email) and re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email or "") is not None


def password_policy_is_valid(password):
    return isinstance(password, str) and 10 <= len(password) <= 128


def get_runtime_environment_name():
    return (os.getenv("APP_ENV") or os.getenv("FLASK_ENV") or os.getenv("ENV") or "development").lower()


def get_database_uri():
    configured_url = os.getenv("DATABASE_URL")
    if configured_url and configured_url.strip():
        return configured_url.strip()

    sqlite_path = Path(__file__).resolve().parent / "connect_dev.db"
    return f"sqlite:///{sqlite_path}"


def is_production_environment():
    return get_runtime_environment_name() == "production"


def get_app_base_url():
    base_url = current_app.config.get("APP_BASE_URL")
    if base_url:
        return base_url.rstrip("/")
    return request.url_root.rstrip("/") if request else "http://localhost:5000"


def ensure_user_profile_columns():
    """Safely add profile metadata columns to the existing users table without deleting data."""
    inspector = inspect(db.engine)
    existing_columns = {column["name"] for column in inspector.get_columns("users")}
    column_statements = {
        "employee_id": "ALTER TABLE users ADD COLUMN employee_id VARCHAR(20) NULL",
        "job_title": "ALTER TABLE users ADD COLUMN job_title VARCHAR(120) NULL",
        "profile_photo": "ALTER TABLE users ADD COLUMN profile_photo VARCHAR(255) NULL",
    }

    for column_name, statement in column_statements.items():
        if column_name not in existing_columns:
            db.session.execute(text(statement))

    try:
        db.session.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS ix_users_employee_id ON users (employee_id)"))
    except Exception:
        db.session.rollback()

    db.session.commit()

    for user in User.query.filter((User.employee_id.is_(None)) | (User.employee_id == "")).order_by(User.id.asc()).all():
        user.employee_id = f"CON-{user.id:05d}"
    db.session.commit()


def ensure_user_monitoring_columns():
    """Add nullable monitoring metadata to the existing users table without deleting data."""
    inspector = inspect(db.engine)
    existing_columns = {column["name"] for column in inspector.get_columns("users")}
    if "last_login_at" not in existing_columns:
        db.session.execute(text("ALTER TABLE users ADD COLUMN last_login_at DATETIME NULL"))
    db.session.commit()


def ensure_default_hr_admin():
    """Give local development a working HR admin when the app is started fresh."""
    if is_production_environment():
        return

    if User.query.filter_by(role="hr_admin").first():
        return

    admin_email = (os.getenv("HR_ADMIN_EMAIL") or "hr@connect.local").strip().lower()
    admin_password = os.getenv("HR_ADMIN_PASSWORD") or "StrongPass123"
    admin_name = os.getenv("HR_ADMIN_NAME") or "HR Administrator"

    admin = User(
        full_name=admin_name,
        email=admin_email,
        role="hr_admin",
        is_email_verified=True,
        is_active=True,
    )
    admin.set_password(admin_password)
    db.session.add(admin)
    db.session.commit()
    current_app.logger.warning(
        "Created default HR admin account for local development: %s. Update HR_ADMIN_EMAIL/HR_ADMIN_PASSWORD in .env to override.",
        admin_email,
    )


def create_app(test_config=None):
    app = Flask(__name__)
    runtime_environment = get_runtime_environment_name()

    smtp_default_sender = os.getenv("SMTP_DEFAULT_SENDER") or os.getenv("SMTP_SENDER") or "noreply@connect.local"
    mail_sender_email = os.getenv("MAIL_SENDER_EMAIL") or smtp_default_sender

    app.config.update(
        SECRET_KEY=os.getenv("SECRET_KEY", "dev-only-change-this"),
        SQLALCHEMY_DATABASE_URI=get_database_uri(),
        SQLALCHEMY_TRACK_MODIFICATIONS=False,
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=os.getenv("COOKIE_SECURE", "false").lower() == "true",
        PERMANENT_SESSION_LIFETIME=timedelta(hours=8),
        OTP_TTL_MINUTES=5,
        OTP_MAX_ATTEMPTS=5,
        OTP_DEV_SHOW=os.getenv("OTP_DEV_SHOW", "true").lower() == "true",
        ENV=runtime_environment,
        APP_BASE_URL=os.getenv("APP_BASE_URL") or "http://localhost:5000",
        SMTP_SERVER=os.getenv("SMTP_SERVER"),
        SMTP_PORT=int(os.getenv("SMTP_PORT", "587")) if os.getenv("SMTP_PORT") else 587,
        SMTP_USE_TLS=os.getenv("SMTP_USE_TLS", "true").lower() == "true",
        SMTP_USE_SSL=os.getenv("SMTP_USE_SSL", "false").lower() == "true",
        SMTP_USERNAME=os.getenv("SMTP_USERNAME"),
        SMTP_PASSWORD=os.getenv("SMTP_PASSWORD"),
        SMTP_DEFAULT_SENDER=smtp_default_sender,
        SMTP_SENDER=smtp_default_sender,
        MAIL_SENDER_EMAIL=mail_sender_email,
    )

    app.logger.info("CONNECT runtime env: %s", app.config["ENV"])
    if test_config:
        app.config.update(test_config)

    app.config["UPLOAD_FOLDER"] = os.path.join(app.root_path, "static", "uploads", "profile_photos")
    app.config["MAX_CONTENT_LENGTH"] = 10 * 1024 * 1024

    db.init_app(app)
    csrf = CSRFProtect()
    csrf.init_app(app)
    app.config["WTF_CSRF_ENABLED"] = not app.config.get("TESTING", False)

    with app.app_context():
        db.create_all()
        ensure_user_monitoring_columns()
        ensure_user_profile_columns()
        ensure_default_hr_admin()

    @app.errorhandler(CSRFError)
    def handle_csrf_error(error):
        flash("The form has expired or is invalid. Please try again.", "danger")
        return redirect(request.referrer or url_for("portal_selection"))

    @app.context_processor
    def inject_roles():
        return {"role_labels": ROLE_LABELS}

    def get_active_session_user():
        """Validate the logged-in user against the database."""
        user_id = session.get("user_id")

        if not user_id:
            return None

        user = db.session.get(User, user_id)

        if user is None:
            session.clear()
            return None

        if not user.employee_id:
            user.employee_id = f"CON-{user.id:05d}"
            db.session.commit()

        if not user.is_active:
            session.clear()
            g.account_deactivated = True
            flash("Your account has been deactivated by HR. Please contact HR for assistance.", "danger")
            return None

        if user.role != session.get("role"):
            session.clear()
            return None

        return user


    def login_required(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            user = get_active_session_user()

            if user is None:
                if not getattr(g, "account_deactivated", False):
                    flash("Your session is invalid. Please log in again.", "warning")
                return redirect(url_for("portal_selection"))

            return view(*args, **kwargs)

        return wrapped


    def role_required(*roles):
        def decorator(view):
            @wraps(view)
            def wrapped(*args, **kwargs):
                user = get_active_session_user()

                if user is None:
                    if not getattr(g, "account_deactivated", False):
                        flash("Your session is invalid. Please log in again.", "warning")
                    return redirect(url_for("portal_selection"))

                if user.role not in roles:
                    abort(403)

                return view(*args, **kwargs)

            return wrapped

        return decorator

    def issue_dev_otp(user):
        code = f"{secrets.randbelow(1_000_000):06d}"
        user.otp_hash = hash_otp(code, app.config["SECRET_KEY"])
        user.otp_expires_at = datetime.utcnow() + timedelta(minutes=app.config["OTP_TTL_MINUTES"])
        user.otp_attempts = 0
        db.session.commit()
        # Development-only delivery: printed to the server terminal, never stored in session.
        current_app.logger.warning("DEVELOPMENT OTP for %s: %s", user.email, code)
        return code

    def save_profile_photo(file_storage):
        if file_storage is None or not file_storage.filename:
            return None

        filename = secure_filename(file_storage.filename)
        if not filename:
            return None

        extension = os.path.splitext(filename)[1].lower().lstrip(".")
        if extension not in {"jpg", "jpeg", "png", "webp"}:
            raise ValueError("Only JPG, JPEG, PNG, and WEBP files are allowed.")

        file_storage.seek(0, os.SEEK_END)
        size = file_storage.tell()
        file_storage.seek(0)
        if size > app.config["MAX_CONTENT_LENGTH"]:
            raise ValueError("Profile photo must be 2MB or smaller.")

        unique_name = f"{uuid.uuid4().hex}.{extension}"
        file_storage.save(os.path.join(app.config["UPLOAD_FOLDER"], unique_name))
        return unique_name

    def ensure_employee_id(user):
        if user.employee_id:
            return user.employee_id
        user.employee_id = f"CON-{user.id:05d}"
        return user.employee_id

    @app.get("/")
    def home():
        return render_template("index.html")

    @app.get("/portals")
    def portal_selection():
        session.pop("user_id", None)
        session.pop("role", None)
        session.pop("user_name", None)
        session.pop("pending_verification_email", None)
        return render_template("portals.html")

    @app.route("/register/<role>", methods=["GET", "POST"])
    @csrf.exempt
    def register(role):
        session.pop("user_id", None)
        session.pop("role", None)
        session.pop("user_name", None)
        if role not in ("contract_worker", "company_employee"):
            abort(404)
        if request.method == "POST":
            full_name = request.form.get("full_name", "").strip()
            email = request.form.get("email", "").strip().lower()
            phone = request.form.get("phone", "").strip() or None
            password = request.form.get("password", "")
            confirm = request.form.get("confirm_password", "")

            if not full_name or len(full_name) > 120:
                flash("Enter your name (maximum 120 characters).", "danger")
            elif not email or len(email) > 190 or "@" not in email:
                flash("Enter a valid email address.", "danger")
            elif len(password) < 10 or len(password) > 128:
                flash("Password must be between 10 and 128 characters.", "danger")
            elif password != confirm:
                flash("Passwords do not match.", "danger")
            elif User.query.filter_by(email=email).first():
                flash("An account with this email already exists.", "danger")
            elif phone and User.query.filter_by(phone=phone).first():
                flash("An account with this phone number already exists.", "danger")
            else:
                user = User(
                    full_name=full_name,
                    email=email,
                    phone=phone,
                    role=role,
                    is_email_verified=False,
                )
                user.set_password(password)
                db.session.add(user)
                try:
                    db.session.commit()
                except Exception:
                    db.session.rollback()
                    current_app.logger.exception("Registration database error")
                    flash("Could not create the account. Check the database and try again.", "danger")
                    return render_template("register.html", role=role, role_label=ROLE_LABELS[role])

                user.employee_id = f"CON-{user.id:05d}"
                db.session.commit()
                issue_dev_otp(user)
                session["pending_verification_email"] = user.email
                flash("Account created. Enter the development OTP printed in the Flask terminal.", "info")
                return redirect(url_for("verify_otp"))

        return render_template("register.html", role=role, role_label=ROLE_LABELS[role])

    @app.route("/verify-otp", methods=["GET", "POST"])
    @csrf.exempt
    def verify_otp():
        email = session.get("pending_verification_email")
        if not email:
            flash("Start by registering an account.", "warning")
            return redirect(url_for("portal_selection"))
        user = User.query.filter_by(email=email).first()
        if not user:
            session.pop("pending_verification_email", None)
            return redirect(url_for("portal_selection"))

        if request.method == "POST":
            code = request.form.get("otp", "").strip()
            if user.otp_attempts >= app.config["OTP_MAX_ATTEMPTS"]:
                flash("Too many attempts. Request a new OTP.", "danger")
            elif not user.otp_hash or not user.otp_expires_at or datetime.utcnow() > user.otp_expires_at:
                flash("OTP expired. Request a new one.", "danger")
            elif not secrets.compare_digest(user.otp_hash, hash_otp(code, app.config["SECRET_KEY"])):
                user.otp_attempts += 1
                db.session.commit()
                flash("Incorrect OTP.", "danger")
            else:
                user.is_email_verified = True
                user.otp_hash = None
                user.otp_expires_at = None
                user.otp_attempts = 0
                user.last_login_at = datetime.utcnow()
                db.session.commit()
                session.pop("pending_verification_email", None)
                session.clear()
                session["user_id"] = user.id
                session["role"] = user.role
                session["user_name"] = user.full_name
                session.permanent = True
                flash("Your account is verified. Welcome to CONNECT!", "success")
                return redirect(url_for("dashboard"))

        return render_template("verify_otp.html", email=email)

    @app.post("/resend-otp")
    @csrf.exempt
    def resend_otp():
        email = session.get("pending_verification_email")
        user = User.query.filter_by(email=email).first() if email else None
        if not user:
            flash("Registration session not found. Please register again.", "warning")
            return redirect(url_for("portal_selection"))
        issue_dev_otp(user)
        flash("A new development OTP was printed in the Flask terminal.", "info")
        return redirect(url_for("verify_otp"))

    @app.route("/change-password", methods=["GET", "POST"])
    @csrf.exempt
    @login_required
    def change_password():
        user = get_active_session_user()
        if user is None:
            flash("Your session is invalid or your account is inactive. Please log in again.", "warning")
            return redirect(url_for("portal_selection"))

        if request.method == "POST":
            current_password = request.form.get("current_password", "")
            new_password = request.form.get("new_password", "")
            confirm_password = request.form.get("confirm_password", "")

            if not user.check_password(current_password):
                flash("Current password is incorrect.", "danger")
            elif not password_policy_is_valid(new_password):
                flash("Password must be between 10 and 128 characters.", "danger")
            elif new_password != confirm_password:
                flash("New password and confirm password do not match.", "danger")
            else:
                user.set_password(new_password)
                db.session.commit()
                flash("Your password has been updated successfully.", "success")
                return redirect(url_for("profile"))

        return render_template("change_password.html", user=user, role_label=ROLE_LABELS.get(user.role, user.role))

    @app.route("/login/<role>", methods=["GET", "POST"])
    @csrf.exempt
    def login(role):
        session.pop("user_id", None)
        session.pop("role", None)
        session.pop("user_name", None)
        if role not in ROLE_LABELS:
            abort(404)
        if request.method == "POST":
            email = request.form.get("email", "").strip().lower()
            password = request.form.get("password", "")
            user = User.query.filter_by(email=email, role=role).first()
            if not user or not user.check_password(password):
                flash("Invalid email or password for this portal.", "danger")
            elif not user.is_active:
                flash("Your account has been deactivated by HR. Please contact HR for assistance.", "danger")
            elif not user.is_email_verified:
                session["pending_verification_email"] = user.email
                flash("Please verify your email before logging in.", "warning")
                return redirect(url_for("verify_otp"))
            else:
                if not user.employee_id:
                    user.employee_id = f"CON-{user.id:05d}"
                user.last_login_at = datetime.utcnow()
                db.session.commit()
                session.clear()
                session["user_id"] = user.id
                session["role"] = user.role
                session["user_name"] = user.full_name
                session.permanent = True
                return redirect(url_for("dashboard"))
        return render_template("login.html", role=role, role_label=ROLE_LABELS[role])

    @app.get("/dashboard")
    @login_required
    def dashboard():
        role = session.get("role")
        if role == "contract_worker":
            return redirect(url_for("worker_dashboard"))
        if role == "company_employee":
            return redirect(url_for("employee_dashboard"))
        if role == "hr_admin":
            return redirect(url_for("hr_dashboard"))
        session.clear()
        return redirect(url_for("portal_selection"))

    @app.get("/dashboard/worker")
    @role_required("contract_worker")
    def worker_dashboard():
        return render_template("dashboard.html", title="Contract Worker Dashboard", subtitle="Your workforce workspace", role="Contract Worker")

    @app.get("/dashboard/employee")
    @role_required("company_employee")
    def employee_dashboard():
        return render_template("dashboard.html", title="Company Employee Dashboard", subtitle="Your employee workspace", role="Company Employee")

    @app.get("/dashboard/hr")
    @role_required("hr_admin")
    def hr_dashboard():
        return render_template("dashboard.html", title="HR Administrator Dashboard", subtitle="Workforce administration workspace", role="HR Administrator")

    def get_user_monitoring_stats():
        total_users = User.query.count()
        active_users = User.query.filter_by(is_active=True).count()
        inactive_users = User.query.filter_by(is_active=False).count()
        pending_users = User.query.filter_by(is_email_verified=False).count()
        return {
            "total_users": total_users,
            "active_users": active_users,
            "inactive_users": inactive_users,
            "pending_users": pending_users,
            "hr_admins": User.query.filter_by(role="hr_admin").count(),
            "company_employees": User.query.filter_by(role="company_employee").count(),
            "contract_workers": User.query.filter_by(role="contract_worker").count(),
        }

    @app.route("/admin", methods=["GET"])
    @app.route("/admin/users", methods=["GET"])
    @login_required
    @role_required("hr_admin")
    def admin_users():
        page = request.args.get("page", 1, type=int)
        if page < 1:
            page = 1

        search = request.args.get("q", "").strip()
        role_filter = request.args.get("role", "all")
        status_filter = request.args.get("status", "all")
        sort = request.args.get("sort", "created_at_desc")

        if role_filter not in ["all", "contract_worker", "company_employee", "hr_admin"]:
            role_filter = "all"
        if status_filter not in ["all", "active", "inactive", "pending"]:
            status_filter = "all"
        if sort not in ["created_at_desc", "created_at_asc"]:
            sort = "created_at_desc"

        users_query = User.query
        if search:
            term = f"%{search}%"
            users_query = users_query.filter(
                or_(
                    User.full_name.ilike(term),
                    User.email.ilike(term),
                    User.employee_id.ilike(term),
                    User.phone.ilike(term),
                )
            )
        if role_filter != "all":
            users_query = users_query.filter(User.role == role_filter)
        if status_filter == "active":
            users_query = users_query.filter(User.is_active.is_(True))
        elif status_filter == "inactive":
            users_query = users_query.filter(User.is_active.is_(False))
        elif status_filter == "pending":
            users_query = users_query.filter(User.is_email_verified.is_(False))

        if sort == "created_at_asc":
            users_query = users_query.order_by(User.created_at.asc())
        else:
            users_query = users_query.order_by(User.created_at.desc())

        pagination = users_query.paginate(page=page, per_page=20, error_out=False)
        return render_template(
            "admin_users.html",
            users=pagination.items,
            pagination=pagination,
            search_query=search,
            role_filter=role_filter,
            status_filter=status_filter,
            sort=sort,
            stats=get_user_monitoring_stats(),
        )

    @app.get("/admin/users/<int:user_id>")
    @login_required
    @role_required("hr_admin")
    def admin_user_detail(user_id):
        user = db.session.get(User, user_id)
        if not user:
            abort(404)
        return render_template(
            "admin_user_detail.html",
            user=user,
            role_label=ROLE_LABELS.get(user.role, user.role),
            default_avatar=url_for("static", filename="images/default-avatar.svg"),
            stats=get_user_monitoring_stats(),
        )

    @app.post("/admin/users/<int:user_id>/status")
    @login_required
    @role_required("hr_admin")
    def admin_user_status(user_id):
        current_user = get_active_session_user()
        if current_user is None:
            flash("Your session is invalid or your account is inactive. Please log in again.", "warning")
            return redirect(url_for("portal_selection"))

        user = db.session.get(User, user_id)
        if not user:
            abort(404)

        action = request.form.get("action", "")
        if user.id == current_user.id:
            flash("You cannot deactivate your own HR administrator account.", "warning")
            return redirect(url_for("admin_user_detail", user_id=user.id))

        if action not in {"activate", "deactivate"}:
            flash("Invalid account action selected.", "danger")
            return redirect(url_for("admin_user_detail", user_id=user.id))

        user.is_active = action == "activate"
        db.session.commit()
        status_label = "activated" if user.is_active else "deactivated"
        flash(f"User account has been {status_label}.", "success")
        return redirect(url_for("admin_user_detail", user_id=user.id))

    @app.route("/profile", methods=["GET", "POST"])
    @csrf.exempt
    @login_required
    def profile():
        current_user = get_active_session_user()
        if current_user is None:
            flash("Your session is invalid or your account is inactive. Please log in again.", "warning")
            return redirect(url_for("portal_selection"))

        user = db.session.get(User, current_user.id)
        if user is None:
            session.clear()
            flash("Your session is invalid or your account is inactive. Please log in again.", "warning")
            return redirect(url_for("portal_selection"))

        if request.method == "POST":
            full_name = request.form.get("full_name", "").strip() or user.full_name
            phone = request.form.get("phone", "").strip() or None
            uploaded_photo = request.files.get("profile_photo")

            if len(full_name) > 120:
                flash("Enter your full name (maximum 120 characters).", "danger")
            elif phone is not None and len(phone) > 20:
                flash("Phone number must be 20 characters or fewer.", "danger")
            elif phone and User.query.filter(User.phone == phone, User.id != user.id).first():
                flash("This phone number is already in use by another account.", "danger")
            else:
                try:
                    if uploaded_photo and uploaded_photo.filename:
                        new_photo = save_profile_photo(uploaded_photo)
                        if new_photo:
                            if user.profile_photo:
                                old_path = os.path.join(app.config["UPLOAD_FOLDER"], user.profile_photo)
                                if os.path.exists(old_path):
                                    os.remove(old_path)
                            user.profile_photo = new_photo
                except ValueError as exc:
                    flash(str(exc), "danger")
                    return render_template(
                        "profile.html",
                        user=user,
                        role_label=ROLE_LABELS.get(user.role, user.role),
                    )

                user.full_name = full_name
                user.phone = phone
                if not user.employee_id:
                    ensure_employee_id(user)
                db.session.commit()
                flash("Profile updated successfully.", "success")
                return redirect(url_for("profile"))

        return render_template(
            "profile.html",
            user=user,
            role_label=ROLE_LABELS.get(user.role, user.role),
            default_avatar=url_for("static", filename="images/default-avatar.svg"),
        )

    @app.route("/profile/<int:user_id>", methods=["GET", "POST"])
    @login_required
    def profile_by_id(user_id):
        current_user = get_active_session_user()
        if current_user is None:
            flash("Your session is invalid or your account is inactive. Please log in again.", "warning")
            return redirect(url_for("portal_selection"))

        if user_id != current_user.id:
            flash("Access denied. You can only view or edit your own profile.", "danger")
            return redirect(url_for("profile"))

        return profile()

    @app.route("/profile/<int:user_id>/designation", methods=["GET", "POST"])
    @csrf.exempt
    @login_required
    @role_required("hr_admin")
    def designation_management(user_id):
        user = db.session.get(User, user_id)
        if not user:
            abort(404)

        if request.method == "POST":
            job_title = request.form.get("job_title", "").strip()
            if not job_title or len(job_title) > 120:
                flash("Enter a valid designation (maximum 120 characters).", "danger")
            else:
                user.job_title = job_title
                db.session.commit()
                flash(f"Designation updated for {user.full_name}.", "success")
                return redirect(url_for("admin_users"))

        return render_template("designation.html", user=user, role_label=ROLE_LABELS.get(user.role, user.role))

    @app.post("/logout")
    @csrf.exempt
    def logout():
        session.clear()
        flash("You have been logged out.", "success")
        return redirect(url_for("home"))

    @app.get("/health")
    def health():
        return {"status": "ok", "service": "CONNECT"}

    @app.get("/health/db")
    def database_health():
        try:
            db.session.execute(text("SELECT 1"))
            return {"database": "connected"}, 200
        except Exception:
            db.session.rollback()
            app.logger.exception("Database health check failed")
            return {"database": "unavailable"}, 503

    @app.cli.command("init-db")
    def init_db():
        with app.app_context():
            db.create_all()
        print("Database tables created.")

    @app.cli.command("create-admin")
    def create_admin():
        """Create the first HR administrator without public self-registration."""
        import getpass
        with app.app_context():
            name = input("HR administrator full name: ").strip()
            email = input("HR administrator email: ").strip().lower()
            password = getpass.getpass("Password (10-128 characters): ")
            if not name or not email or len(password) < 10 or len(password) > 128:
                print("Invalid name/email/password.")
                return
            if User.query.filter_by(email=email).first():
                print("An account with this email already exists.")
                return
            admin = User(full_name=name, email=email, role="hr_admin", is_email_verified=True)
            admin.set_password(password)
            db.session.add(admin)
            db.session.commit()
            print("HR administrator created. Log in through the HR portal.")

    return app


app = create_app()

if __name__ == "__main__":
    app.run(debug=os.getenv("FLASK_DEBUG", "true").lower() == "true")
