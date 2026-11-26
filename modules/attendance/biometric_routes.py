"""Consent, biometric enrollment, demo fingerprint, and device management APIs."""

import hashlib
import hmac
import secrets
import threading
from datetime import datetime, timedelta, timezone

from flask import Blueprint, abort, current_app, g, jsonify, request, session
from sqlalchemy.exc import IntegrityError

from extensions import db
from models import User
from modules.attendance.face_engine import (
    BiometricConfigurationError, FaceInputError, check_face_service, compare_embeddings,
    decrypt_embedding, encrypt_embedding, extract_embedding,
)
from modules.attendance.models import (
    AttendanceDevice, BiometricAuditEvent, BiometricConsent,
    FaceBiometricEnrollment, FingerprintDemoCredential, PunchDeviceEvent,
    PunchDeviceSyncLog,
)
from modules.attendance.routes import _db_time, _manual_fallback_enabled, _now_utc, record_punch_for_user


biometric_bp = Blueprint("biometric", __name__, url_prefix="/api/biometric")
device_bp = Blueprint("punch_devices", __name__, url_prefix="/api/punch-device")
ALL_ROLES = {"company_employee", "contract_worker", "hr_admin"}
SELF_ROLES = {"company_employee", "contract_worker"}

# Rate limiting state: user_id -> {"failures": int, "locked_until": datetime or None}
# LIMITATION: This in-memory state resets when the application restarts and is not
# shared across multiple worker processes. For production deployments with multiple
# workers, a shared store (e.g., Redis) should be used instead.
_rate_limit_state = {}
_rate_limit_lock = threading.Lock()
LOCK_DURATION = timedelta(minutes=5)
MAX_FAILURES = 5


def _audit(user_id, method, event_type, success, reason=None):
    db.session.add(BiometricAuditEvent(
        user_id=user_id, method=method, event_type=event_type,
        success=bool(success), reason_code=reason,
    ))
    db.session.commit()


def _active_consent(user_id):
    return BiometricConsent.query.filter_by(user_id=user_id, withdrawn_at=None).order_by(BiometricConsent.consented_at.desc()).first()


def _check_rate_limit(user_id):
    """Check if user is rate limited. Returns (limited, retry_after_seconds)."""
    with _rate_limit_lock:
        state = _rate_limit_state.get(user_id)
        now = _now_utc()
        if state and state.get("locked_until") and now < state["locked_until"]:
            retry_after = int((state["locked_until"] - now).total_seconds())
            return True, max(1, retry_after)
        if state and state.get("locked_until") and now >= state["locked_until"]:
            # Lock expired, reset failures
            _rate_limit_state[user_id] = {"failures": 0, "locked_until": None}
        return False, 0


def _record_verification_failure(user_id):
    """Record a genuine face match failure. Returns (limited, retry_after_seconds)."""
    with _rate_limit_lock:
        state = _rate_limit_state.get(user_id, {"failures": 0, "locked_until": None})
        state["failures"] += 1
        if state["failures"] >= MAX_FAILURES:
            state["locked_until"] = _now_utc() + LOCK_DURATION
            current_app.logger.warning(
                "Face verification rate limit triggered for user %s: %d consecutive failures",
                user_id, state["failures"]
            )
        _rate_limit_state[user_id] = state
        if state.get("locked_until"):
            retry_after = int((state["locked_until"] - _now_utc()).total_seconds())
            return True, max(1, retry_after)
        return False, 0


def _record_verification_success(user_id):
    """Reset failure count on successful verification."""
    with _rate_limit_lock:
        _rate_limit_state[user_id] = {"failures": 0, "locked_until": None}


