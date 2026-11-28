"""Integration & E2E tests verifying idempotency, concurrency, traces, and all 5 demo insights."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime

import httpx

from app.agents import create_llm_adapter
from app.config import Settings


async def test_api_idempotency_and_concurrent_burst(app_with_coordinator) -> None:
    app, coord = app_with_coordinator
    transport = httpx.ASGITransport(app=app)
    now_iso = datetime(2026, 11, 12, 12, 0, tzinfo=UTC).isoformat()

    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        payload = {
            "external_tx_id": "idem_tx_001",
            "amount_cents": 475,
            "currency": "USD",
            "merchant_raw": "SQ *BLUE BOTTLE COFFEE #0492",
            "occurred_at": now_iso,
        }
        r1 = await client.post("/api/v1/transactions", json=payload)
        r2 = await client.post("/api/v1/transactions", json=payload)
        assert r1.status_code == 202
        assert r2.status_code == 200
        assert r1.json()["tx_id"] == r2.json()["tx_id"]
        assert r2.json()["idempotent_replay"] is True

        # Concurrent 5-transaction burst
        burst = [
            client.post(
                "/api/v1/transactions",
                json={
                    "external_tx_id": f"burst_tx_{i}",
                    "amount_cents": 1000,
                    "currency": "USD",
                    "merchant_raw": "STARBUCKS #88",
                    "occurred_at": now_iso,
                },
            )
            for i in range(5)
        ]
        responses = await asyncio.gather(*burst)
        assert all(resp.status_code == 202 for resp in responses)

        await coord.wait_until_idle(timeout_sec=10.0)

        budgets = (await client.get("/api/v1/budgets")).json()
        food = next(b for b in budgets if b["category_slug"] == "food-dining")
        # 475 + 5*1000 = 5475 cents exactly
        assert food["spent_cents"] == 5475


async def test_e2e_all_five_differentiator_scenarios_and_trace_integrity(
    app_with_coordinator, test_settings: Settings
) -> None:
    app, coord = app_with_coordinator
    transport = httpx.ASGITransport(app=app)

    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        for scenario_id in (
            "food_burn_82_overrun_15",
            "transport_creep_43pct",
            "dormant_subscription_3mo",
            "behavioral_outlier",
        ):
            resp = await client.post(f"/api/v1/demo/scenarios/{scenario_id}/run")
            assert resp.status_code == 202

        await coord.wait_until_idle(timeout_sec=15.0)

        recs = (await client.get("/api/v1/recommendations")).json()
        combined_summaries = " ".join(r["summary_message"].lower() for r in recs)
        assert "82%" in combined_summaries and "12 days remaining" in combined_summaries
        assert "15%" in combined_summaries
        assert "43%" in combined_summaries
        assert "3 months" in combined_summaries or "three months" in combined_summaries
        assert "differs significantly" in combined_summaries

        # Verify audit trail + SHA-256 trace export for latest run
        runs = (await client.get("/api/v1/audit/runs")).json()
        assert len(runs) >= 4
        run_id = runs[0]["id"]
        trace_resp = await client.get(f"/api/v1/audit/runs/{run_id}/export")
        assert trace_resp.status_code == 200
        trace_json = trace_resp.json()
        assert trace_json["integrity"]["trace_sha256"].startswith("sha256:")
        assert len(trace_json["steps"]) >= 6

        # Verify trace file written to disk
        trace_file = test_settings.traces_dir / f"{run_id}.json"
        assert trace_file.exists()
        disk_trace = json.loads(trace_file.read_text(encoding="utf-8"))
        assert disk_trace["run_id"] == run_id

        # Verify Live Monitor snapshot metrics
        mon = (await client.get("/api/v1/monitor/snapshot")).json()
        assert mon["aggregate_metrics"]["completed_runs"] >= 4
        assert mon["aggregate_metrics"]["success_rate_pct"] == 100.0


def test_llm_provider_adapter_portability() -> None:
    g = create_llm_adapter(Settings(llm_provider="gemini", gemini_api_key="AIzaFakeKeyForFactoryCheck12345"))
    o = create_llm_adapter(Settings(llm_provider="openai", openai_api_key="sk-FakeOpenAIKeyForCheck12345"))
    a = create_llm_adapter(Settings(llm_provider="anthropic", anthropic_api_key="sk-ant-FakeKeyCheck12345"))
    m = create_llm_adapter(Settings(llm_provider="mock"))
    assert g.provider_name == "gemini"
    assert o.provider_name == "openai"
    assert a.provider_name == "anthropic"
    assert m.provider_name == "mock"


async def test_frontend_and_governance_api_surface(app_with_coordinator) -> None:
    app, coord = app_with_coordinator
    transport = httpx.ASGITransport(app=app)

    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        index_resp = await client.get("/")
        assert index_resp.status_code == 200
        assert "LedgerMind AI" in index_resp.text
        assert (await client.get("/static/app.js")).status_code == 200
        assert (await client.get("/static/styles.css")).status_code == 200

        health = await client.get("/health")
        assert health.status_code == 200
        assert health.json()["database_ok"] is True

        run_resp = await client.post("/api/v1/demo/scenarios/food_burn_82_overrun_15/run")
        assert run_resp.status_code == 202
        await coord.wait_until_idle(timeout_sec=10.0)

        summary = await client.get("/api/v1/dashboard/summary")
        assert summary.status_code == 200
        assert len(summary.json()["budgets"]) >= 1
        assert len(summary.json()["recent_transactions"]) >= 1

        txs = (await client.get("/api/v1/transactions", params={"limit": 5, "offset": 0})).json()
        cats = (await client.get("/api/v1/categories")).json()
        target_cat = next(c for c in cats if c["slug"] == "shopping")
        override = await client.patch(
            f"/api/v1/transactions/{txs[0]['id']}/category",
            json={"category_id": target_cat["id"], "remember_merchant_mapping": True},
        )
        assert override.status_code == 200
        assert override.json()["category_id"] == target_cat["id"]

        insights = await client.get("/api/v1/insights")
        assert insights.status_code == 200
        assert "trends" in insights.json() and "forecasts" in insights.json()

        recs = (await client.get("/api/v1/recommendations")).json()
        assert len(recs) >= 1
        fb = await client.post(
            f"/api/v1/recommendations/{recs[0]['id']}/feedback",
            json={"feedback_status": "ACKNOWLEDGED"},
        )
        assert fb.status_code == 200
        assert fb.json()["user_feedback_status"] == "ACKNOWLEDGED"

        notifs = (await client.get("/api/v1/notifications")).json()
        if notifs:
            read_resp = await client.post(f"/api/v1/notifications/{notifs[0]['id']}/read")
            assert read_resp.status_code == 200
            assert read_resp.json()["is_read"] is True

        cfg = await client.put(
            "/api/v1/settings",
            json={"sensitivity_profile": "STRICT", "quiet_hours_enabled": False},
        )
        assert cfg.status_code == 200
        assert cfg.json()["sensitivity_profile"] == "STRICT"

        policies = await client.get("/api/v1/safety/policies")
        assert policies.status_code == 200
        assert len(policies.json()) >= 1
