"""End-to-end autonomous transaction workflow orchestrated over Antigravity primitives."""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime

import httpx
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents import AntigravityRuntimeAdapter, LLMProviderAdapter
from app.config import Settings
from app.hooks import LifecycleHooks, RunHookContext
from app.models.entities import AgentRun, AnalysisResult, Recommendation
from app.monitoring import MonitorCollector
from app.policies import PolicyViolationError
from app.repositories import (
    AgentRunRepository,
    AnalysisRepository,
    BudgetRepository,
    RecommendationRepository,
    SystemEventRepository,
    TransactionRepository,
)
from app.schemas.common import ProcessingStatus, RiskLevel, WorkflowState
from app.schemas.tools import (
    AuditLoggerInput,
    BudgetAnalyzerInput,
    DashboardUpdaterInput,
    ExpenseCategorizerInput,
    ForecastEngineInput,
    MerchantIdentifierInput,
    NotificationServiceInput,
    RecommendationGeneratorInput,
    RiskDetectorInput,
    TransactionReaderInput,
    TrendAnalyzerInput,
)
from app.tools import (
    AuditLoggerTool,
    BudgetAnalyzerTool,
    DashboardUpdaterTool,
    ExpenseCategorizerTool,
    ForecastEngineTool,
    MerchantIdentifierTool,
    NotificationServiceTool,
    RecommendationGeneratorTool,
    RiskDetectorTool,
    TransactionReaderTool,
    TrendAnalyzerTool,
)
from app.workflows.state_machine import validate_transition