@biometric_bp.before_request
def require_logged_in_user():
    pending_user_id = session.get("pending_biometric_user_id")
    if pending_user_id:
        allowed_pending_endpoints = {
            "biometric.biometric_status",
            "biometric.biometric_consent",
            "biometric.face_enroll",
        }
        user = db.session.get(User, pending_user_id)
        if (request.endpoint not in allowed_pending_endpoints or user is None
                or not user.is_active or not user.is_email_verified
                or user.approval_status != "pending"
                or user.role not in SELF_ROLES):
            abort(401)
        g.biometric_user = user
        g.biometric_registration_only = True
        return
    user_id = session.get("user_id")
    user = db.session.get(User, user_id) if user_id else None
    if user is None or not user.is_active or user.approval_status != "approved" or user.role != session.get("role"):
        abort(401)
    if user.role not in ALL_ROLES:
        abort(403)
    g.biometric_user = user
    g.biometric_registration_only = False


def _require_self():
    if g.biometric_user.role not in SELF_ROLES:
        abort(403)


def _require_hr():
    if g.biometric_user.role != "hr_admin":
        abort(403)


@biometric_bp.get("/status")
def biometric_status():
    _require_self()
    user = g.biometric_user
    enrollment = FaceBiometricEnrollment.query.filter_by(user_id=user.id).first()
    credential = FingerprintDemoCredential.query.filter_by(user_id=user.id).first()
    face_service_error = None
    try:
        check_face_service()
        face_available = True
    except BiometricConfigurationError as exc:
        face_available = False
        face_service_error = str(exc)
    consent = _active_consent(user.id)
    registration_status = enrollment.status if enrollment else "not_registered"
    return jsonify({
        "face_available": face_available,
        "face_service_error": face_service_error,
        "face_consent_active": bool(consent),
        "face_enrollment_status": enrollment.status if enrollment else None,
        "biometric_registration_status": registration_status,
        "attendance_verification_ready": registration_status == "approved" and bool(consent),
        "fingerprint_demo_enrolled": credential is not None,
        "manual_fallback_enabled": _manual_fallback_enabled(),
    })


@biometric_bp.post("/consent")
def biometric_consent():
    _require_self()
    payload = request.get_json(silent=True) or request.form
    if payload.get("consent") not in (True, "true", "1", "on", 1):
        return jsonify({"error": "Explicit consent is required before face enrollment."}), 400
    consent = _active_consent(g.biometric_user.id)
    if consent is not None:
        return jsonify({"consent": "active", "consented_at": consent.consented_at.isoformat() + "Z"}), 200
    consent = BiometricConsent(user_id=g.biometric_user.id, policy_version="face-v1")
    db.session.add(consent)
    db.session.add(BiometricAuditEvent(user_id=g.biometric_user.id, method="face", event_type="consent_granted", success=True))
    db.session.commit()
    return jsonify({"consent": "active", "consented_at": consent.consented_at.isoformat() + "Z"}), 201


@biometric_bp.post("/face/enroll")
def face_enroll():
    _require_self()
    if _active_consent(g.biometric_user.id) is None:
        return jsonify({"error": "Record explicit biometric consent before enrollment."}), 403
    upload = request.files.get("image")
    if upload is None:
        return jsonify({"error": "A camera frame is required."}), 400
    image_bytes = upload.read(current_app.config.get("BIOMETRIC_MAX_IMAGE_BYTES", 4 * 1024 * 1024) + 1)
    try:
        embedding = extract_embedding(image_bytes)
        encrypted = encrypt_embedding(embedding)
    except FaceInputError as exc:
        _audit(g.biometric_user.id, "face", "enrollment", False, "invalid_image")
        return jsonify({"error": str(exc)}), 400
    except BiometricConfigurationError:
        current_app.logger.exception("Face enrollment is not configured")
        return jsonify({"error": "Face enrollment is unavailable. Configure the server encryption key and model files."}), 503

    enrollment = FaceBiometricEnrollment.query.filter_by(user_id=g.biometric_user.id).first()
    if enrollment and enrollment.status in {"pending", "approved"}:
        return jsonify({"error": "A pending or approved face enrollment already exists."}), 409
    if enrollment is None:
        enrollment = FaceBiometricEnrollment(user_id=g.biometric_user.id, encrypted_template=encrypted, status="pending")
        db.session.add(enrollment)
    else:
        enrollment.encrypted_template = encrypted
        enrollment.status = "pending"
        enrollment.created_at = _db_time(_now_utc())
        enrollment.reviewed_by = None
        enrollment.reviewed_at = None
        enrollment.review_note = None
    db.session.add(BiometricAuditEvent(user_id=g.biometric_user.id, method="face", event_type="enrollment_submitted", success=True))
    db.session.commit()
    return jsonify({"status": "pending_hr_approval"}), 201


