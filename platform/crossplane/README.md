# Crossplane Multi-Cloud Infrastructure APIs (`platform/crossplane/`)

**Status:** Scaffolded in Step 1 · Wired to Kubernetes & Cloud Providers in **Step 7**.

## Goal
Allow any project under `projects/<app>/` to provision managed cloud infrastructure on **GCP or AWS** using one cloud-agnostic Kubernetes YAML claim—without writing raw Terraform per app or handing cloud admin credentials to developers.

## Planned Reusable APIs (XRDs + Multi-Cloud Compositions)
1. **`AppDatabase` (`platform.factory.io/v1alpha1`)**
   - `cloud: gcp` → GCP Cloud SQL PostgreSQL (via `provider-gcp-sql` + GKE Workload Identity)
   - `cloud: aws` → AWS RDS PostgreSQL (via `provider-aws-rds` + IRSA / IAM)
   - Automatically writes connection credentials to K8s Secret `<app>-db-conn` in the project's namespace.
2. **`AppBucket` (`platform.factory.io/v1alpha1`)** *(for Hive-partitioned lakehouse storage in prod)*
   - `cloud: gcp` → Google Cloud Storage bucket
   - `cloud: aws` → Amazon S3 bucket

## Example Future Project Claim (`projects/sla-analyzer/k8s/database.yaml`)
```yaml
apiVersion: platform.factory.io/v1alpha1
kind: AppDatabase
metadata:
  name: sla-analyzer-db
  namespace: sla-analyzer
spec:
  cloud: gcp          # Switch to 'aws' to provision AWS RDS instead
  storageGB: 20
```
