# Incident Investigation Notes — INC-2026-1222

## Investigation Log

[2026-12-22T09:45:00Z] Author: Lukas Weber | Root Cause & SLA Note: CloudVendorX confirmed an unscheduled physical host hardware fault in eu-central-1a triggered automatic Redis shard-02 failover to eu-central-1b. Zero customer misconfiguration, no scheduled maintenance, and no force majeure event occurred. Brief session cache misses caused ~3,200 user re-logins over 20 minutes (15m qualifying >=5% errors + 5m degraded), remaining within the 99.95% monthly SLA budget. Action items: (1) Tune client Redis reconnect backoff from 5s to 1s; (2) Track cumulative December downtime in case a second eu-central-1 Redis outage pushes monthly total over 22.3 minutes.