@biometric_bp.post("/face/verify")
def face_verify():
    _require_self()
    user = g.biometric_user
    if _active_consent(user.id) is None:
        return jsonify({"error": "Face consent is not active. Use the approved fallback or renew consent."}), 403
    
    limited, retry_after = _check_rate_limit(user.id)
    if limited:
        response = jsonify({
            "error": "Too many failed face attempts. Use the approved fallback or try again later.",
            "retry_after_seconds": retry_after
        })
        response.headers["Retry-After"] = str(retry_after)
        return response, 429
    
    enrollment = FaceBiometricEnrollment.query.filter_by(user_id=user.id, status="approved").first()
    if enrollment is None:
        return jsonify({"error": "There is no HR-approved face enrollment for this account."}), 403
    upload = request.files.get("image")
    if upload is None:
        return jsonify({"error": "A camera frame is required."}), 400
    image_bytes = upload.read(current_app.config.get("BIOMETRIC_MAX_IMAGE_BYTES", 4 * 1024 * 1024) + 1)
    try:
        probe = extract_embedding(image_bytes)
        reference = decrypt_embedding(enrollment.encrypted_template)
        score, matched = compare_embeddings(reference, probe)
        
        # Diagnostic logging for match score (no sensitive data)
        if current_app.config.get("FACE_VERIFY_DEBUG_LOG", False):
            current_app.logger.info(
                "Face verify: user=%s score=%.4f threshold=%.4f matched=%s",
                user.id, score, float(current_app.config.get("FACE_MATCH_MIN_COSINE", 0.363)), matched
            )
    except FaceInputError as exc:
        _audit(user.id, "face", "verification", False, "invalid_image")
        return jsonify({"error": str(exc)}), 400
    except BiometricConfigurationError:
        current_app.logger.exception("Face verification is not configured")
        return jsonify({"error": "Face verification is temporarily unavailable."}), 503
    
    if not matched:
        _audit(user.id, "face", "verification", False, "no_match")
        limited, retry_after = _record_verification_failure(user.id)
        response_data = {"error": "Face verification failed. No attendance was recorded.", "verified": False}
        if limited:
            response_data["retry_after_seconds"] = retry_after
        response = jsonify(response_data)
        if limited:
            response.headers["Retry-After"] = str(retry_after)
            return response, 429
        return response, 401
    
    _record_verification_success(user.id)
    db.session.add(BiometricAuditEvent(user_id=user.id, method="face", event_type="verification", success=True))
    db.session.commit()
    
    # Determine expected action based on current attendance state
    open_record = _current_open_for_id(user.id)
    expected_action = "check_out" if open_record else "check_in"
    record, action, error = record_punch_for_user(user, "face", True, expected_action)
    if error:
        _audit(user.id, "face", "punch_rejected", False, "invalid_transition")
        return jsonify({"error": error, "verified": True, "attendance_recorded": False}), 409
    return jsonify({
        "verified": True, "attendance_recorded": True, "action": action,
        "recorded_at": (record.check_in_at if action == "check_in" else record.check_out_at).isoformat() + "Z",
    }), 200


