# CONNECT project decisions and current boundaries

- Company Employee and Contract Worker public registration is allowed; public HR Admin registration is blocked.
- New Employee and Contract Worker requests require email verification and HR approval. Existing accounts are treated as approved by the additive account migration.
- HR Admin accounts are provisioned through the Flask CLI or existing trusted records.
- Employee IDs are supplied by the company. CONNECT does not generate them. Duplicate supplied IDs are rejected. Until a company roster or lookup service is supplied, HR must confirm IDs manually.
- Passwords are hashed. The current OTP is a development workflow: codes are logged in the Flask terminal and must not be used as production email verification or identity proof.
- Employee and Contract Worker sessions and APIs are role restricted; personal records are scoped to the signed-in account unless an HR route explicitly authorizes broader access.
- Attendance is stored in UTC and displayed using `ATTENDANCE_TIMEZONE`. Existing attendance currently supports one record per person/work date; break rows exist but break controls and net-time calculation are not yet implemented.
- Face attendance uses camera frames and encrypted SFace templates with explicit consent and HR approval. It has no liveness or presentation-attack detection and is not high-assurance biometric authentication.
- Fingerprint entry remains a demo code and does not read fingerprint hardware. No physical punch device is connected.
- Shifts, timesheets and payroll do not yet have executable modules. Salary rules, PF/ESI policy, company identifiers, assigned shifts, and staffing records must not be invented; they require HR-supplied policy and records.
- SQLite is the development/test database. MySQL has not been verified in this environment.
- No Flutter source or `pubspec.yaml` was found inside `CONNECT_NEW` or the Desktop project folders inspected. Android implementation and device testing need the existing Flutter project location.
- Production deployment requires secure secrets, HTTPS, real email delivery, an approved data-retention policy, configured biometric encryption keys, and review of applicable privacy and labour requirements.
