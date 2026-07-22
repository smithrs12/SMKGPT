# Security Overview

**Last Updated:** 2025-12-12  
**Contact:** ryan@smkgpt.com

This Security Overview describes the measures we use to help protect your account and data. No system is perfectly secure, but we aim to follow industry-standard practices appropriate for a SaaS application.

---

## 1) Account security
- Passwords are stored using strong one-way hashing (we do not store plaintext passwords).
- Session tokens are used to maintain login sessions.
- We recommend using a unique password and keeping it confidential.

If password reset functionality is offered, it may use one-time codes or verification steps. You are responsible for maintaining access to your email address.

---

## 2) Data storage
The Service may store data such as:
- account identifiers (user ID, email),
- subscription status and legal consent flags,
- settings and preferences,
- watchlists and trading telemetry,
- logs and diagnostic events.

Sensitive payment data is handled by a third-party payment processor; we do not store full payment card details.

---

## 3) Trading integrations and credentials
If you connect a brokerage account through API keys or tokens:
- you are responsible for generating and securing those credentials,
- you should revoke credentials if you suspect compromise,
- and you should use least-privileged credentials where supported.

---

## 4) Encryption and transport security
- We use HTTPS/TLS where supported for communications between your browser and the Service.
- Third-party integrations typically also use TLS for API calls.

---

## 5) Access controls
- Access to internal infrastructure is restricted to authorized personnel and systems.
- We apply environment-based separation for development and production where feasible.
- Administrative actions may be logged.

---

## 6) Monitoring and logging
We may log:
- authentication events,
- operational errors,
- performance metrics,
- and trade-related events (as configured).

Logs are used for reliability, debugging, fraud prevention, and security investigations.

---

## 7) Incident response
If we become aware of a security incident that may affect your account or data, we may:
- investigate and contain the incident,
- reset or invalidate sessions,
- require credential resets,
- and notify affected users when appropriate and required by law.

---

## 8) Your role in keeping your account secure
You agree to:
- keep your password and any API keys private,
- use secure devices and networks,
- and promptly notify us of suspected unauthorized activity.

---

## 9) Contact
To report a security concern, contact: **ryan@smkgpt.com**