@biometric_bp.post("/face/withdraw")
def face_withdraw():
    _require_self()
    consents = BiometricConsent.query.filter_by(user_id=g.biometric_user.id, withdrawn_at=None).all()
    for consent in consents:
        consent.withdrawn_at = _db_time(_now_utc())
    enrollment = FaceBiometricEnrollment.query.filter_by(user_id=g.biometric_user.id).first()
    if enrollment:
        db.session.delete(enrollment)
    db.session.add(BiometricAuditEvent(user_id=g.biometric_user.id, method="face", event_type="consent_withdrawn_and_template_deleted", success=True))
    db.session.commit()
    return jsonify({"consent": "withdrawn", "template_deleted": True}), 200


@biometric_bp.post("/fingerprint-demo/enroll")
def fingerprint_demo_enroll():
    _require_self()
    return jsonify({
        "error": "The demo code is not a fingerprint or supported device credential. Register face attendance or ask HR about a connected attendance device."
    }), 410


@biometric_bp.post("/fingerprint-demo/verify")
def fingerprint_demo_verify():
    _require_self()
    # A typed demo code is not proof of a fingerprint or device identity. Keep
    # this legacy URL from being used to create attendance records.
    db.session.add(BiometricAuditEvent(
        user_id=g.biometric_user.id, method="fingerprint_demo",
        event_type="verification", success=False, reason_code="unsupported_demo_method",
    ))
    db.session.commit()
    return jsonify({
        "error": "Demo codes cannot verify identity or record attendance. Use your HR-approved face or a connected, HR-registered attendance device.",
        "verified": False,
    }), 403


@biometric_bp.get("/admin/enrollments")
def hr_face_enrollments():
    _require_hr()
    rows = FaceBiometricEnrollment.query.order_by(FaceBiometricEnrollment.created_at.desc()).all()
    users = {user.id: user for user in User.query.filter(User.id.in_([row.user_id for row in rows] or [-1])).all()}
    return jsonify({"enrollments": [{
        "id": row.id, "user_id": row.user_id,
        "full_name": users[row.user_id].full_name if row.user_id in users else "Deleted user",
        "employee_id": users[row.user_id].employee_id if row.user_id in users else None,
        "role": users[row.user_id].role if row.user_id in users else None,
        "status": row.status, "created_at": row.created_at.isoformat() + "Z",
    } for row in rows]})


@biometric_bp.patch("/admin/enrollments/<int:enrollment_id>")
def hr_review_enrollment(enrollment_id):
    _require_hr()
    enrollment = db.session.get(FaceBiometricEnrollment, enrollment_id)
    if enrollment is None or not (
        enrollment.status == "pending"
        or (enrollment.status == "approved" and (request.get_json(silent=True) or {}).get("decision") == "revoked")
    ):
        return jsonify({"error": "Pending or approved enrollment was not found."}), 404
    payload = request.get_json(silent=True) or {}
    decision = payload.get("decision")
    if decision not in {"approved", "rejected", "revoked"}:
        return jsonify({"error": "Decision must be approve, reject, or revoke."}), 400
    if decision == "revoked" and enrollment.status != "approved":
        return jsonify({"error": "Only an approved enrollment can be revoked."}), 409
    enrollment.status = decision
    enrollment.reviewed_by = g.biometric_user.id
    enrollment.reviewed_at = _db_time(_now_utc())
    enrollment.review_note = str(payload.get("note", ""))[:500] or None
    if decision in {"rejected", "revoked"}:
        enrollment.encrypted_template = ""
    event_type = "enrollment_revoked" if decision == "revoked" else f"enrollment_{decision}"
    db.session.add(BiometricAuditEvent(user_id=enrollment.user_id, method="face", event_type=event_type, success=True))
    db.session.commit()
    return jsonify({"status": decision}), 200


