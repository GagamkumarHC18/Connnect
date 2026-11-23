# CONNECT Attendance

This module uses the existing CONNECT users, authentication, and attendance schema. Versioned migrations run during app startup and preserve existing records.

## Personal attendance

All endpoints require an active CONNECT login. State-changing requests use Flask-WTF CSRF protection. Employees and contract workers can access only their own records.

- `GET /api/attendance/me` returns today's record and up to 90 recent records.
- `POST /api/attendance/check-in`
- `POST /api/attendance/check-out`
- `GET /api/attendance/overtime/me?month=YYYY-MM` is contract-worker-only.

Break controls and break APIs are not available. Pre-existing `attendance_breaks` rows remain in the database and are not deleted.

## HR monitoring and contract-worker overtime

HR-only attendance tools provide company-wide attendance history, name/employee-ID search, date/month filtering, individual histories, and daily inferred absences for active employees without a record. CONNECT does not yet have work schedules, so absence is inferred only for a selected single date.

- `GET /api/attendance/admin/overview` provides organization-wide records and overtime.
- `GET /api/attendance/admin/settings` and CSRF-protected `POST` manage the standard daily hours.

The standard daily hours default to 8, can be configured by HR in quarter-hour increments, and persist in `attendance_settings`. Contract-worker overtime is calculated server-side from check-in to check-out. Regular time is capped at the configured daily standard; remaining time is overtime. Employees do not receive overtime data.

Timestamps are stored as naive UTC datetimes. `ATTENDANCE_TIMEZONE` controls the work date; `ATTENDANCE_SHIFT_START` and `ATTENDANCE_GRACE_MINUTES` determine late status. `ATTENDANCE_HALF_DAY_MINUTES` controls short-day status at check-out. An open shift can be checked out after midnight.
