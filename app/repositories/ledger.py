"""Repositories for users, categories, budgets, and transactions."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.entities import Budget, Category, Transaction, User


class UserRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get_by_id(self, user_id: uuid.UUID) -> User | None:
        return await self.session.get(User, user_id)

    async def get_default_user(self) -> User | None:
        result = await self.session.execute(select(User).order_by(User.created_at.asc()).limit(1))
        return result.scalar_one_or_none()

    async def get_by_email(self, email: str) -> User | None:
        result = await self.session.execute(select(User).where(User.email == email))
        return result.scalar_one_or_none()

    async def create(self, user: User) -> User:
        self.session.add(user)
        await self.session.flush()
        return user

    async def set_kill_switch(self, user_id: uuid.UUID, active: bool) -> User | None:
        user = await self.get_by_id(user_id)
        if user is None:
            return None
        user.kill_switch_active = active
        user.updated_at = datetime.now(UTC)
        await self.session.flush()
        return user


class CategoryRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def list_for_user(self, user_id: uuid.UUID) -> list[Category]:
        result = await self.session.execute(
            select(Category).where(Category.user_id == user_id).order_by(Category.name.asc())
        )
        return list(result.scalars().all())

    async def get_by_id(self, category_id: uuid.UUID) -> Category | None:
        return await self.session.get(Category, category_id)

    async def get_by_slug(self, user_id: uuid.UUID, slug: str) -> Category | None:
        result = await self.session.execute(
            select(Category).where(Category.user_id == user_id, Category.slug == slug)
        )
        return result.scalar_one_or_none()

    async def create(self, category: Category) -> Category:
        self.session.add(category)
        await self.session.flush()
        return category


class BudgetRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def list_for_cycle(
        self, user_id: uuid.UUID, as_of_date: date
    ) -> list[Budget]:
        result = await self.session.execute(
            select(Budget)
            .where(
                Budget.user_id == user_id,
                Budget.cycle_start <= as_of_date,
                Budget.cycle_end >= as_of_date,
            )
            .order_by(Budget.limit_cents.desc())
        )
        return list(result.scalars().all())

    async def list_all_for_user(self, user_id: uuid.UUID) -> list[Budget]:
        result = await self.session.execute(
            select(Budget)
            .where(Budget.user_id == user_id)
            .order_by(Budget.cycle_start.desc(), Budget.limit_cents.desc())
        )
        return list(result.scalars().all())

    async def get_for_category_cycle(
        self, user_id: uuid.UUID, category_id: uuid.UUID, as_of_date: date
    ) -> Budget | None:
        result = await self.session.execute(
            select(Budget).where(
                Budget.user_id == user_id,
                Budget.category_id == category_id,
                Budget.cycle_start <= as_of_date,
                Budget.cycle_end >= as_of_date,
            )
        )
        return result.scalar_one_or_none()

    async def upsert(
        self,
        user_id: uuid.UUID,
        category_id: uuid.UUID,
        cycle_start: date,
        cycle_end: date,
        limit_cents: int,
    ) -> Budget:
        existing = await self.session.execute(
            select(Budget).where(
                Budget.user_id == user_id,
                Budget.category_id == category_id,
                Budget.cycle_start == cycle_start,
            )
        )
        budget = existing.scalar_one_or_none()
        if budget is None:
            budget = Budget(
                user_id=user_id,
                category_id=category_id,
                cycle_start=cycle_start,
                cycle_end=cycle_end,
                limit_cents=limit_cents,
                cached_spent_cents=0,
            )
            self.session.add(budget)
        else:
            budget.limit_cents = limit_cents
            budget.cycle_end = cycle_end
            budget.updated_at = datetime.now(UTC)
        await self.session.flush()
        return budget


class TransactionRepository:
    """Ledger repository intentionally provides no delete methods (append-only financial safety)."""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def create(self, tx: Transaction) -> Transaction:
        self.session.add(tx)
        await self.session.flush()
        return tx

    async def get_by_id(self, tx_id: uuid.UUID) -> Transaction | None:
        return await self.session.get(Transaction, tx_id)

    async def get_by_external_id(
        self, user_id: uuid.UUID, external_tx_id: str
    ) -> Transaction | None:
        result = await self.session.execute(
            select(Transaction).where(
                Transaction.user_id == user_id,
                Transaction.external_tx_id == external_tx_id,
            )
        )
        return result.scalar_one_or_none()

    async def list_for_user(
        self,
        user_id: uuid.UUID,
        *,
        category_id: uuid.UUID | None = None,
        processing_status: str | None = None,
        needs_review: bool | None = None,
        date_from: datetime | None = None,
        date_to: datetime | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[Transaction]:
        stmt = select(Transaction).where(Transaction.user_id == user_id)
        if category_id is not None:
            stmt = stmt.where(Transaction.category_id == category_id)
        if processing_status is not None:
            stmt = stmt.where(Transaction.processing_status == processing_status)
        if needs_review is not None:
            stmt = stmt.where(Transaction.needs_review == needs_review)
        if date_from is not None:
            stmt = stmt.where(Transaction.occurred_at >= date_from)
        if date_to is not None:
            stmt = stmt.where(Transaction.occurred_at <= date_to)
        stmt = stmt.order_by(Transaction.occurred_at.desc(), Transaction.created_at.desc()).limit(limit).offset(offset)
        result = await self.session.execute(stmt)
        return list(result.scalars().all())

    async def sum_category_spend(
        self,
        user_id: uuid.UUID,
        category_id: uuid.UUID,
        start_dt: datetime,
        end_dt: datetime,
    ) -> int:
        result = await self.session.execute(
            select(func.coalesce(func.sum(Transaction.amount_cents), 0)).where(
                Transaction.user_id == user_id,
                Transaction.category_id == category_id,
                Transaction.occurred_at >= start_dt,
                Transaction.occurred_at <= end_dt,
            )
        )
        return int(result.scalar_one())

    async def list_category_amounts(
        self,
        user_id: uuid.UUID,
        category_id: uuid.UUID,
        exclude_tx_id: uuid.UUID | None = None,
        limit: int = 200,
    ) -> list[int]:
        stmt = select(Transaction.amount_cents).where(
            Transaction.user_id == user_id,
            Transaction.category_id == category_id,
        )
        if exclude_tx_id is not None:
            stmt = stmt.where(Transaction.id != exclude_tx_id)
        stmt = stmt.order_by(Transaction.occurred_at.desc()).limit(limit)
        result = await self.session.execute(stmt)
        return [int(row) for row in result.scalars().all()]

    async def has_seen_merchant(
        self, user_id: uuid.UUID, canonical_merchant: str, exclude_tx_id: uuid.UUID
    ) -> bool:
        result = await self.session.execute(
            select(Transaction.id)
            .where(
                Transaction.user_id == user_id,
                Transaction.merchant_canonical == canonical_merchant,
                Transaction.id != exclude_tx_id,
            )
            .limit(1)
        )
        return result.scalar_one_or_none() is not None

    async def get_latest_ledger_date(self, user_id: uuid.UUID) -> datetime | None:
        result = await self.session.execute(
            select(func.max(Transaction.occurred_at)).where(Transaction.user_id == user_id)
        )
        return result.scalar_one_or_none()

    async def list_by_status(self, user_id: uuid.UUID, status: str) -> list[Transaction]:
        result = await self.session.execute(
            select(Transaction)
            .where(Transaction.user_id == user_id, Transaction.processing_status == status)
            .order_by(Transaction.occurred_at.asc())
        )
        return list(result.scalars().all())

    async def list_recurring(self, user_id: uuid.UUID) -> list[Transaction]:
        result = await self.session.execute(
            select(Transaction)
            .where(Transaction.user_id == user_id, Transaction.is_recurring.is_(True))
            .order_by(Transaction.occurred_at.desc())
        )
        return list(result.scalars().all())
