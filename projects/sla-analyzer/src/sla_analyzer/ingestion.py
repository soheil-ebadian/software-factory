"""Multi-source ingestion & normalization pipeline (ER-1).

Reads raw exported artifacts (Datadog, PagerDuty, Slack, Zoom WebVTT, Google Docs),
hashes each raw file for immutable provenance, normalizes all timestamps to UTC,
assigns explicit Trust Tiers, and returns a deterministically sorted event stream.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from sla_analyzer.models import (
    NormalizedEvent,
    RawArtifact,
    SourceType,
    TrustTier,
    parse_utc,
)

VTT_CUE_RE = re.compile(
    r"^(?P<start>\d{2}:\d{2}:\d{2}\.\d{3})\s*-->\s*(?P<end>\d{2}:\d{2}:\d{2}\.\d{3})"
)
GDOC_ENTRY_RE = re.compile(
    r"^\[(?P<ts>[^\]]+)\]\s*Author:\s*(?P<author>[^|]+?)\s*\|\s*(?P<content>.+)$"
)


@dataclass(frozen=True)
class IngestionResult:
    incident_meta: Dict[str, Any]
    artifacts: List[RawArtifact]
    events: List[NormalizedEvent]
    warnings: List[str] = field(default_factory=list)

    @property
    def event_index(self) -> Dict[str, NormalizedEvent]:
        return {event.event_id: event for event in self.events}


def compute_sha256(path: Path) -> str:
    """Compute SHA-256 hex digest of a raw artifact file for provenance audit."""
    hasher = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(8192), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def build_raw_artifact(
    path: Path,
    incident_id: str,
    source_type: SourceType,
    source_metadata: Optional[Dict[str, Any]] = None,
) -> RawArtifact:
    return RawArtifact(
        artifact_id=f"art-{incident_id.lower()}-{source_type.value}",
        incident_id=incident_id,
        source_type=source_type,
        storage_uri=str(path.resolve()),
        sha256_hash=compute_sha256(path),
        ingested_at_utc=datetime.now(timezone.utc),
        source_metadata=source_metadata or {},
    )


def _parse_vtt_offset(hms_ms: str) -> timedelta:
    hours, minutes, sec_ms = hms_ms.split(":")
    seconds, millis = sec_ms.split(".")
    return timedelta(
        hours=int(hours),
        minutes=int(minutes),
        seconds=int(seconds),
        milliseconds=int(millis),
    )


def parse_datadog(path: Path, incident_id: str, artifact_id: str) -> List[NormalizedEvent]:
    """Parse Datadog metric buckets and monitor alerts into Tier 1 events."""
    payload = json.loads(path.read_text(encoding="utf-8"))
    service = payload.get("service", "unknown-service")
    region = payload.get("region", "unknown-region")
    dashboard_url = payload.get("dashboard_url")

    events: List[NormalizedEvent] = []
    seq = 1

    for bucket in payload.get("buckets", []):
        start_utc = parse_utc(bucket["start_utc"])
        end_utc = parse_utc(bucket["end_utc"])
        duration_minutes = int((end_utc - start_utc).total_seconds() // 60)
        error_rate = float(bucket["error_rate"])
        p99_ms = int(bucket.get("p99_ms", 0))
        req_count = int(bucket.get("request_count", 0))

        events.append(
            NormalizedEvent(
                event_id=f"dd-{seq:03d}",
                artifact_id=artifact_id,
                incident_id=incident_id,
                source_type=SourceType.DATADOG,
                trust_tier=TrustTier.TELEMETRY,
                timestamp_utc=start_utc,
                author=f"datadog-metrics:{service}",
                content=(
                    f"Metric bucket {bucket['start_utc']}..{bucket['end_utc']} ({region}): "
                    f"error_rate={error_rate * 100:.2f}%, p99={p99_ms}ms, requests={req_count}."
                ),
                metrics_payload={
                    "event_kind": "metric_bucket",
                    "bucket_start_utc": start_utc.isoformat(),
                    "bucket_end_utc": end_utc.isoformat(),
                    "duration_minutes": duration_minutes,
                    "error_rate": error_rate,
                    "p99_ms": p99_ms,
                    "request_count": req_count,
                    "region": region,
                },
                permalink=dashboard_url,
            )
        )
        seq += 1

    for mon in payload.get("monitor_events", []):
        ts_utc = parse_utc(mon["timestamp_utc"])
        events.append(
            NormalizedEvent(
                event_id=f"dd-{seq:03d}",
                artifact_id=artifact_id,
                incident_id=incident_id,
                source_type=SourceType.DATADOG,
                trust_tier=TrustTier.TELEMETRY,
                timestamp_utc=ts_utc,
                author=f"datadog-monitor:{mon['monitor_name']}",
                content=f"[{mon['status']}] {mon['message']}",
                metrics_payload={
                    "event_kind": "monitor_alert",
                    "monitor_name": mon["monitor_name"],
                    "status": mon["status"],
                },
                permalink=dashboard_url,
            )
        )
        seq += 1

    return events


def parse_pagerduty(path: Path, incident_id: str, artifact_id: str) -> List[NormalizedEvent]:
    """Parse PagerDuty incident timeline into Tier 1 events."""
    payload = json.loads(path.read_text(encoding="utf-8"))
    pd_id = payload.get("pagerduty_incident_id", "unknown-pd")
    incident_url = payload.get("incident_url")

    events: List[NormalizedEvent] = []
    for idx, item in enumerate(payload.get("timeline", []), start=1):
        ts_utc = parse_utc(item["at"])
        event_type = item["type"]
        events.append(
            NormalizedEvent(
                event_id=f"pd-{idx:03d}",
                artifact_id=artifact_id,
                incident_id=incident_id,
                source_type=SourceType.PAGERDUTY,
                trust_tier=TrustTier.TELEMETRY,
                timestamp_utc=ts_utc,
                author=item["actor"],
                content=f"[PagerDuty {event_type.upper()}] {item['summary']}",
                metrics_payload={
                    "event_kind": f"pagerduty_{event_type}",
                    "pagerduty_incident_id": pd_id,
                },
                permalink=incident_url,
            )
        )
    return events


def parse_slack(path: Path, incident_id: str, artifact_id: str) -> List[NormalizedEvent]:
    """Parse Slack JSON export (Unix epoch ts strings) into Tier 3 events."""
    payload = json.loads(path.read_text(encoding="utf-8"))
    channel = payload.get("channel", "#unknown")

    events: List[NormalizedEvent] = []
    for idx, msg in enumerate(payload.get("messages", []), start=1):
        # Slack's fractional suffix (e.g. ".000100") is a per-channel sequence ID,
        # not sub-second clock precision; use the integer epoch second for UTC alignment.
        epoch_seconds = int(str(msg["ts"]).split(".")[0])
        ts_utc = datetime.fromtimestamp(epoch_seconds, tz=timezone.utc)
        events.append(
            NormalizedEvent(
                event_id=f"slack-{idx:03d}",
                artifact_id=artifact_id,
                incident_id=incident_id,
                source_type=SourceType.SLACK,
                trust_tier=TrustTier.CHATTER,
                timestamp_utc=ts_utc,
                author=msg["user"],
                content=msg["text"],
                metrics_payload={"channel": channel, "slack_ts": msg["ts"]},
                permalink=msg.get("permalink"),
            )
        )
    return events


def parse_zoom_vtt(
    path: Path,
    incident_id: str,
    artifact_id: str,
    meeting_start_utc: Optional[str],
    meeting_title: Optional[str] = None,
) -> List[NormalizedEvent]:
    """Parse WebVTT transcript cues and anchor relative offsets to UTC (ER-1)."""
    if not meeting_start_utc or not meeting_start_utc.strip():
        raise ValueError(
            "Zoom transcript ingestion requires 'meeting_start_utc' anchor in incident_manifest.json"
        )

    anchor_utc = parse_utc(meeting_start_utc)
    lines = path.read_text(encoding="utf-8").splitlines()

    events: List[NormalizedEvent] = []
    idx = 0
    seq = 1

    while idx < len(lines):
        line = lines[idx].strip()
        match = VTT_CUE_RE.match(line)
        if not match:
            idx += 1
            continue

        start_offset = _parse_vtt_offset(match.group("start"))
        end_offset = _parse_vtt_offset(match.group("end"))
        idx += 1

        utterance_lines: List[str] = []
        while idx < len(lines) and lines[idx].strip():
            utterance_lines.append(lines[idx].strip())
            idx += 1

        full_text = " ".join(utterance_lines).strip()
        if not full_text:
            continue

        if ":" in full_text:
            speaker, spoken_text = full_text.split(":", 1)
            author = speaker.strip()
            content = spoken_text.strip()
        else:
            author = "Unknown Speaker"
            content = full_text

        abs_utc = anchor_utc + start_offset
        events.append(
            NormalizedEvent(
                event_id=f"zoom-{seq:03d}",
                artifact_id=artifact_id,
                incident_id=incident_id,
                source_type=SourceType.ZOOM,
                trust_tier=TrustTier.CHATTER,
                timestamp_utc=abs_utc,
                author=author,
                content=content,
                metrics_payload={
                    "relative_start": match.group("start"),
                    "relative_end": match.group("end"),
                    "duration_seconds": int((end_offset - start_offset).total_seconds()),
                    "meeting_title": meeting_title or "Zoom Bridge",
                },
            )
        )
        seq += 1

    return events


def parse_gdoc(
    path: Path,
    incident_id: str,
    artifact_id: str,
    doc_url: Optional[str] = None,
) -> List[NormalizedEvent]:
    """Parse timestamped investigation entries from a Google Doc Markdown export."""
    events: List[NormalizedEvent] = []
    seq = 1

    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        match = GDOC_ENTRY_RE.match(line)
        if not match:
            continue

        ts_utc = parse_utc(match.group("ts"))
        events.append(
            NormalizedEvent(
                event_id=f"gdoc-{seq:03d}",
                artifact_id=artifact_id,
                incident_id=incident_id,
                source_type=SourceType.GDOC,
                trust_tier=TrustTier.DOCS,
                timestamp_utc=ts_utc,
                author=match.group("author").strip(),
                content=match.group("content").strip(),
                metrics_payload={"entry_index": seq},
                permalink=doc_url,
            )
        )
        seq += 1

    return events


def _sort_key(event: NormalizedEvent) -> Tuple[datetime, int, str]:
    return (event.timestamp_utc, event.trust_tier.value, event.event_id)


def ingest_incident_directory(incident_dir: Path) -> IngestionResult:
    """Ingest all configured sources in an incident directory into one UTC event log."""
    manifest_path = incident_dir / "incident_manifest.json"
    if not manifest_path.exists():
        raise FileNotFoundError(f"Missing incident_manifest.json in {incident_dir}")

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    incident_id = manifest["incident_id"]
    sources = manifest.get("sources", {})

    artifacts: List[RawArtifact] = []
    events: List[NormalizedEvent] = []
    warnings: List[str] = []

    # 1. Datadog (Required for deterministic SLA math)
    dd_cfg = sources.get("datadog")
    if not dd_cfg or not (incident_dir / dd_cfg["file"]).exists():
        raise FileNotFoundError(
            "Datadog telemetry artifact is required for deterministic SLA evaluation."
        )
    dd_path = incident_dir / dd_cfg["file"]
    dd_art = build_raw_artifact(dd_path, incident_id, SourceType.DATADOG)
    artifacts.append(dd_art)
    events.extend(parse_datadog(dd_path, incident_id, dd_art.artifact_id))

    # 2. Optional sources (Graceful partial-source support with warnings per ERD)
    optional_specs = [
        ("pagerduty", SourceType.PAGERDUTY),
        ("slack", SourceType.SLACK),
        ("zoom", SourceType.ZOOM),
        ("gdoc", SourceType.GDOC),
    ]

    for key, src_type in optional_specs:
        cfg = sources.get(key)
        if not cfg:
            warnings.append(f"Optional source '{key}' not listed in manifest; continuing with partial evidence.")
            continue
        file_path = incident_dir / cfg["file"]
        if not file_path.exists():
            warnings.append(f"Optional source '{key}' file '{cfg['file']}' not found; continuing with partial evidence.")
            continue

        artifact = build_raw_artifact(
            file_path,
            incident_id,
            src_type,
            source_metadata={k: v for k, v in cfg.items() if k != "file"},
        )
        artifacts.append(artifact)

        if src_type == SourceType.PAGERDUTY:
            events.extend(parse_pagerduty(file_path, incident_id, artifact.artifact_id))
        elif src_type == SourceType.SLACK:
            events.extend(parse_slack(file_path, incident_id, artifact.artifact_id))
        elif src_type == SourceType.ZOOM:
            events.extend(
                parse_zoom_vtt(
                    file_path,
                    incident_id,
                    artifact.artifact_id,
                    meeting_start_utc=cfg.get("meeting_start_utc"),
                    meeting_title=cfg.get("meeting_title"),
                )
            )
        elif src_type == SourceType.GDOC:
            events.extend(
                parse_gdoc(
                    file_path,
                    incident_id,
                    artifact.artifact_id,
                    doc_url=cfg.get("doc_url"),
                )
            )

    events.sort(key=_sort_key)
    return IngestionResult(
        incident_meta=manifest,
        artifacts=artifacts,
        events=events,
        warnings=warnings,
    )
