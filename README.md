<<<<<<< HEAD
# CONNECT – Authentication Foundation

## Included in this increment
- Separate contract worker and company employee registration/login.
- HR administrator login; create HR accounts with `flask create-admin` (not public registration).
- Development OTP verification: OTP is printed to the Flask terminal, stored only as a hash in MySQL, expires after five minutes and has a five-attempt limit.
- No HR approval field or approval workflow. Successful verified registration allows immediate access.
- Role-specific dashboards and role-protected dashboard routes.
- Password hashing, session handling, logout and database health check.
- MySQL database configuration and initialization.

## Setup (Windows / VS Code)

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example .env
```

Edit `.env`: set a strong `SECRET_KEY` and your MySQL password in `DATABASE_URL`. `OTP_DEV_SHOW=true` is for local development only. Do not enable debug mode or development OTP display in production.

Run `database/schema.sql` in MySQL Workbench after replacing both `CHANGE_ME` values. Then:

```powershell
python -m flask --app app init-db
python -m flask --app app run --debug
```

Open `http://127.0.0.1:5000`, choose a portal, register, and retrieve the development OTP from the Flask terminal. HR account setup:

```powershell
python -m flask --app app create-admin
```

Check database: `http://127.0.0.1:5000/health/db`

Run tests: `pytest -q`

## Scope / limitations
Dashboards are functional role-specific landing pages, but attendance, shifts, leave, payroll, documents, notifications, reporting and audit-log actions are placeholders for later increments. OTP delivery is terminal-only; production email/SMS OTP requires a delivery provider. This is not a production-ready deployment.

## Security
Never collect or store full Aadhaar numbers or real Aadhaar OTPs. Authorized provider integration is required for Aadhaar/biometric authentication. Use HTTPS, CSRF protection, rate limiting, migrations, monitoring and secure secrets before production.
=======
# private-project
>>>>>>> 7249724b43f5827615cfb42c4fb542c52d03336d
