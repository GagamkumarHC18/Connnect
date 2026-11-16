# CONNECT project decisions

- HR approval is not required; verified users can access their role dashboard immediately.
- Contract workers and company employees can self-register.
- HR administrator accounts are provisioned through the Flask CLI, not open public registration.
- Role-based routes prevent one role from opening another role's dashboard.
- Passwords are hashed; development OTP is hashed in the database, expires after five minutes and is attempt-limited.
- Development OTP is printed to the server terminal. Do not use this OTP mechanism as real Aadhaar OTP.
- Never collect or store full Aadhaar numbers or real Aadhaar OTPs.
