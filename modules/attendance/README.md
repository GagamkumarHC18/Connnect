# CONNECT Attendance and biometric interfaces

This module uses CONNECT's existing sessions and attendance records. The Phase 3 schema migration adds method/verification fields and consent, encrypted face enrollment, audit, demo credential, device and synchronization tables. It preserves existing attendance/user rows and historical break rows.

## Attendance methods

- Manual fallback is HR-configurable and enabled by default to preserve current access.
- Face Attendance uses server-side OpenCV YuNet face detection and SFace 1:1 cosine matching. Users must record consent, enroll from their own account, and wait for HR approval. Browser frames are decoded in memory and not written to disk. Only an AES-GCM encrypted SFace embedding is stored.
- Fingerprint Attendance is a development simulation only. It checks a user-bound test code; it does not read fingerprints or prove biometric identity.
- Punch machines authenticate with a one-time-issued bearer token. No physical machine is connected by this project.

All automatic methods call `record_punch_for_user`, which uses the signed-in user (or an authenticated device's employee-ID mapping), server UTC time, current open record and daily uniqueness constraints. It records method and verification outcome. It punches in when no open record exists and punches out when one is open; a completed record cannot be punched again that day.

## Face configuration and limitations

Set `BIOMETRIC_ENCRYPTION_KEY` to URL-safe base64 for a random 32-byte key. Do not commit the key. The same key is required to decrypt stored templates; rotating it without a re-enrollment/migration plan makes existing templates unusable. `FACE_MATCH_MIN_COSINE` defaults to OpenCV Zoo's example threshold of `0.363`, which is not a CONNECT-specific accuracy result.

### GitHub Codespaces setup

This service uses the included YuNet and SFace ONNX files and the `opencv-contrib-python-headless` dependency already listed in the project `requirements.txt`; it does not need a separate face server. In a Codespaces terminal, install the project's dependencies with `python -m pip install -r requirements.txt`. Generate a private key with:

```sh
python -c "import base64,secrets; print(base64.urlsafe_b64encode(secrets.token_bytes(32)).decode())"
```

Add the generated value in GitHub under **Settings → Secrets and variables → Codespaces** as `BIOMETRIC_ENCRYPTION_KEY`, enable it for this repository, then stop and restart the Codespace. Do not add the key to the repository, `.env.example`, logs, or a committed `.env` file. For local Windows development, put the same setting in the ignored `.env` file and restart the app. Keep the key stable wherever the existing encrypted face templates are used.

The `/api/biometric/status` response now reports the safe reason face service setup is unavailable. Readiness checks validate the key and initialize both ONNX models, rather than only checking that their files exist. A missing key prevents registration and face attendance; it does not create an enrollment, approve a user, or weaken other attendance methods.

To confirm the Python dependency and model APIs in Codespaces:

```sh
python -c "import cv2; print(cv2.__version__, hasattr(cv2, 'FaceDetectorYN'), hasattr(cv2, 'FaceRecognizerSF'))"
```

Both API checks should print `True`. Then sign in as an employee or contract worker and verify that the biometric status endpoint reports `face_available: true` before using a compatible camera. HR review remains separate from account approval, and face punches still require the existing HR-approved enrollment and a fresh camera frame.

The implementation has no liveness detection or presentation-attack detection. A photograph, screen, or injected video may match. No demographic or operational false-match evaluation has been performed. Face matching must not be treated as sole high-assurance attendance proof until independently evaluated with the actual user base, devices, and applicable legal requirements. Camera access requires a supported browser and a secure HTTPS context (localhost is permitted by browsers for development).

## Fingerprint demo

The demo code is hashed with Werkzeug and bound to the current user ID. Verification is rate-limited and audited. The UI always displays `DEMO MODE — NOT REAL FINGERPRINT VERIFICATION`.

## Punch-machine integration contract

HR registers a unique device identifier and receives a 256-bit bearer token once; the database stores only its SHA-256 digest. A machine sends HTTPS JSON to `/api/punch-device/punch-in` or `/api/punch-device/punch-out` with `event_id`, CONNECT `employee_id`, and a timezone-aware ISO-8601 `timestamp`, plus `Authorization: Bearer <device-token>`. Events are rejected for inactive/unknown devices, invalid employee mappings, timestamps more than five minutes from server time, invalid transitions, or replayed device/event IDs. Attendance timestamps use CONNECT server time; device time is kept in the event record for audit. HR can disable devices and inspect sync logs. TLS termination and secure token provisioning are required when hardware is deployed.

## Access and audit

Employee and contract-worker APIs remain own-record only; employees receive no overtime. Contract-worker overtime is calculated server-side from check-in/out and the HR-configurable standard (default eight hours). HR-only endpoints cover company attendance, pending face-enrollment decisions, daily standards, and device management. Biometric audit events contain method, event type, success and safe reason codes; raw frames and embeddings are never logged.


## One-time enrollment and daily attendance

Company Employees and Contract Workers complete face setup from the authenticated `/biometric/setup` onboarding page after their CONNECT account is approved. Setup is not part of internal Settings or the daily attendance controls. A face template is encrypted and sent to HR once; after approval, each punch takes a new camera frame and compares it against the approved template. Repeated enrollment submissions are blocked while pending or approved. HR can revoke an approval; the stored template is erased and the person must submit a replacement for review.

The old typed fingerprint demo does not represent biometric identity and can no longer enroll or punch. HR can register a physical attendance device once in Attendance Management. Actual device fingerprint enrollment and sensor behavior depend on compatible hardware and vendor software; no device is connected in this environment. The registered device API authenticates the device token and expects the trusted hardware to perform its own user verification before sending an event.
