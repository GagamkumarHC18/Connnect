# Account registration and approval

Company Employee and Contract Worker sign-ups are saved with `approval_status=pending`. Email verification and HR approval are both required before a new account can sign in. Approval decisions are restricted to HR Admin, protected by the application's CSRF middleware, and retained in `registration_approval_events`. Applicants can check their own status with their registration email and password. Decision messages are stored in CONNECT; email delivery uses the existing SMTP configuration when it is available.

Existing accounts keep their current data. The account migration adds nullable review details and gives existing rows the safe, backward-compatible `approved` state. It does not assign new Employee IDs or change attendance history.

## Company Employee IDs

CONNECT does not invent an Employee ID. A registrant may enter the ID given by the company; duplicate IDs are blocked by the existing unique database index. Until HR provides an authoritative company roster or a lookup service, the default `EMPLOYEE_ID_VALIDATION_MODE=manual` leaves identity confirmation to HR. Setting the mode to `company_records` requires an `EMPLOYEE_ID_VALIDATOR` callable to be supplied by the deployment; without it, registration fails closed.

Before configuring company-record checks, HR must provide:

- The authoritative source and owner of employee records.
- The exact fields used to look up people and how employee versus contract-worker records are distinguished.
- Whether a roster can be queried live or must be synchronized, and how often it changes.
- The handling rules for rehires, duplicate IDs, and people whose IDs are not yet assigned.

An Employee ID is only a lookup value. CONNECT still requires email verification and HR approval; the ID alone is not proof of identity.

## Personal settings

Settings pages use the existing signed-in account and role checks. Profile changes and password updates are CSRF protected. Login and logout timestamps, browser details, and network address are recorded for the account owner to review. These activity records contain personal information and should be retained only according to the organization's policy.

Mobile project source was not present in `CONNECT_NEW` when this increment was implemented. The web backend remains the source of truth; no separate mobile account database is created here.