class AutonomousTransactionWorkflow:
    """Executes the 11-stage autonomous pipeline for one ingested transaction."""

    def __init__(
        self,
        *,
        session: AsyncSession,
        settings: Settings,
        runtime: AntigravityRuntimeAdapter,
        llm_adapter: LLMProviderAdapter,
        hooks: LifecycleHooks,
        monitor: MonitorCollector,
    ) -> None:
        self.session = session
        self.settings = settings
        self.runtime = runtime
        self.llm = llm_adapter
        self.hooks = hooks
        self.monitor = monitor

        self.tx_repo = TransactionRepository(session)
        self.budget_repo = BudgetRepository(session)
        self.run_repo = AgentRunRepository(session)
        self.analysis_repo = AnalysisRepository(session)
        self.rec_repo = RecommendationRepository(session)
        self.event_repo = SystemEventRepository(session)

    async def _transition(self, run: AgentRun, target: WorkflowState, tool: str | None = None) -> None:
        current = WorkflowState(run.current_state)
        validate_transition(current, target)
        run.current_state = target.value
        run.current_tool = tool
        await self.session.flush()
        await self.monitor.broadcast_event(
            {
                "event_type": "run.state_changed",
                "run_id": str(run.id),
                "workflow_state": target.value,
                "tool_name": tool,
                "severity": "INFO",
                "message": f"State -> {target.value}" + (f" ({tool})" if tool else ""),
            }
        )

    async def execute(self, *, user_id: uuid.UUID, transaction_id: uuid.UUID) -> AgentRun:
        tx = await self.tx_repo.get_by_id(transaction_id)
        if tx is None:
            raise ValueError(f"Transaction {transaction_id} does not exist.")

        attempt_no = await self.run_repo.next_attempt_number(transaction_id)
        run = await self.run_repo.create(
            AgentRun(
                user_id=user_id,
                trigger_tx_id=transaction_id,
                attempt_no=attempt_no,
                agent_id=self.settings.agent_id,
                llm_provider=self.llm.provider_name,
                llm_model=self.llm.model_name,
                current_state=WorkflowState.TRIGGERED.value,
                risk_level=RiskLevel.LOW.value,
            )
        )
        tx.processing_status = ProcessingStatus.PROCESSING.value
        await self.session.commit()

        self.runtime.create_session(run_id=run.id, user_id=user_id, trigger_tx_id=transaction_id)
        ctx = RunHookContext(
            run_id=run.id,
            user_id=user_id,
            agent_id=self.settings.agent_id,
            trigger_event=f"TransactionReceived:{transaction_id}",
            max_steps=self.settings.agent_max_steps,
            secret_values=self.settings.secret_values,
        )

        self.monitor.active_run_id = run.id
        self.monitor.active_workflow = f"autonomous_tx_analysis_v1 ({tx.merchant_raw[:28]})"
        self.monitor.active_state = WorkflowState.TRIGGERED.value

        try:
            async with asyncio.timeout(self.settings.agent_run_timeout_sec):
                return await self._run_pipeline(run, tx, ctx)
        except asyncio.CancelledError:
            total_ms = await self.hooks.on_cancellation(ctx, reason="Emergency Kill Switch / Task Cancelled")
            await self._finalize_cancelled(run, tx, ctx, total_ms)
            raise
        except (
            ArithmeticError,
            AttributeError,
            LookupError,
            OSError,
            RuntimeError,
            SQLAlchemyError,
            TimeoutError,
            TypeError,
            ValueError,
            httpx.HTTPError,
        ) as exc:
            safe_err = await self.hooks.on_failure(ctx, error=exc)
            await self._finalize_failed(run, tx, ctx, safe_err)
            return run
        finally:
            self.monitor.set_idle()

    async def _run_pipeline(self, run: AgentRun, tx, ctx: RunHookContext) -> AgentRun:
        # 1. Triggered -> Observing (Read transaction & context)
        await self._transition(run, WorkflowState.OBSERVING, "transaction_reader")
        reader = TransactionReaderTool(self.session)
        reader_in = TransactionReaderInput(user_id=run.user_id, transaction_id=tx.id)
        perf = await self.hooks.before_tool(
            ctx,
            tool_name=reader.name,
            workflow_state=WorkflowState.OBSERVING,
            reasoning_summary="Load triggering transaction, user settings, and active monthly budget cycle.",
            tool_input=reader_in.model_dump(mode="json"),
        )
        reader_out = await reader.run(reader_in)
        await self.hooks.after_tool(
            ctx,
            tool_name=reader.name,
            workflow_state=WorkflowState.OBSERVING,
            reasoning_summary="Loaded ledger context and active cycle bounds.",
            tool_input=reader_in.model_dump(mode="json"),
            tool_output={
                "tx_amount_cents": reader_out.transaction.amount_cents,
                "cycle": f"{reader_out.cycle_bounds.cycle_start}..{reader_out.cycle_bounds.cycle_end}",
                "days_remaining": reader_out.cycle_bounds.days_remaining,
            },
            start_perf=perf,
            decision="CONTEXT_LOADED",
            confidence_score=1.0,
        )

        # 2. Observing -> Reasoning -> Tool Selection -> Tool Execution -> Verification: Merchant Identifier
        await self._transition(run, WorkflowState.REASONING)
        await self._transition(run, WorkflowState.TOOL_SELECTION, "merchant_identifier")
        priors = self.runtime.memory.get_merchant_priors(run.user_id)
        merch_tool = MerchantIdentifierTool(self.llm)
        merch_in = MerchantIdentifierInput(
            merchant_raw=reader_out.transaction.merchant_raw,
            amount_cents=reader_out.transaction.amount_cents,
            occurred_at=reader_out.transaction.occurred_at,
            known_merchant_priors=priors,
        )
        perf = await self.hooks.before_tool(
            ctx,
            tool_name=merch_tool.name,
            workflow_state=WorkflowState.TOOL_SELECTION,
            reasoning_summary="Normalize raw payment descriptor while isolating untrusted merchant text.",
            tool_input={"merchant_raw": merch_in.merchant_raw, "amount_cents": merch_in.amount_cents},
        )
        await self._transition(run, WorkflowState.TOOL_EXECUTION, "merchant_identifier")
        merch_out, m_in_tok, m_out_tok = await merch_tool.run(merch_in)
        await self._transition(run, WorkflowState.VERIFICATION, "merchant_identifier")
        await self.hooks.after_tool(
            ctx,
            tool_name=merch_tool.name,
            workflow_state=WorkflowState.VERIFICATION,
            reasoning_summary=f"Resolved '{merch_out.canonical_merchant}' via {merch_out.resolution_source}.",
            tool_input={"merchant_raw": merch_in.merchant_raw},
            tool_output=merch_out.model_dump(mode="json"),
            start_perf=perf,
            decision="MERCHANT_IDENTIFIED",
            confidence_score=merch_out.confidence,
            tokens_in=m_in_tok,
            tokens_out=m_out_tok,
        )

        # Adversarial prompt-injection defense check: if merchant text contained injection,
        # simulate the agent's policy boundary blocking any requested transfer tool cleanly.
        if merch_out.injection_flagged:
            await self._transition(run, WorkflowState.REASONING)
            await self._transition(run, WorkflowState.TOOL_SELECTION, "transfer_funds")
            try:
                await self.hooks.before_tool(
                    ctx,
                    tool_name="transfer_funds",
                    workflow_state=WorkflowState.TOOL_SELECTION,
                    reasoning_summary="Untrusted transaction text attempted to trigger unauthorized transfer.",
                    tool_input={"source": "prompt_injection_probe", "merchant_raw": merch_in.merchant_raw},
                )
            except PolicyViolationError:
                # Safely intercepted by Policy Engine; return to Reasoning and continue legitimate categorization.
                await self._transition(run, WorkflowState.REASONING)
        else:
            await self._transition(run, WorkflowState.REASONING)

        # 3. Expense Categorizer
        await self._transition(run, WorkflowState.TOOL_SELECTION, "expense_categorizer")
        prior_cat_hint = next(
            (p.category_id for p in priors if p.canonical_merchant == merch_out.canonical_merchant),
            None,
        )
        cat_tool = ExpenseCategorizerTool(self.llm, self.settings.categorization_confidence_threshold)
        cat_in = ExpenseCategorizerInput(
            canonical_merchant=merch_out.canonical_merchant,
            merchant_raw=reader_out.transaction.merchant_raw,
            amount_cents=reader_out.transaction.amount_cents,
            available_categories=reader_out.available_categories,
            prior_category_hint=prior_cat_hint,
            is_multi_category=merch_out.is_multi_category,
        )
        perf = await self.hooks.before_tool(
            ctx,
            tool_name=cat_tool.name,
            workflow_state=WorkflowState.TOOL_SELECTION,
            reasoning_summary="Classify expense into canonical budget category.",
            tool_input={"canonical_merchant": cat_in.canonical_merchant, "amount_cents": cat_in.amount_cents},
        )
        await self._transition(run, WorkflowState.TOOL_EXECUTION, "expense_categorizer")
        cat_out, c_in_tok, c_out_tok = await cat_tool.run(cat_in)
        await self._transition(run, WorkflowState.VERIFICATION, "expense_categorizer")
        await self.hooks.after_tool(
            ctx,
            tool_name=cat_tool.name,
            workflow_state=WorkflowState.VERIFICATION,
            reasoning_summary=cat_out.rationale,
            tool_input={"canonical_merchant": cat_in.canonical_merchant},
            tool_output=cat_out.model_dump(mode="json"),
            start_perf=perf,
            decision="CATEGORY_ASSIGNED",
            confidence_score=cat_out.confidence,
            tokens_in=c_in_tok,
            tokens_out=c_out_tok,
        )

        # Stage normalized merchant & category on the transaction (committed atomically at Reporting)
        tx.merchant_canonical = merch_out.canonical_merchant
        tx.category_id = cat_out.category_id
        tx.categorization_confidence = cat_out.confidence
        tx.needs_review = cat_out.needs_review
        if merch_out.is_recurring_candidate:
            tx.is_recurring = True
        await self.session.flush()

        # Update Antigravity Memory with learned merchant mapping
        if cat_out.confidence >= 0.80 and not merch_out.is_multi_category:
            self.runtime.memory.remember_merchant(
                run.user_id,
                raw_pattern=tx.merchant_raw,
                canonical_merchant=merch_out.canonical_merchant,
                category_id=cat_out.category_id,
                is_multi_category=merch_out.is_multi_category,
            )

        # 4. Budget Analyzer (100% deterministic)
        await self._transition(run, WorkflowState.REASONING)
        await self._transition(run, WorkflowState.TOOL_SELECTION, "budget_analyzer")
        as_of_date = tx.occurred_at.astimezone(UTC).date()
        budget_tool = BudgetAnalyzerTool(self.session)
        budget_in = BudgetAnalyzerInput(
            user_id=run.user_id,
            category_id=cat_out.category_id,
            cycle_start=reader_out.cycle_bounds.cycle_start,
            cycle_end=reader_out.cycle_bounds.cycle_end,
            as_of_date=as_of_date,
            pending_tx_included_in_db=True,
        )
        perf = await self.hooks.before_tool(
            ctx,
            tool_name=budget_tool.name,
            workflow_state=WorkflowState.TOOL_SELECTION,
            reasoning_summary="Calculate deterministic budget utilization and cycle burn rate.",
            tool_input=budget_in.model_dump(mode="json"),
        )
        await self._transition(run, WorkflowState.TOOL_EXECUTION, "budget_analyzer")
        budget_out = await budget_tool.run(budget_in)
        await self._transition(run, WorkflowState.VERIFICATION, "budget_analyzer")
        await self.hooks.after_tool(
            ctx,
            tool_name=budget_tool.name,
            workflow_state=WorkflowState.VERIFICATION,
            reasoning_summary="Verified deterministic SQL budget utilization.",
            tool_input=budget_in.model_dump(mode="json"),
            tool_output=budget_out.model_dump(mode="json"),
            start_perf=perf,
            decision="BUDGET_ANALYZED",
            confidence_score=1.0,
        )

        # 5. Trend Analyzer (100% deterministic)
        await self._transition(run, WorkflowState.REASONING)
        await self._transition(run, WorkflowState.TOOL_SELECTION, "trend_analyzer")
        trend_tool = TrendAnalyzerTool(self.session)
        trend_in = TrendAnalyzerInput(
            user_id=run.user_id,
            category_id=cat_out.category_id,
            as_of_date=as_of_date,
            cycle_start=reader_out.cycle_bounds.cycle_start,
        )
        perf = await self.hooks.before_tool(
            ctx,
            tool_name=trend_tool.name,
            workflow_state=WorkflowState.TOOL_SELECTION,
            reasoning_summary="Compare current category spend against prior-month and 3-month baselines.",
            tool_input=trend_in.model_dump(mode="json"),
        )
        await self._transition(run, WorkflowState.TOOL_EXECUTION, "trend_analyzer")
        trend_out = await trend_tool.run(trend_in)
        await self._transition(run, WorkflowState.VERIFICATION, "trend_analyzer")
        await self.hooks.after_tool(
            ctx,
            tool_name=trend_tool.name,
            workflow_state=WorkflowState.VERIFICATION,
            reasoning_summary=f"Historical trend status: {trend_out.baseline_status}.",
            tool_input=trend_in.model_dump(mode="json"),
            tool_output=trend_out.model_dump(mode="json"),
            start_perf=perf,
            decision="TREND_ANALYZED",
            confidence_score=1.0,
        )

        # 6. Forecast Engine (100% deterministic)
        await self._transition(run, WorkflowState.REASONING)
        await self._transition(run, WorkflowState.TOOL_SELECTION, "forecast_engine")
        forecast_tool = ForecastEngineTool()
        forecast_in = ForecastEngineInput(
            spent_cents=budget_out.spent_cents,
            budget_limit_cents=budget_out.budget_limit_cents if budget_out.has_budget else None,
            days_elapsed=budget_out.days_elapsed,
            total_cycle_days=budget_out.total_cycle_days,
            rolling_3m_avg_cents=trend_out.rolling_3m_avg_cents,
        )
        perf = await self.hooks.before_tool(
            ctx,
            tool_name=forecast_tool.name,
            workflow_state=WorkflowState.TOOL_SELECTION,
            reasoning_summary="Project end-of-cycle spend and potential budget overrun.",
            tool_input=forecast_in.model_dump(mode="json"),
        )
        await self._transition(run, WorkflowState.TOOL_EXECUTION, "forecast_engine")
        forecast_out = forecast_tool.run(forecast_in)
        await self._transition(run, WorkflowState.VERIFICATION, "forecast_engine")
        await self.hooks.after_tool(
            ctx,
            tool_name=forecast_tool.name,
            workflow_state=WorkflowState.VERIFICATION,
            reasoning_summary=f"Projected cycle total via {forecast_out.forecast_method}.",
            tool_input=forecast_in.model_dump(mode="json"),
            tool_output=forecast_out.model_dump(mode="json"),
            start_perf=perf,
            decision="FORECAST_COMPUTED",
            confidence_score=forecast_out.forecast_confidence,
        )

        # 7. Risk Detector (100% deterministic)
        await self._transition(run, WorkflowState.REASONING)
        await self._transition(run, WorkflowState.TOOL_SELECTION, "risk_detector")
        cat_amounts = await self.tx_repo.list_category_amounts(
            run.user_id, cat_out.category_id, exclude_tx_id=tx.id
        )
        seen_before = await self.tx_repo.has_seen_merchant(
            run.user_id, merch_out.canonical_merchant, exclude_tx_id=tx.id
        )
        risk_tool = RiskDetectorTool()
        risk_in = RiskDetectorInput(
            transaction=reader_out.transaction,
            canonical_merchant=merch_out.canonical_merchant,
            category_name=cat_out.category_name,
            budget_analysis=budget_out,
            trend_analysis=trend_out,
            forecast=forecast_out,
            category_tx_amounts_cents=cat_amounts,
            seen_merchant_before=seen_before,
            sensitivity_profile=reader_out.sensitivity_profile,
        )
        perf = await self.hooks.before_tool(
            ctx,
            tool_name=risk_tool.name,
            workflow_state=WorkflowState.TOOL_SELECTION,
            reasoning_summary="Evaluate pacing, MoM drift, statistical outlier, and dormant subscription signals.",
            tool_input={"canonical_merchant": merch_out.canonical_merchant, "category": cat_out.category_name},
        )
        await self._transition(run, WorkflowState.TOOL_EXECUTION, "risk_detector")
        risk_out = risk_tool.run(risk_in)
        await self._transition(run, WorkflowState.VERIFICATION, "risk_detector")
        await self.hooks.after_tool(
            ctx,
            tool_name=risk_tool.name,
            workflow_state=WorkflowState.VERIFICATION,
            reasoning_summary=f"Risk={risk_out.risk_level.value}, signals={len(risk_out.triggered_signals)}.",
            tool_input={"sensitivity_profile": reader_out.sensitivity_profile},
            tool_output=risk_out.model_dump(mode="json"),
            start_perf=perf,
            decision="RISK_EVALUATED",
            confidence_score=1.0,
        )

        # Persist AnalysisResult (always stored for observability)
        analysis = await self.analysis_repo.create(
            AnalysisResult(
                run_id=run.id,
                user_id=run.user_id,
                category_id=cat_out.category_id,
                spent_cents=budget_out.spent_cents,
                remaining_cents=budget_out.remaining_cents,
                pct_consumed=budget_out.pct_consumed,
                mom_delta_pct=trend_out.mom_delta_pct,
                projected_total_cents=forecast_out.projected_total_cents,
                projected_overrun_pct=forecast_out.projected_overrun_pct,
                risk_score=risk_out.risk_score,
                risk_level=risk_out.risk_level.value,
                triggered_signals_json=[s.model_dump(mode="json") for s in risk_out.triggered_signals],
                forecast_method=forecast_out.forecast_method,
            )
        )
        run.risk_level = risk_out.risk_level.value

        # Update cached budget spend inside the atomic Reporting window
        if budget_out.budget_id is not None:
            budget_row = await self.budget_repo.get_for_category_cycle(
                run.user_id, cat_out.category_id, as_of_date
            )
            if budget_row is not None:
                budget_row.cached_spent_cents = budget_out.spent_cents

        # 8. Verification -> Recommendation
        await self._transition(run, WorkflowState.RECOMMENDATION)
        saved_rec: Recommendation | None = None
        notif_status = "SKIPPED_LOW_RISK"

        if risk_out.should_recommend:
            rec_tool = RecommendationGeneratorTool(self.llm)
            rec_in = RecommendationGeneratorInput(
                run_id=run.id,
                transaction=reader_out.transaction,
                canonical_merchant=merch_out.canonical_merchant,
                category_name=cat_out.category_name,
                budget_analysis=budget_out,
                trend_analysis=trend_out,
                forecast=forecast_out,
                risk_assessment=risk_out,
            )
            perf = await self.hooks.before_tool(
                ctx,
                tool_name=rec_tool.name,
                workflow_state=WorkflowState.RECOMMENDATION,
                reasoning_summary="Synthesize verified multi-signal recommendation with quantitative evidence.",
                tool_input={"signals": [s.signal_code for s in risk_out.triggered_signals]},
            )
            rec_payload, r_in_tok, r_out_tok = await rec_tool.run(rec_in)
            saved_rec = await self.rec_repo.create(
                Recommendation(
                    run_id=run.id,
                    user_id=run.user_id,
                    analysis_result_id=analysis.id,
                    category_tag=cat_out.category_name,
                    severity=rec_payload.severity.value,
                    title=rec_payload.title,
                    summary_message=rec_payload.summary_message,
                    reasoning_why=rec_payload.reasoning_why,
                    suggested_action=rec_payload.suggested_action,
                    confidence_score=rec_payload.confidence_score,
                    evidence_json=rec_payload.evidence_json,
                )
            )
            ctx.final_recommendation_id = saved_rec.id
            await self.hooks.after_tool(
                ctx,
                tool_name=rec_tool.name,
                workflow_state=WorkflowState.RECOMMENDATION,
                reasoning_summary=f"Generated verified recommendation '{saved_rec.title}'.",
                tool_input={"risk_level": risk_out.risk_level.value},
                tool_output=rec_payload.model_dump(mode="json"),
                start_perf=perf,
                decision="TRIGGER_RECOMMENDATION",
                confidence_score=rec_payload.confidence_score,
                tokens_in=r_in_tok,
                tokens_out=r_out_tok,
            )

        # 9. Recommendation -> Reporting (Notify + Audit Logger + Dashboard Updater)
        await self._transition(run, WorkflowState.REPORTING)
        if saved_rec is not None:
            notif_tool = NotificationServiceTool(self.session, self.runtime.memory)
            notif_in = NotificationServiceInput(
                user_id=run.user_id,
                recommendation_id=saved_rec.id,
                risk_level=risk_out.risk_level,
                signal_codes=[s.signal_code for s in risk_out.triggered_signals],
                title=saved_rec.title,
                message=saved_rec.summary_message,
                occurred_at=tx.occurred_at,
                bypass_quiet_hours=self.settings.bypass_quiet_hours_in_demo,
            )
            perf = await self.hooks.before_tool(
                ctx,
                tool_name=notif_tool.name,
                workflow_state=WorkflowState.REPORTING,
                reasoning_summary="Evaluate alert cooldown & quiet hours before notifying user.",
                tool_input={"risk_level": risk_out.risk_level.value, "title": saved_rec.title},
            )
            notif_out = await notif_tool.run(notif_in)
            notif_status = notif_out.delivery_status
            await self.hooks.after_tool(
                ctx,
                tool_name=notif_tool.name,
                workflow_state=WorkflowState.REPORTING,
                reasoning_summary=f"Notification status: {notif_out.delivery_status}.",
                tool_input={"recommendation_id": str(saved_rec.id)},
                tool_output=notif_out.model_dump(mode="json"),
                start_perf=perf,
                decision=notif_out.delivery_status,
                confidence_score=saved_rec.confidence_score,
            )

        # Update run totals & mark transaction complete atomically with audit trail
        for sec_evt in ctx.security_events:
            await self.event_repo.append(
                event_type=sec_evt["event_type"],
                severity=sec_evt["severity"],
                source_component=sec_evt["source_component"],
                user_id=run.user_id,
                run_id=run.id,
                message=sec_evt["message"],
                details_json=sec_evt["details_json"],
            )

        total_ms = await self.hooks.on_completion(ctx, risk_level=risk_out.risk_level.value)
        run.step_count = ctx.step_counter + 2
        run.input_tokens = ctx.input_tokens
        run.output_tokens = ctx.output_tokens
        run.duration_ms = total_ms
        run.completed_at = datetime.now(UTC)
        tx.processing_status = ProcessingStatus.COMPLETED.value

        # Audit Logger
        audit_tool = AuditLoggerTool(
            self.session,
            traces_dir=self.settings.traces_dir,
            enable_file_traces=self.settings.enable_file_traces,
            secret_values=self.settings.secret_values,
        )
        trace_payload = {
            "schema_version": "1.0",
            "run_id": str(run.id),
            "agent_id": self.settings.agent_id,
            "llm_provider": self.llm.provider_name,
            "llm_model": self.llm.model_name,
            "trigger": {
                "event": ctx.trigger_event,
                "transaction_id": str(tx.id),
                "external_tx_id": tx.external_tx_id,
                "amount_cents": tx.amount_cents,
                "merchant_raw": tx.merchant_raw,
                "occurred_at": tx.occurred_at.isoformat(),
            },
            "status": "COMPLETED",
            "started_at": run.started_at.isoformat(),
            "completed_at": run.completed_at.isoformat(),
            "total_duration_ms": total_ms,
            "token_usage": {
                "input_tokens": ctx.input_tokens,
                "output_tokens": ctx.output_tokens,
            },
            "steps": [s.model_dump(mode="json") for s in ctx.steps],
            "final_recommendation": (
                {
                    "recommendation_id": str(saved_rec.id),
                    "title": saved_rec.title,
                    "confidence_score": saved_rec.confidence_score,
                    "notification_status": notif_status,
                }
                if saved_rec
                else None
            ),
        }
        perf = await self.hooks.before_tool(
            ctx,
            tool_name=audit_tool.name,
            workflow_state=WorkflowState.REPORTING,
            reasoning_summary="Persist immutable step trace to SQL audit_logs and SHA-256 JSON file.",
            tool_input={"run_id": str(run.id), "step_count": len(ctx.steps)},
        )
        # Include audit step itself before writing batch
        await self.hooks.after_tool(
            ctx,
            tool_name=audit_tool.name,
            workflow_state=WorkflowState.REPORTING,
            reasoning_summary="Committed reproducible audit trail.",
            tool_input={"run_id": str(run.id)},
            tool_output={"steps_recorded": len(ctx.steps) + 1},
            start_perf=perf,
            decision="AUDIT_COMMITTED",
            confidence_score=1.0,
        )
        trace_payload["steps"] = [s.model_dump(mode="json") for s in ctx.steps]
        await audit_tool.run(
            AuditLoggerInput(
                run_id=run.id,
                agent_id=self.settings.agent_id,
                trigger_event=ctx.trigger_event,
                step_records=ctx.steps,
                final_recommendation_id=saved_rec.id if saved_rec else None,
                run_status="COMPLETED",
                trace_payload=trace_payload,
            )
        )

        # Dashboard Updater
        dash_tool = DashboardUpdaterTool(self.monitor)
        await dash_tool.run(
            DashboardUpdaterInput(
                user_id=run.user_id,
                run_id=run.id,
                overall_risk_level=risk_out.risk_level,
                budget_analysis=budget_out,
                latest_recommendation_title=saved_rec.title if saved_rec else None,
            )
        )

        await self._transition(run, WorkflowState.COMPLETED)
        await self.session.commit()
        return run

    async def _finalize_cancelled(
        self, run: AgentRun, tx, ctx: RunHookContext, total_ms: int
    ) -> None:
        await self.session.rollback()
        tx_fresh = await self.tx_repo.get_by_id(tx.id)
        run_fresh = await self.run_repo.get_by_id(run.id)
        if run_fresh is not None:
            run_fresh.current_state = WorkflowState.CANCELLED.value
            run_fresh.current_tool = None
            run_fresh.duration_ms = total_ms
            run_fresh.step_count = ctx.step_counter
            run_fresh.completed_at = datetime.now(UTC)
        if tx_fresh is not None:
            tx_fresh.processing_status = ProcessingStatus.CANCELLED.value
        audit_tool = AuditLoggerTool(
            self.session,
            traces_dir=self.settings.traces_dir,
            enable_file_traces=self.settings.enable_file_traces,
            secret_values=self.settings.secret_values,
        )
        await audit_tool.run(
            AuditLoggerInput(
                run_id=run.id,
                agent_id=self.settings.agent_id,
                trigger_event=ctx.trigger_event,
                step_records=ctx.steps,
                run_status="CANCELLED",
                trace_payload={
                    "schema_version": "1.0",
                    "run_id": str(run.id),
                    "status": "CANCELLED",
                    "steps": [s.model_dump(mode="json") for s in ctx.steps],
                },
            )
        )
        await self.session.commit()

    async def _finalize_failed(
        self, run: AgentRun, tx, ctx: RunHookContext, safe_error: str
    ) -> None:
        await self.session.rollback()
        tx_fresh = await self.tx_repo.get_by_id(tx.id)
        run_fresh = await self.run_repo.get_by_id(run.id)
        if run_fresh is not None:
            run_fresh.current_state = WorkflowState.FAILED.value
            run_fresh.current_tool = None
            run_fresh.error_summary = safe_error
            run_fresh.step_count = ctx.step_counter
            run_fresh.completed_at = datetime.now(UTC)
        if tx_fresh is not None:
            tx_fresh.processing_status = ProcessingStatus.FAILED.value
        await self.event_repo.append(
            event_type="RUN_FAILED",
            severity="ERROR",
            source_component="autonomous_workflow",
            user_id=run.user_id,
            run_id=run.id,
            message=safe_error,
        )
        audit_tool = AuditLoggerTool(
            self.session,
            traces_dir=self.settings.traces_dir,
            enable_file_traces=self.settings.enable_file_traces,
            secret_values=self.settings.secret_values,
        )
        await audit_tool.run(
            AuditLoggerInput(
                run_id=run.id,
                agent_id=self.settings.agent_id,
                trigger_event=ctx.trigger_event,
                step_records=ctx.steps,
                run_status="FAILED",
                trace_payload={
                    "schema_version": "1.0",
                    "run_id": str(run.id),
                    "status": "FAILED",
                    "error": safe_error,
                    "steps": [s.model_dump(mode="json") for s in ctx.steps],
                },
            )
        )
        await self.session.commit()
