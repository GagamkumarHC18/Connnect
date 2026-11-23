from datetime import datetime, timezone
from flask import Blueprint, abort, current_app, flash, redirect, render_template, request, session, url_for

from extensions import db
from models import User
from modules.auth.models import LoginActivity, UserNotification, UserPreference
from modules.attendance.models import BiometricConsent


settings_bp = Blueprint("settings", __name__, url_prefix="/settings")


@settings_bp.before_request
def require_approved_account():
    user_id = session.get("user_id")
    user = db.session.get(User, user_id) if user_id else None
    if user is None or not user.is_active or user.approval_status != "approved" or user.role != session.get("role"):
        flash("Please sign in to open your account settings.", "warning")
        return redirect(url_for("portal_selection"))
def _current_user():
    return db.session.get(User, session.get("user_id"))


@settings_bp.get("")
def home():
    user = _current_user()
    return render_template("settings.html", user=user)


@settings_bp.get("/face")
def face():
    user = _current_user()
    if user.role == "hr_admin":
        return redirect(url_for("hr_attendance"))
    return redirect(url_for("biometric_setup"))


@settings_bp.get("/biometric")
def biometric():
    user = _current_user()
    if user.role == "hr_admin":
        return redirect(url_for("hr_attendance"))
    return redirect(url_for("biometric_setup"))


@settings_bp.route("/notifications", methods=["GET", "POST"])
def notifications():
    user = _current_user()
    preferences = db.session.get(UserPreference, user.id)
    if request.method == "POST":
        if preferences is None:
            preferences = UserPreference(user_id=user.id)
            db.session.add(preferences)
        preferences.email_notifications = request.form.get("email_notifications") == "on"
        preferences.attendance_updates = request.form.get("attendance_updates") == "on"
        preferences.security_alerts = request.form.get("security_alerts") == "on"
        db.session.commit()
        flash("Your notification choices have been saved.", "success")
        return redirect(url_for("settings.notifications"))
    if preferences is None:
        preferences = UserPreference(
            user_id=user.id, email_notifications=True, attendance_updates=True, security_alerts=True,
        )
    notices = UserNotification.query.filter_by(user_id=user.id).order_by(UserNotification.created_at.desc()).limit(20).all()
    return render_template("settings_notifications.html", preferences=preferences, notices=notices)


@settings_bp.post("/notifications/<int:notification_id>/read")
def mark_notification_read(notification_id):
    user = _current_user()
    notice = UserNotification.query.filter_by(id=notification_id, user_id=user.id).first_or_404()
    notice.read_at = datetime.now(timezone.utc).replace(tzinfo=None)
    db.session.commit()
    return redirect(url_for("settings.notifications"))


@settings_bp.get("/privacy")
def privacy():
    user = _current_user()
    consents = BiometricConsent.query.filter_by(user_id=user.id).order_by(BiometricConsent.consented_at.desc()).all()
    return render_template("settings_privacy.html", consents=consents)


@settings_bp.get("/activity")
def activity():
    user = _current_user()
    if user.role != "hr_admin":
        abort(403)
    entries = LoginActivity.query.order_by(LoginActivity.created_at.desc()).limit(200).all()
    return render_template("settings_activity.html", entries=entries)


@settings_bp.get("/help")
def help_page():
    return render_template("settings_help.html", support_email=current_app.config.get("SUPPORT_EMAIL"))
