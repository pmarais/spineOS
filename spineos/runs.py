"""Structured wet-lab run-log records, validation, and ledger anchoring."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from spineos.hashing import canonical_json, sha256_hex, utc_now_iso
from spineos.models import NotFoundError, PermissionDeniedError, Principal, RunOutcome, ValidationError
from spineos.storage.base import StorageBackend

ControlType = Literal["positive", "negative", "blank", "vehicle"]


class ProtocolRef(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    version: str
    sha256: str | None = None
    deviations: list[dict[str, Any]] = Field(default_factory=list)


class OperatorRef(BaseModel):
    model_config = ConfigDict(extra="forbid")

    actor_id: str
    role: str = "performed"


class TimingRef(BaseModel):
    model_config = ConfigDict(extra="forbid")

    performed_start: str | None = None
    performed_end: str | None = None
    recorded_at: str | None = None


class SampleRef(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sample_id: str
    description: str = ""
    source: str = ""
    storage_condition: str = ""


class ControlRef(BaseModel):
    model_config = ConfigDict(extra="forbid")

    control_id: str
    type: ControlType
    blinded: bool = False
    expected: str = ""
    observed: str = ""


class ReagentRef(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    supplier: str = ""
    catalog_no: str = ""
    lot: str
    expiry: str | None = None


class InstrumentRef(BaseModel):
    model_config = ConfigDict(extra="forbid")

    instrument_id: str
    model: str = ""
    firmware: str = ""
    calibration_date: str | None = None
    settings: dict[str, Any] = Field(default_factory=dict)


class RawFileRef(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sha256: str
    path: str = ""
    bytes: int | None = None
    mime: str = ""
    instrument_id: str | None = None
    acquired_at: str | None = None

    @field_validator("sha256")
    @classmethod
    def _hex64(cls, value: str) -> str:
        clean = value.strip().lower()
        if len(clean) != 64 or any(c not in "0123456789abcdef" for c in clean):
            raise ValueError("raw file sha256 must be 64 hex characters")
        return clean


class QCMetrics(BaseModel):
    model_config = ConfigDict(extra="allow")

    intra_assay_cv_pct: float | None = None
    pass_: bool | None = Field(default=None, alias="pass")
    criteria: str = ""


class ResultsRef(BaseModel):
    model_config = ConfigDict(extra="allow")

    summary_metrics: list[dict[str, Any]] = Field(default_factory=list)
    qc: QCMetrics | dict[str, Any] = Field(default_factory=dict)


class RunLogRecord(BaseModel):
    """Machine-readable run log aligned with ALCOA+ / wet-lab release needs."""

    model_config = ConfigDict(extra="forbid")

    schema_name: str = Field(default="spineos.run_log", alias="schema")
    schema_version: str = "1.0.0"
    run_id: str
    node_id: str
    supersedes_run_id: str | None = None
    correction_reason: str | None = None
    planned: bool = True
    outcome: RunOutcome
    outcome_reason: str | None = None
    protocol: ProtocolRef
    operators: list[OperatorRef]
    timing: TimingRef = Field(default_factory=TimingRef)
    samples: list[SampleRef] = Field(default_factory=list)
    controls: list[ControlRef]
    reagents: list[ReagentRef] = Field(default_factory=list)
    instruments: list[InstrumentRef] = Field(default_factory=list)
    conditions: dict[str, Any] = Field(default_factory=dict)
    raw_files: list[RawFileRef] = Field(default_factory=list)
    results: ResultsRef = Field(default_factory=ResultsRef)
    deviations: list[dict[str, Any]] = Field(default_factory=list)

    @model_validator(mode="after")
    def _science_rules(self) -> "RunLogRecord":
        if not self.run_id.strip() or not self.node_id.strip():
            raise ValueError("run_id and node_id are required")
        if not self.operators:
            raise ValueError("at least one operator is required")
        if not self.controls:
            raise ValueError("controls are required (include positive, negative, and/or blank)")
        types = {c.type for c in self.controls}
        if not types.intersection({"positive", "negative", "blank", "vehicle"}):
            raise ValueError("controls must include positive, negative, blank, or vehicle")
        if self.outcome in ("failed", "invalid") and not (self.outcome_reason or "").strip():
            raise ValueError("outcome_reason is required when outcome is failed or invalid")
        if self.supersedes_run_id and not (self.correction_reason or "").strip():
            raise ValueError("correction_reason is required when supersedes_run_id is set")
        return self


def record_sha256(record: dict[str, Any]) -> str:
    body = {k: v for k, v in record.items() if k != "integrity"}
    return sha256_hex(canonical_json(body))


class RunLogService:
    def __init__(self, storage: StorageBackend, blobs: Any | None = None):
        self.storage = storage
        self.blobs = blobs

    def put_run(self, engine: Any, principal: Principal, payload: dict[str, Any]) -> dict[str, Any]:
        if principal.role == "auditor":
            raise PermissionDeniedError("Auditor role is read-only")
        if principal.role == "agent":
            raise PermissionDeniedError("Agents cannot write authoritative run records; submit a proposal")
        try:
            parsed = RunLogRecord.model_validate(payload)
        except Exception as exc:
            raise ValidationError(f"Invalid run log: {exc}") from exc

        tenant_id = principal.tenant_id
        self.storage.init_tenant(tenant_id)
        node = self.storage.get_one(tenant_id, "nodes", {"node_id": parsed.node_id})
        if node is None:
            raise NotFoundError(f"Node {parsed.node_id!r} not found")
        engine.open_node(principal, node_id=parsed.node_id)

        existing = self.storage.get_one(tenant_id, "run_records", {"run_id": parsed.run_id})
        if existing is not None:
            raise ValidationError(
                f"Run {parsed.run_id!r} already exists; corrections must use a new run_id and supersedes_run_id",
                code="RUN_EXISTS",
            )
        if parsed.supersedes_run_id:
            prior = self.storage.get_one(
                tenant_id, "run_records", {"run_id": parsed.supersedes_run_id}
            )
            if prior is None:
                raise NotFoundError(f"supersedes_run_id {parsed.supersedes_run_id!r} not found")

        if self.blobs is not None:
            for raw in parsed.raw_files:
                if not self.blobs.exists(tenant_id, raw.sha256):
                    raise ValidationError(
                        f"Raw file {raw.sha256} is not in the content-addressed store",
                        code="RAW_FILE_MISSING",
                    )

        recorded_at = utc_now_iso()
        dumped = parsed.model_dump(by_alias=True)
        dumped["timing"] = {**(dumped.get("timing") or {}), "recorded_at": recorded_at}
        digest = record_sha256(dumped)
        dumped["integrity"] = {
            "record_sha256": digest,
            "recorded_at": recorded_at,
        }

        row = {
            "tenant_id": tenant_id,
            "run_id": parsed.run_id,
            "node_id": parsed.node_id,
            "record_json": canonical_json(dumped),
            "record_sha256": digest,
            "outcome": parsed.outcome,
            "supersedes_run_id": parsed.supersedes_run_id,
            "actor_id": principal.actor_id,
            "created_at": recorded_at,
        }
        if not self.storage.put(tenant_id, "run_records", row):
            raise ValidationError(f"Run {parsed.run_id!r} already exists", code="RUN_EXISTS")

        node_row = self.storage.get_one(tenant_id, "nodes", {"node_id": parsed.node_id})
        engine.commit(
            principal,
            node_id=parsed.node_id,
            expected_version=int(node_row["version"]),
            kind="step",
            summary=f"Run {parsed.run_id} logged with outcome {parsed.outcome}",
            patch={
                "last_run_id": parsed.run_id,
                "last_run_sha256": digest,
                "last_run_outcome": parsed.outcome,
                "next_action": node_row and __import__("json").loads(node_row["state_json"]).get(
                    "next_action"
                )
                or f"Review run {parsed.run_id}",
            },
            reason=parsed.correction_reason or "",
        )
        return dumped

    def get_run(self, principal: Principal, run_id: str) -> dict[str, Any]:
        import json

        row = self.storage.get_one(principal.tenant_id, "run_records", {"run_id": run_id})
        if row is None:
            raise NotFoundError(f"Run {run_id!r} not found")
        engine_open = True
        try:
            from spineos.engine import SpineEngine  # noqa: F401
        except Exception:
            engine_open = False
        record = json.loads(row["record_json"])
        return record

    def list_runs(self, principal: Principal, node_id: str | None = None) -> list[dict[str, Any]]:
        import json

        filters = {"node_id": node_id} if node_id else None
        rows = self.storage.query(
            principal.tenant_id,
            "run_records",
            filters=filters,
            order_by=[("created_at", "ASC")],
        )
        return [json.loads(r["record_json"]) for r in rows]
