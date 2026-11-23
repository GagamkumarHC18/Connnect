# Workforce operations module

The workforce module adds shift patterns and assignments, HR overtime review, monthly timesheets, salary structures, configurable payroll policies, draft/approve/release payroll, employee payslips, audit events, in-app notifications, and an HR attendance CSV report.

## Setup

The app runs the additive, versioned `upgrade_workforce_schema` migration during startup. It creates only workforce tables and a migration marker; it does not rewrite user accounts or attendance records. Back up the database before deploying migrations.

## HR workflow

1. Add shift patterns and assign approved active employees or contract workers to dates and weekdays.
2. Review contract-worker overtime after attendance is completed.
3. Workers submit their month attendance as a timesheet; HR reviews and approves/rejects it.
4. Configure effective-dated PF/ESI rates, wage limits, and wage basis only after payroll/legal verification. Create effective-dated salary structures.
5. Generate a draft only when approved timesheets, salary coverage, and required rule inputs are present. Review, approve, then release payslips.

No statutory payroll rates or wage limits are prefilled. The calculation is a configurable payroll aid and has not received jurisdiction-specific legal or payroll validation. Payroll should be verified independently before use for payment.

## Access and constraints

Workforce routes derive the active person from the server session. HR-only pages/actions check the role on the server. Payslip downloads are restricted to HR and the payslip owner, and unreleased payslips cannot be downloaded. All state-changing forms use the app's CSRF protection. Workforce events create in-app notifications and audit entries.

Overtime review and payroll assume attendance is complete, and shift assignment currently prevents overlapping date assignments per person. This module does not implement leave management, payroll bank transfers, biometric liveness checks, or a separate mobile API/client.
