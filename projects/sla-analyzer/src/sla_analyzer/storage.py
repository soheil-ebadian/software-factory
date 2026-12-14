"""Hive-style partitioned analytical lakehouse & SQLite warehouse (Step 2).

Implements the `IncidentRepository` interface backed by:
  1. Hive-style partitioned JSONL files on disk:
     `<lakehouse_dir>/normalized_events/year=YYYY/month=MM/source=<src>/incident_id=<id>/part-000.jsonl`
  2. A relational/analytical SQLite warehouse (`<lakehouse_dir>/sla_warehouse.db`)
     mirroring `docs/DATA_MODEL.md` with partition columns (`event_year`, `event_month`)
     and a `v_monthly_sla_rollup` analytical SQL view.

Because all callers talk only to `IncidentRepository`, swapping this local backend
for DuckDB, PostgreSQL (Cloud SQL via Crossplane), or Apache Hive/Trino requires
implementing only one new adapter class with zero changes to business logic.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Protocol, Tuple

from sla_analyzer.ingestion import IngestionResult, ingest_incident_directory
from sla_analyzer.models import (
    Audience,
    CreditTier,
    IncidentViewpoint,
    NormalizedEvent,
    RawArtifact,
    SLAContract,
    SourceType,
    TrustTier,
    parse_utc,
)
from sla_analyzer.sla_engine import load_sla_contract


class IncidentRepository(Protocol):
    """Backend-agnostic storage contract (SQLite/Hive locally -> Postgres/Trino in prod)."""

    def ingest_and_store_incident(self, incident_dir: Path) -> Dict[str, Any]: ...
    def list_incidents(
        self, year: Optional[int] = None, month: Optional[int] = None, vendor: Optional[str] = None
    ) -> List[Dict[str, Any]]: ...
    def load_incident_for_analysis(self, incident_id: str) -> Tuple[IngestionResult, SLAContract]: ...
    def query_events(
        self,
        incident_id: str,
        source: Optional[str] = None,
        trust_tier: Optional[int] = None,
    ) -> List[NormalizedEvent]: ...
    def save_analysis_result(
        self, viewpoint: IncidentViewpoint, rendered_reports: Dict[Audience, str]
    ) -> None: ...
    def get_latest_evaluation(self, incident_id: str) -> Optional[Dict[str, Any]]: ...
    def get_viewpoint_report(self, incident_id: str, audience: Audience) -> Optional[str]: ...
    def monthly_sla_summary(self, year: int, month: int) -> List[Dict[str, Any]]: ...


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS sla_contracts (
    sla_contract_id TEXT PRIMARY KEY,
    vendor_name TEXT NOT NULL,
    service_name TEXT NOT NULL,
    monthly_uptime_target REAL NOT NULL,
    downtime_unit_minutes INTEGER NOT NULL,
    error_rate_threshold REAL NOT NULL,
    claim_window_days INTEGER NOT NULL,
    exclusions_json TEXT NOT NULL,
    credit_tiers_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS incidents (
    incident_id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    vendor_name TEXT NOT NULL,
    service_name TEXT NOT NULL,
    region TEXT NOT NULL,
    sla_contract_id TEXT NOT NULL,
    event_year INTEGER NOT NULL,
    event_month INTEGER NOT NULL,
    manifest_json TEXT NOT NULL,
    warnings_json TEXT NOT NULL,
    loaded_at_utc TEXT NOT NULL,
    FOREIGN KEY (sla_contract_id) REFERENCES sla_contracts(sla_contract_id)
);

CREATE TABLE IF NOT EXISTS raw_artifacts (
    artifact_id TEXT PRIMARY KEY,
    incident_id TEXT NOT NULL,
    source_type TEXT NOT NULL,
    storage_uri TEXT NOT NULL,
    sha256_hash TEXT NOT NULL,
    ingested_at_utc TEXT NOT NULL,
    source_metadata_json TEXT NOT NULL,
    FOREIGN KEY (incident_id) REFERENCES incidents(incident_id)
);

CREATE TABLE IF NOT EXISTS normalized_events (
    incident_id TEXT NOT NULL,
    event_id TEXT NOT NULL,
    artifact_id TEXT NOT NULL,
    source_type TEXT NOT NULL,
    trust_tier INTEGER NOT NULL,
    timestamp_utc TEXT NOT NULL,
    event_year INTEGER NOT NULL,
    event_month INTEGER NOT NULL,
    author TEXT NOT NULL,
    content TEXT NOT NULL,
    metrics_payload_json TEXT NOT NULL,
    permalink TEXT,
    PRIMARY KEY (incident_id, event_id),
    FOREIGN KEY (incident_id) REFERENCES incidents(incident_id)
);

CREATE INDEX IF NOT EXISTS idx_events_partition
    ON normalized_events(event_year, event_month, source_type, incident_id);

CREATE TABLE IF NOT EXISTS sla_evaluations (
    incident_id TEXT PRIMARY KEY,
    sla_contract_id TEXT NOT NULL,
    billing_month_minutes INTEGER NOT NULL,
    total_impact_minutes INTEGER NOT NULL,
    qualifying_downtime_minutes INTEGER NOT NULL,
    degraded_non_qualifying_minutes INTEGER NOT NULL,
    achieved_uptime_pct REAL NOT NULL,
    sla_breached INTEGER NOT NULL,
    exclusions_blocking INTEGER NOT NULL,
    credit_pct_eligible REAL NOT NULL,
    claim_deadline_utc TEXT NOT NULL,
    requires_human_review INTEGER NOT NULL,
    review_reasons_json TEXT NOT NULL,
    evaluated_at_utc TEXT NOT NULL,
    FOREIGN KEY (incident_id) REFERENCES incidents(incident_id)
);

CREATE TABLE IF NOT EXISTS exclusion_checks (
    incident_id TEXT NOT NULL,
    exclusion_clause TEXT NOT NULL,
    verdict TEXT NOT NULL,
    rationale TEXT NOT NULL,
    cited_event_ids_json TEXT NOT NULL,
    confidence REAL NOT NULL,
    PRIMARY KEY (incident_id, exclusion_clause),
    FOREIGN KEY (incident_id) REFERENCES incidents(incident_id)
);

CREATE TABLE IF NOT EXISTS viewpoint_reports (
    incident_id TEXT NOT NULL,
    audience TEXT NOT NULL,
    markdown_body TEXT NOT NULL,
    generated_at_utc TEXT NOT NULL,
    PRIMARY KEY (incident_id, audience),
    FOREIGN KEY (incident_id) REFERENCES incidents(incident_id)
);

CREATE VIEW IF NOT EXISTS v_monthly_sla_rollup AS
SELECT
    i.event_year,
    i.event_month,
    i.vendor_name,
    i.service_name,
    i.region,
    COUNT(i.incident_id) AS incident_count,
    COALESCE(SUM(e.qualifying_downtime_minutes), 0) AS total_qualifying_minutes,
    COALESCE(SUM(e.total_impact_minutes), 0) AS total_impact_minutes,
    MAX(COALESCE(e.sla_breached, 0)) AS any_sla_breached,
    MAX(COALESCE(e.credit_pct_eligible, 0.0)) AS max_credit_pct_eligible
FROM incidents i
LEFT JOIN sla_evaluations e ON i.incident_id = e.incident_id
GROUP BY i.event_year, i.event_month, i.vendor_name, i.service_name, i.region;
"""


