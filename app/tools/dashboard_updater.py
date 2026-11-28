"""Tool 11: Dashboard Updater — refreshes UI read-state and SSE monitoring stream."""

from __future__ import annotations

from datetime import UTC, datetime

from app.monitoring.collector import MonitorCollector
from app.schemas.tools import DashboardUpdaterInput, DashboardUpdaterOutput


class DashboardUpdaterTool:
    name = "dashboard_updater"

    def __init__(self, monitor: MonitorCollector) -> None:
        self.monitor = monitor

    async def run(self, params: DashboardUpdaterInput) -> DashboardUpdaterOutput:
        notified = await self.monitor.broadcast_event(
            {
                "event_type": "dashboard.updated",
                "run_id": str(params.run_id),
                "workflow_state": "Completed",
                "tool_name": self.name,
                "severity": "INFO",
                "risk_level": params.overall_risk_level.value,
                "message": params.latest_recommendation_title
                or f"Dashboard refreshed (risk={params.overall_risk_level.value}).",
            }
        )
        return DashboardUpdaterOutput(
            updated_at=datetime.now(UTC),
            sse_clients_notified=notified,
        )