@biometric_bp.route("/admin/devices", methods=["GET", "POST"])
def hr_devices():
    _require_hr()
    if request.method == "GET":
        devices = AttendanceDevice.query.order_by(AttendanceDevice.created_at.desc()).all()
        return jsonify({"devices": [{"id": item.id, "device_identifier": item.device_identifier,
                                     "name": item.name, "active": item.active,
                                     "created_at": item.created_at.isoformat() + "Z",
                                     "last_seen_at": item.last_seen_at.isoformat() + "Z" if item.last_seen_at else None}
                                    for item in devices]})
    payload = request.get_json(silent=True) or {}
    identifier = str(payload.get("device_identifier", "")).strip()
    name = str(payload.get("name", "")).strip()
    if not identifier or len(identifier) > 120 or not name or len(name) > 120:
        return jsonify({"error": "Provide a device identifier and name, each under 120 characters."}), 400
    if AttendanceDevice.query.filter_by(device_identifier=identifier).first():
        return jsonify({"error": "That device identifier is already registered."}), 409
    token = secrets.token_urlsafe(32)
    device = AttendanceDevice(device_identifier=identifier, name=name,
                              secret_hash=hashlib.sha256(token.encode("utf-8")).hexdigest(),
                              created_by=g.biometric_user.id)
    db.session.add(device)
    db.session.add(BiometricAuditEvent(user_id=g.biometric_user.id, method="punch_machine", event_type="device_registered", success=True))
    db.session.commit()
    return jsonify({"device": {"id": device.id, "device_identifier": identifier, "name": name, "active": True}, "device_token": token}), 201


@biometric_bp.patch("/admin/devices/<int:device_id>")
def hr_update_device(device_id):
    _require_hr()
    device = db.session.get(AttendanceDevice, device_id)
    if device is None:
        return jsonify({"error": "Device was not found."}), 404
    payload = request.get_json(silent=True) or {}
    if "active" not in payload or not isinstance(payload["active"], bool):
        return jsonify({"error": "Provide active as a boolean."}), 400
    device.active = payload["active"]
    db.session.commit()
    return jsonify({"id": device.id, "active": device.active}), 200


@biometric_bp.get("/admin/device-sync-logs")
def hr_device_sync_logs():
    _require_hr()
    rows = PunchDeviceSyncLog.query.order_by(PunchDeviceSyncLog.received_at.desc()).limit(100).all()
    return jsonify({"logs": [{"device_id": row.device_id, "event_id": row.external_event_id,
                              "accepted": row.accepted, "reason_code": row.reason_code,
                              "received_at": row.received_at.isoformat() + "Z"}
                             for row in rows]})


def _device_from_request():
    auth = request.headers.get("Authorization", "")
    if not auth.startswith("Bearer "):
        return None
    token = auth[7:].strip()
    if not token:
        return None
    digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
    devices = AttendanceDevice.query.filter_by(active=True).all()
    for item in devices:
        if hmac.compare_digest(item.secret_hash, digest):
            return item
    return None


