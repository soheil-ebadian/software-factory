# Incident Investigation Notes — INC-2026-1215

## Investigation Log

[2026-12-15T20:15:00Z] Author: Alex Rivera | Root Cause Confirmation: Confirmed root cause was internal customer misconfiguration in Terraform PR #4821 (merged 18:58 UTC), which changed the Kubernetes Ingress healthcheck path from `/healthz` to non-existent `/healthz-v2`. CloudVendorY Managed Load Balancer behaved strictly as configured by marking 404 targets unhealthy. No scheduled maintenance or force majeure event occurred.

[2026-12-15T20:30:00Z] Author: Elena Rostova | Impact & Action Items: ~42,000 failed API requests (~$60k delayed partner orders) over 60 minutes. Action items: (1) Add CI integration test validating Ingress healthcheck endpoints before Terraform apply; (2) Require staging canary soak before production LB config changes; (3) Close CloudVendorY ticket #CVY-5521 with no SLA claim filed.