class HiveSQLiteRepository:
    """Local Hive-partitioned lakehouse + SQLite analytical warehouse."""

    def __init__(self, lakehouse_dir: Path) -> None:
        self.lakehouse_dir = lakehouse_dir
        self.lakehouse_dir.mkdir(parents=True, exist_ok=True)
        self.db_path = self.lakehouse_dir / "sla_warehouse.db"
        self.partitions_root = self.lakehouse_dir / "normalized_events"
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(SCHEMA_SQL)

    def _write_hive_partitions(self, incident_id: str, events: List[NormalizedEvent]) -> List[Path]:
        """Write normalized events to Hive-style partition folders:
        year=YYYY/month=MM/source=<src>/incident_id=<id>/part-000.jsonl
        """
        grouped: Dict[Tuple[int, int, str], List[NormalizedEvent]] = {}
        for ev in events:
            key = (ev.timestamp_utc.year, ev.timestamp_utc.month, ev.source_type.value)
            grouped.setdefault(key, []).append(ev)

        written_files: List[Path] = []
        for (year, month, source), bucket_events in sorted(grouped.items()):
            part_dir = (
                self.partitions_root
                / f"year={year:04d}"
                / f"month={month:02d}"
                / f"source={source}"
                / f"incident_id={incident_id}"
            )
            part_dir.mkdir(parents=True, exist_ok=True)
            part_file = part_dir / "part-000.jsonl"

            lines = [
                json.dumps(
                    {
                        "incident_id": ev.incident_id,
                        "event_id": ev.event_id,
                        "artifact_id": ev.artifact_id,
                        "source_type": ev.source_type.value,
                        "trust_tier": ev.trust_tier.value,
                        "timestamp_utc": ev.timestamp_utc.isoformat(),
                        "author": ev.author,
                        "content": ev.content,
                        "metrics_payload": ev.metrics_payload,
                        "permalink": ev.permalink,
                    }
                )
                for ev in bucket_events
            ]
            part_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
            written_files.append(part_file)

        return written_files

    def ingest_and_store_incident(self, incident_dir: Path) -> Dict[str, Any]:
        """Idempotently load raw incident directory into Hive partitions + SQLite tables."""
        ingested = ingest_incident_directory(incident_dir)
        meta = ingested.incident_meta
        incident_id = meta["incident_id"]
        sla_file = meta.get("sla_contract_file", "sla_contract.json")
        contract = load_sla_contract(incident_dir / sla_file)

        anchor_ts = ingested.events[0].timestamp_utc
        event_year = anchor_ts.year
        event_month = anchor_ts.month
        now_iso = datetime.now(timezone.utc).isoformat()

        partition_files = self._write_hive_partitions(incident_id, ingested.events)

        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO sla_contracts (
                    sla_contract_id, vendor_name, service_name, monthly_uptime_target,
                    downtime_unit_minutes, error_rate_threshold, claim_window_days,
                    exclusions_json, credit_tiers_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    contract.sla_contract_id,
                    contract.vendor_name,
                    contract.service_name,
                    contract.monthly_uptime_target,
                    contract.downtime_unit_minutes,
                    contract.error_rate_threshold,
                    contract.claim_window_days,
                    json.dumps(contract.exclusions),
                    json.dumps(
                        [
                            {"max_uptime_pct": t.max_uptime_pct, "credit_pct": t.credit_pct}
                            for t in contract.credit_tiers
                        ]
                    ),
                ),
            )

            conn.execute(
                """
                INSERT OR REPLACE INTO incidents (
                    incident_id, title, vendor_name, service_name, region,
                    sla_contract_id, event_year, event_month, manifest_json,
                    warnings_json, loaded_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    incident_id,
                    meta.get("title", incident_id),
                    contract.vendor_name,
                    contract.service_name,
                    meta.get("region", "unknown"),
                    contract.sla_contract_id,
                    event_year,
                    event_month,
                    json.dumps(meta),
                    json.dumps(ingested.warnings),
                    now_iso,
                ),
            )

            # Idempotent refresh of artifacts & events for this incident
            conn.execute("DELETE FROM raw_artifacts WHERE incident_id = ?", (incident_id,))
            conn.execute("DELETE FROM normalized_events WHERE incident_id = ?", (incident_id,))

            for art in ingested.artifacts:
                conn.execute(
                    """
                    INSERT INTO raw_artifacts (
                        artifact_id, incident_id, source_type, storage_uri,
                        sha256_hash, ingested_at_utc, source_metadata_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        art.artifact_id,
                        art.incident_id,
                        art.source_type.value,
                        art.storage_uri,
                        art.sha256_hash,
                        art.ingested_at_utc.isoformat(),
                        json.dumps(art.source_metadata),
                    ),
                )

            for ev in ingested.events:
                conn.execute(
                    """
                    INSERT INTO normalized_events (
                        incident_id, event_id, artifact_id, source_type, trust_tier,
                        timestamp_utc, event_year, event_month, author, content,
                        metrics_payload_json, permalink
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        ev.incident_id,
                        ev.event_id,
                        ev.artifact_id,
                        ev.source_type.value,
                        ev.trust_tier.value,
                        ev.timestamp_utc.isoformat(),
                        ev.timestamp_utc.year,
                        ev.timestamp_utc.month,
                        ev.author,
                        ev.content,
                        json.dumps(ev.metrics_payload),
                        ev.permalink,
                    ),
                )

        return {
            "incident_id": incident_id,
            "artifacts_loaded": len(ingested.artifacts),
            "events_loaded": len(ingested.events),
            "partitions_written": len(partition_files),
            "partition_key": f"year={event_year:04d}/month={event_month:02d}",
        }

    def list_incidents(
        self,
        year: Optional[int] = None,
        month: Optional[int] = None,
        vendor: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        clauses: List[str] = []
        params: List[Any] = []
        if year is not None:
            clauses.append("i.event_year = ?")
            params.append(year)
        if month is not None:
            clauses.append("i.event_month = ?")
            params.append(month)
        if vendor is not None:
            clauses.append("i.vendor_name = ?")
            params.append(vendor)

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        query = f"""
            SELECT
                i.incident_id,
                i.title,
                i.vendor_name,
                i.service_name,
                i.region,
                i.event_year,
                i.event_month,
                (SELECT COUNT(*) FROM normalized_events ne WHERE ne.incident_id = i.incident_id) AS event_count,
                e.qualifying_downtime_minutes,
                e.achieved_uptime_pct,
                e.sla_breached,
                e.exclusions_blocking,
                e.credit_pct_eligible
            FROM incidents i
            LEFT JOIN sla_evaluations e ON i.incident_id = e.incident_id
            {where_sql}
            ORDER BY i.incident_id ASC
        """
        with self._connect() as conn:
            rows = conn.execute(query, params).fetchall()
        return [dict(r) for r in rows]

    def query_events(
        self,
        incident_id: str,
        source: Optional[str] = None,
        trust_tier: Optional[int] = None,
    ) -> List[NormalizedEvent]:
        clauses = ["incident_id = ?"]
        params: List[Any] = [incident_id]
        if source is not None:
            clauses.append("source_type = ?")
            params.append(source)
        if trust_tier is not None:
            clauses.append("trust_tier = ?")
            params.append(trust_tier)

        sql = f"""
            SELECT * FROM normalized_events
            WHERE {' AND '.join(clauses)}
            ORDER BY timestamp_utc ASC, trust_tier ASC, event_id ASC
        """
        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()

        return [
            NormalizedEvent(
                event_id=r["event_id"],
                artifact_id=r["artifact_id"],
                incident_id=r["incident_id"],
                source_type=SourceType(r["source_type"]),
                trust_tier=TrustTier(int(r["trust_tier"])),
                timestamp_utc=parse_utc(r["timestamp_utc"]),
                author=r["author"],
                content=r["content"],
                metrics_payload=json.loads(r["metrics_payload_json"]),
                permalink=r["permalink"],
            )
            for r in rows
        ]

    def load_incident_for_analysis(self, incident_id: str) -> Tuple[IngestionResult, SLAContract]:
        """Reconstruct IngestionResult + SLAContract directly from the warehouse."""
        with self._connect() as conn:
            inc_row = conn.execute(
                "SELECT * FROM incidents WHERE incident_id = ?", (incident_id,)
            ).fetchone()
            if inc_row is None:
                raise KeyError(f"Incident '{incident_id}' not found in warehouse {self.db_path}")

            sla_row = conn.execute(
                "SELECT * FROM sla_contracts WHERE sla_contract_id = ?",
                (inc_row["sla_contract_id"],),
            ).fetchone()
            art_rows = conn.execute(
                "SELECT * FROM raw_artifacts WHERE incident_id = ? ORDER BY source_type ASC",
                (incident_id,),
            ).fetchall()

        events = self.query_events(incident_id)
        artifacts = [
            RawArtifact(
                artifact_id=r["artifact_id"],
                incident_id=r["incident_id"],
                source_type=SourceType(r["source_type"]),
                storage_uri=r["storage_uri"],
                sha256_hash=r["sha256_hash"],
                ingested_at_utc=parse_utc(r["ingested_at_utc"]),
                source_metadata=json.loads(r["source_metadata_json"]),
            )
            for r in art_rows
        ]
        contract = SLAContract(
            sla_contract_id=sla_row["sla_contract_id"],
            vendor_name=sla_row["vendor_name"],
            service_name=sla_row["service_name"],
            monthly_uptime_target=float(sla_row["monthly_uptime_target"]),
            downtime_unit_minutes=int(sla_row["downtime_unit_minutes"]),
            error_rate_threshold=float(sla_row["error_rate_threshold"]),
            claim_window_days=int(sla_row["claim_window_days"]),
            exclusions=json.loads(sla_row["exclusions_json"]),
            credit_tiers=[
                CreditTier(max_uptime_pct=float(t["max_uptime_pct"]), credit_pct=float(t["credit_pct"]))
                for t in json.loads(sla_row["credit_tiers_json"])
            ],
        )

        ingested = IngestionResult(
            incident_meta=json.loads(inc_row["manifest_json"]),
            artifacts=artifacts,
            events=events,
            warnings=json.loads(inc_row["warnings_json"]),
        )
        return ingested, contract

    def save_analysis_result(
        self, viewpoint: IncidentViewpoint, rendered_reports: Dict[Audience, str]
    ) -> None:
        """Persist deterministic SLAEvaluation, verified ExclusionChecks & 3 reports."""
        ev = viewpoint.sla_evaluation
        now_iso = datetime.now(timezone.utc).isoformat()

        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO sla_evaluations (
                    incident_id, sla_contract_id, billing_month_minutes,
                    total_impact_minutes, qualifying_downtime_minutes,
                    degraded_non_qualifying_minutes, achieved_uptime_pct,
                    sla_breached, exclusions_blocking, credit_pct_eligible,
                    claim_deadline_utc, requires_human_review, review_reasons_json,
                    evaluated_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    viewpoint.incident_id,
                    ev.sla_contract_id,
                    ev.billing_month_minutes,
                    ev.total_impact_minutes,
                    ev.qualifying_downtime_minutes,
                    ev.degraded_non_qualifying_minutes,
                    ev.achieved_uptime_pct,
                    int(ev.sla_breached),
                    int(ev.exclusions_blocking),
                    ev.credit_pct_eligible,
                    ev.claim_deadline_utc.isoformat(),
                    int(viewpoint.requires_human_review),
                    json.dumps(viewpoint.review_reasons),
                    now_iso,
                ),
            )

            conn.execute(
                "DELETE FROM exclusion_checks WHERE incident_id = ?",
                (viewpoint.incident_id,),
            )
            for ex in viewpoint.exclusion_checks:
                conn.execute(
                    """
                    INSERT INTO exclusion_checks (
                        incident_id, exclusion_clause, verdict, rationale,
                        cited_event_ids_json, confidence
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        viewpoint.incident_id,
                        ex.exclusion_clause,
                        ex.verdict.value,
                        ex.rationale,
                        json.dumps(ex.cited_event_ids),
                        ex.confidence,
                    ),
                )

            for audience, md_body in rendered_reports.items():
                conn.execute(
                    """
                    INSERT OR REPLACE INTO viewpoint_reports (
                        incident_id, audience, markdown_body, generated_at_utc
                    ) VALUES (?, ?, ?, ?)
                    """,
                    (viewpoint.incident_id, audience.value, md_body, now_iso),
                )

    def get_latest_evaluation(self, incident_id: str) -> Optional[Dict[str, Any]]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM sla_evaluations WHERE incident_id = ?", (incident_id,)
            ).fetchone()
        if row is None:
            return None
        data = dict(row)
        data["sla_breached"] = bool(data["sla_breached"])
        data["exclusions_blocking"] = bool(data["exclusions_blocking"])
        data["requires_human_review"] = bool(data["requires_human_review"])
        data["review_reasons"] = json.loads(data.pop("review_reasons_json"))
        return data

    def get_viewpoint_report(self, incident_id: str, audience: Audience) -> Optional[str]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT markdown_body FROM viewpoint_reports WHERE incident_id = ? AND audience = ?",
                (incident_id, audience.value),
            ).fetchone()
        return row["markdown_body"] if row else None

    def monthly_sla_summary(self, year: int, month: int) -> List[Dict[str, Any]]:
        """Query the analytical v_monthly_sla_rollup SQL view for a billing month."""
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM v_monthly_sla_rollup
                WHERE event_year = ? AND event_month = ?
                ORDER BY vendor_name ASC, service_name ASC, region ASC
                """,
                (year, month),
            ).fetchall()
        return [dict(r) for r in rows]