def _device_event(expected_action):
    device = _device_from_request()
    if device is None:
        return jsonify({"error": "Device authentication failed."}), 401
    if db.engine.dialect.name != "sqlite":
        device = AttendanceDevice.query.filter_by(id=device.id, active=True).with_for_update().first()
        if device is None:
            return jsonify({"error": "Device authentication failed."}), 401
    payload = request.get_json(silent=True) or {}
    event_id = str(payload.get("event_id", "")).strip()
    employee_id = str(payload.get("employee_id", "")).strip()
    raw_timestamp = payload.get("timestamp")
    if not event_id or len(event_id) > 120 or not employee_id or len(employee_id) > 20 or not raw_timestamp:
        db.session.add(PunchDeviceSyncLog(device_id=device.id, external_event_id=event_id or None, accepted=False, reason_code="invalid_payload"))
        db.session.commit()
        return jsonify({"error": "event_id, employee_id and ISO timestamp are required."}), 400
    try:
        device_time = datetime.fromisoformat(str(raw_timestamp).replace("Z", "+00:00"))
        if device_time.tzinfo is None:
            raise ValueError
        device_time = device_time.astimezone(timezone.utc)
    except ValueError:
        db.session.add(PunchDeviceSyncLog(device_id=device.id, external_event_id=event_id, accepted=False, reason_code="invalid_timestamp"))
        db.session.commit()
        return jsonify({"error": "timestamp must be an ISO-8601 value with a timezone."}), 400
    now = _now_utc()
    if abs((now - device_time).total_seconds()) > current_app.config.get("PUNCH_DEVICE_CLOCK_SKEW_SECONDS", 300):
        db.session.add(PunchDeviceSyncLog(device_id=device.id, external_event_id=event_id, accepted=False, reason_code="stale_timestamp"))
        db.session.commit()
        return jsonify({"error": "Device timestamp is outside the permitted 5-minute window."}), 400
    if PunchDeviceEvent.query.filter_by(device_id=device.id, event_id=event_id).first():
        db.session.add(PunchDeviceSyncLog(device_id=device.id, external_event_id=event_id, accepted=False, reason_code="duplicate_event"))
        db.session.commit()
        return jsonify({"error": "This device event was already processed."}), 409
    user = User.query.filter_by(employee_id=employee_id, is_active=True, approval_status="approved").first()
    if user is None or user.role not in SELF_ROLES:
        db.session.add(PunchDeviceSyncLog(device_id=device.id, external_event_id=event_id, accepted=False, reason_code="employee_not_found"))
        db.session.add(PunchDeviceEvent(device_id=device.id, user_id=None, event_id=event_id, event_type=expected_action,
                                        device_timestamp=_db_time(device_time), accepted=False, reason_code="employee_not_found"))
        db.session.commit()
        return jsonify({"error": "Active employee ID was not found."}), 404
    open_record = _current_open_for_id(user.id)
    if (expected_action == "punch_in" and open_record) or (expected_action == "punch_out" and not open_record):
        db.session.add(PunchDeviceSyncLog(device_id=device.id, external_event_id=event_id, accepted=False, reason_code="invalid_transition"))
        db.session.add(PunchDeviceEvent(device_id=device.id, user_id=user.id, event_id=event_id, event_type=expected_action,
                                        device_timestamp=_db_time(device_time), accepted=False, reason_code="invalid_transition"))
        db.session.commit()
        return jsonify({"error": "Device punch direction does not match the attendance state."}), 409
    method = "punch_machine"
    record, action, error = record_punch_for_user(user, method, True, "check_in" if expected_action == "punch_in" else "check_out")
    if error:
        db.session.add(PunchDeviceSyncLog(device_id=device.id, external_event_id=event_id, accepted=False, reason_code="invalid_transition"))
        db.session.add(PunchDeviceEvent(device_id=device.id, user_id=user.id, event_id=event_id, event_type=expected_action,
                                        device_timestamp=_db_time(device_time), accepted=False, reason_code="invalid_transition"))
        db.session.commit()
        return jsonify({"error": error}), 409
    device.last_seen_at = _db_time(now)
    db.session.add(PunchDeviceEvent(device_id=device.id, user_id=user.id, event_id=event_id, event_type=expected_action,
                                    device_timestamp=_db_time(device_time), accepted=True))
    db.session.add(PunchDeviceSyncLog(device_id=device.id, external_event_id=event_id, accepted=True, reason_code="accepted"))
    db.session.commit()
    recorded_at = record.check_in_at if action == "check_in" else record.check_out_at
    return jsonify({"accepted": True, "action": action, "recorded_at": recorded_at.isoformat() + "Z"}), 200


def _current_open_for_id(user_id):
    from modules.attendance.models import AttendanceRecord
    return AttendanceRecord.query.filter_by(user_id=user_id, check_out_at=None).first()


@device_bp.post("/punch-in")
def device_punch_in():
    return _device_event("punch_in")


@device_bp.post("/punch-out")
def device_punch_out():
    return _device_event("punch_out")