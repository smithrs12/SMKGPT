# smkGPT Security Overview
Effective date: November 13, 2025  
Contact: ryan@smkgpt.com

We take the security of our Service seriously and employ reasonable administrative, technical, and organizational measures designed to protect your data and the reliability of the platform.

## 1. Architecture and Data Segregation
- Logical tenant isolation at the application and data layers.  
- Environment separation for development, staging, and production where applicable.  
- Access controls follow the principle of least privilege.

## 2. Data Protection
- Transport security: TLS for data in transit where supported by clients and vendors.  
- Secrets: API keys and credentials stored as environment variables or secure secrets in platform key stores; never committed to source control.  
- Limited retention: Operational logs and telemetry retained only as needed for troubleshooting, security, and compliance.

## 3. Identity and Access Management
- Passwords are hashed using industry-standard algorithms.  
- Session controls include rotation and expiration.  
- Admin access protected by strong authentication and audit logging where available.

## 4. Application Security
- Input validation and structured logging reduce injection risk and support incident response.  
- Dependency management: regular updates and vulnerability scanning where supported by CI/CD or platform services.  
- Rate limiting and resource caps help mitigate abuse.

## 5. Vendor and Subprocessor Management
We rely on selected providers for hosting, networking, storage, payments, and brokerage connectivity. Vendors are chosen for reliability and security posture. Examples may include hosting platforms, managed databases/queues/caches, payment processors, analytics/error monitoring, and broker integrations. Vendor use may change over time to improve resilience.

## 6. Backup and Resilience
- Periodic backups of critical application state where applicable.  
- Rolling deploys and health checks to reduce downtime where supported by the hosting platform.  
- Disaster recovery objectives are best-effort and may vary by component.

## 7. Incident Response
- Monitoring and alerting for service health and error conditions.  
- Triage, containment, and remediation procedures for security events.  
- Post-incident review to address root causes.

## 8. Your Responsibilities
- Use strong, unique passwords and keep them confidential.  
- Protect your API keys and brokerage credentials; revoke them immediately if compromised.  
- Keep your devices and browsers patched and secured.  
- Review account activity regularly.

## 9. Vulnerability Reporting
If you believe you have discovered a vulnerability, please email ryan@smkgpt.com with details sufficient to reproduce the issue. We request that you do not publicly disclose issues until we confirm a fix or mitigation. We will acknowledge receipt and provide status updates where possible.

This document is a general overview and does not create contractual obligations or warranties. For terms governing liability and service commitments, see terms.md and privacy.md.
