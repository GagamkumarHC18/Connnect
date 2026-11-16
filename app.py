import os
import secrets
import hashlib
from datetime import datetime, timedelta
from functools import wraps

from flask import (
    Flask, render_template, redirect, url_for, request, flash,
    session, current_app, abort
)
from dotenv import load_dotenv
from sqlalchemy import text, or_
from werkzeug.security import check_password_hash

from extensions import db
from models import User

load_dotenv(override=True)

ROLE_LABELS = {
    "contract_worker": "Contract Worker",
    "company_employee": "Company Employee",
    "hr_admin": "HR Administrator",
}


def hash_otp(code, secret):
    return hashlib.sha256(f"{secret}:{code}".encode("utf-8")).hexdigest()


def create_app(test_config=None):
    app = Flask(__name__)
    app.config.update(
        SECRET_KEY=os.getenv("SECRET_KEY", "dev-only-change-this"),
        SQLALCHEMY_DATABASE_URI=os.getenv(
            "DATABASE_URL",
            "mysql+pymysql://connect_user:change_me@127.0.0.1:3306/connect_db"
        ),
        SQLALCHEMY_TRACK_MODIFICATIONS=False,
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=os.getenv("COOKIE_SECURE", "false").lower() == "true",
        PERMANENT_SESSION_LIFETIME=timedelta(hours=8),
        OTP_TTL_MINUTES=5,
        OTP_MAX_ATTEMPTS=5,
        OTP_DEV_SHOW=os.getenv("OTP_DEV_SHOW", "true").lower() == "true",
    )
    if test_config:
        app.config.update(test_config)

    db.init_app(app)

    @app.context_processor
    def inject_roles():
        return {"role_labels": ROLE_LABELS}

    def login_required(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            if not session.get("user_id"):
                flash("Please log in to continue.", "warning")
                return redirect(url_for("portal_selection"))
            return view(*args, **kwargs)
        return wrapped

    def role_required(*roles):
        def decorator(view):
            @wraps(view)
            def wrapped(*args, **kwargs):
                if not session.get("user_id"):
                    flash("Please log in to continue.", "warning")
                    return redirect(url_for("portal_selection"))
                if session.get("role") not in roles:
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

    @app.get("/")
    def home():
        return render_template("index.html")

    @app.get("/portals")
    def portal_selection():
        return render_template("portals.html")

    @app.route("/register/<role>", methods=["GET", "POST"])
    def register(role):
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

                issue_dev_otp(user)
                session["pending_verification_email"] = user.email
                flash("Account created. Enter the development OTP printed in the Flask terminal.", "info")
                return redirect(url_for("verify_otp"))

        return render_template("register.html", role=role, role_label=ROLE_LABELS[role])

    @app.route("/verify-otp", methods=["GET", "POST"])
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
    def resend_otp():
        email = session.get("pending_verification_email")
        user = User.query.filter_by(email=email).first() if email else None
        if not user:
            flash("Registration session not found. Please register again.", "warning")
            return redirect(url_for("portal_selection"))
        issue_dev_otp(user)
        flash("A new development OTP was printed in the Flask terminal.", "info")
        return redirect(url_for("verify_otp"))

    @app.route("/login/<role>", methods=["GET", "POST"])
    def login(role):
        if role not in ROLE_LABELS:
            abort(404)
        if request.method == "POST":
            email = request.form.get("email", "").strip().lower()
            password = request.form.get("password", "")
            user = User.query.filter_by(email=email, role=role, is_active=True).first()
            if not user or not user.check_password(password):
                flash("Invalid email or password for this portal.", "danger")
            elif not user.is_email_verified:
                session["pending_verification_email"] = user.email
                flash("Please verify your email before logging in.", "warning")
                return redirect(url_for("verify_otp"))
            else:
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

    @app.get("/admin")
    @login_required
    @role_required("hr_admin")
    def admin_users():
        search = request.args.get("q", "").strip()
        users_query = User.query
        if search:
            term = f"%{search}%"
            users_query = users_query.filter(
                or_(
                    User.full_name.ilike(term),
                    User.email.ilike(term),
                    User.role.ilike(term),
                )
            )
        users = users_query.order_by(User.id.asc()).all()
        return render_template("admin.html", users=users, search_query=search)

    @app.get("/profile")
    @login_required
    def profile():
        user = db.session.get(User, session["user_id"])
        return render_template("profile.html", user=user, role_label=ROLE_LABELS.get(user.role, user.role))

    @app.post("/logout")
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
