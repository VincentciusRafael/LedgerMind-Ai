"""Tool 10: Audit Logger — append-only SQL audit persistence & SHA-256 JSON trace export."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.entities import AuditLog
from app.policies import redact_secrets
from app.repositories import AuditRepository, SystemEventRepository
from app.schemas.tools import AuditLoggerInput, AuditLoggerOutput


class AuditLoggerTool:
    name = "audit_logger"

    def __init__(
        self,
        session: AsyncSession,
        *,
        traces_dir: Path,
        enable_file_traces: bool = True,
        secret_values: list[str] | None = None,
    ) -> None:
        self.audit_repo = AuditRepository(session)
        self.event_repo = SystemEventRepository(session)
        self.traces_dir = traces_dir
        self.enable_file_traces = enable_file_traces
        self.secret_values = secret_values or []

    async def run(self, params: AuditLoggerInput) -> AuditLoggerOutput:
        existing = await self.audit_repo.list_for_run(params.run_id)
        existing_indices = {row.step_index for row in existing}

        entries: list[AuditLog] = []
        for step in params.step_records:
            if step.step_index in existing_indices:
                continue
            entries.append(
                AuditLog(
                    run_id=params.run_id,
                    agent_id=params.agent_id,
                    step_index=step.step_index,
                    trigger_event=step.trigger_event,
                    workflow_state=step.workflow_state,
                    reasoning_summary=redact_secrets(step.reasoning_summary, self.secret_values),
                    selected_tool=step.selected_tool,
                    policy_tier=step.policy_tier,
                    policy_decision=step.policy_decision,
                    tool_input_json=redact_secrets(step.tool_input_json, self.secret_values),
                    tool_output_json=redact_secrets(step.tool_output_json, self.secret_values),
                    execution_time_ms=step.execution_time_ms,
                    decision=step.decision,
                    confidence_score=step.confidence_score,
                    final_recommendation_id=step.final_recommendation_id or params.final_recommendation_id,
                    status=step.status,
                    created_at=step.timestamp,
                )
            )

        if entries:
            await self.audit_repo.append_batch(entries)

        trace_path_str: str | None = None
        if self.enable_file_traces and params.trace_payload:
            try:
                self.traces_dir.mkdir(parents=True, exist_ok=True)
                sanitized_trace = redact_secrets(params.trace_payload, self.secret_values)
                canonical_bytes = json.dumps(sanitized_trace, sort_keys=True, default=str).encode("utf-8")
                digest = hashlib.sha256(canonical_bytes).hexdigest()
                sanitized_trace["integrity"] = {"trace_sha256": f"sha256:{digest}"}
                trace_file = self.traces_dir / f"{params.run_id}.json"
                trace_file.write_text(json.dumps(sanitized_trace, indent=2, default=str), encoding="utf-8")
                trace_path_str = str(trace_file)
            except (OSError, TypeError, ValueError) as exc:
                await self.event_repo.append(
                    event_type="TRACE_FILE_WRITE_WARNING",
                    severity="WARNING",
                    source_component="audit_logger",
                    run_id=params.run_id,
                    message=f"Could not write trace file: {type(exc).__name__}",
                )

        return AuditLoggerOutput(
            audit_entry_ids=[e.id for e in entries],
            trace_file_path=trace_path_str,
            committed=True,
        )
