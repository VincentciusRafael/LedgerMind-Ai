"""Tool 1: Transaction Reader — deterministic loader for triggering tx and active context."""

from __future__ import annotations

import calendar
from datetime import UTC, date

from sqlalchemy.ext.asyncio import AsyncSession

from app.repositories import (
    BudgetRepository,
    CategoryRepository,
    TransactionRepository,
    UserRepository,
)
from app.schemas.tools import (
    CategoryOption,
    CycleBounds,
    TransactionContextDTO,
    TransactionReaderInput,
    TransactionReaderOutput,
)


def compute_monthly_cycle(as_of: date) -> CycleBounds:
    """Compute inclusive monthly cycle bounds and deterministic day counters."""
    last_day = calendar.monthrange(as_of.year, as_of.month)[1]
    start = date(as_of.year, as_of.month, 1)
    end = date(as_of.year, as_of.month, last_day)
    days_elapsed = max(1, (as_of - start).days + 1)
    days_remaining = max(0, (end - as_of).days)
    return CycleBounds(
        cycle_start=start,
        cycle_end=end,
        total_days=last_day,
        days_elapsed=days_elapsed,
        days_remaining=days_remaining,
    )


def _to_dto(tx) -> TransactionContextDTO:
    return TransactionContextDTO(
        id=tx.id,
        user_id=tx.user_id,
        external_tx_id=tx.external_tx_id,
        amount_cents=tx.amount_cents,
        currency=tx.currency,
        merchant_raw=tx.merchant_raw,
        merchant_canonical=tx.merchant_canonical,
        category_id=tx.category_id,
        is_recurring=tx.is_recurring,
        occurred_at=tx.occurred_at,
        last_engagement_at=tx.last_engagement_at,
        metadata_json=tx.metadata_json or {},
    )


class TransactionReaderTool:
    name = "transaction_reader"

    def __init__(self, session: AsyncSession) -> None:
        self.tx_repo = TransactionRepository(session)
        self.user_repo = UserRepository(session)
        self.cat_repo = CategoryRepository(session)
        self.budget_repo = BudgetRepository(session)

    async def run(self, params: TransactionReaderInput) -> TransactionReaderOutput:
        tx = await self.tx_repo.get_by_id(params.transaction_id)
        if tx is None or tx.user_id != params.user_id:
            raise ValueError(f"Transaction {params.transaction_id} not found for user {params.user_id}.")

        user = await self.user_repo.get_by_id(params.user_id)
        if user is None:
            raise ValueError(f"User {params.user_id} not found.")

        categories = await self.cat_repo.list_for_user(params.user_id)
        recent = await self.tx_repo.list_for_user(
            params.user_id,
            limit=params.include_recent_count,
        )
        as_of_date = tx.occurred_at.astimezone(UTC).date()
        cycle_bounds = compute_monthly_cycle(as_of_date)

        return TransactionReaderOutput(
            transaction=_to_dto(tx),
            sensitivity_profile=user.sensitivity_profile,
            currency=user.currency,
            cycle_bounds=cycle_bounds,
            available_categories=[
                CategoryOption(id=c.id, name=c.name, slug=c.slug) for c in categories
            ],
            recent_transactions=[_to_dto(item) for item in recent if item.id != tx.id],
        )
