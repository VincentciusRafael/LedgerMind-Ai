"""Tool 3: Expense Categorizer — deterministic rules + memory hints + LLM fallback."""

from __future__ import annotations

import json
import uuid

import httpx
from pydantic import BaseModel, Field

from app.agents.provider_factory import LLMProviderAdapter
from app.schemas.tools import (
    CategoryOption,
    ExpenseCategorizerInput,
    ExpenseCategorizerOutput,
)

RULE_SLUG_KEYWORDS: dict[str, tuple[str, ...]] = {
    "food-dining": (
        "coffee",
        "cafe",
        "starbucks",
        "blue bottle",
        "uber eats",
        "doordash",
        "whole foods",
        "trader joe",
        "bistro",
        "kitchen",
        "pizza",
        "burger",
        "sushi",
        "restaurant",
        "bakery",
        "market",
    ),
    "transportation": (
        "uber",
        "lyft",
        "metro",
        "transit",
        "shell",
        "chevron",
        "parking",
        "airline",
        "taxi",
        "rail",
    ),
    "subscriptions": (
        "cloudstudio",
        "spotify",
        "netflix",
        "saas",
        "adobe",
        "subscription",
        "pro plan",
        "icloud",
    ),
    "utilities": ("electric", "water", "internet", "fiber", "verizon", "at&t", "mobile"),
    "entertainment": ("cinema", "theater", "concert", "steam", "ticketmaster"),
    "shopping": ("apple store", "best buy", "nordstrom", "zara", "apparel", "electronics"),
}


class CategoryLLMOutput(BaseModel):
    category_id: uuid.UUID
    confidence: float = Field(ge=0.0, le=1.0)
    rationale: str


class ExpenseCategorizerTool:
    name = "expense_categorizer"

    def __init__(
        self,
        llm_adapter: LLMProviderAdapter,
        confidence_threshold: float = 0.65,
    ) -> None:
        self.llm = llm_adapter
        self.confidence_threshold = confidence_threshold

    async def run(
        self, params: ExpenseCategorizerInput
    ) -> tuple[ExpenseCategorizerOutput, int, int]:
        by_id: dict[uuid.UUID, CategoryOption] = {c.id: c for c in params.available_categories}
        by_slug: dict[str, CategoryOption] = {c.slug: c for c in params.available_categories}
        fallback = by_slug.get("uncategorized") or params.available_categories[0]

        if (
            params.prior_category_hint is not None
            and not params.is_multi_category
            and params.prior_category_hint in by_id
        ):
            cat = by_id[params.prior_category_hint]
            return (
                ExpenseCategorizerOutput(
                    category_id=cat.id,
                    category_name=cat.name,
                    category_slug=cat.slug,
                    confidence=0.95,
                    rationale=f"Applied remembered category '{cat.name}' for '{params.canonical_merchant}'.",
                    needs_review=False,
                ),
                0,
                0,
            )

        text_probe = f"{params.canonical_merchant} {params.merchant_raw}".lower()
        for slug, keywords in RULE_SLUG_KEYWORDS.items():
            if any(kw in text_probe for kw in keywords) and slug in by_slug:
                cat = by_slug[slug]
                return (
                    ExpenseCategorizerOutput(
                        category_id=cat.id,
                        category_name=cat.name,
                        category_slug=cat.slug,
                        confidence=0.93,
                        rationale=f"Deterministic merchant rule matched '{params.canonical_merchant}' to '{cat.name}'.",
                        needs_review=False,
                    ),
                    0,
                    0,
                )

        system_prompt = (
            "You classify personal expenses into exactly one allowed category_id. "
            "If uncertain, assign low confidence and explain concisely."
        )
        user_payload = {
            "canonical_merchant": params.canonical_merchant,
            "amount_cents": params.amount_cents,
            "available_categories": [
                {"id": str(c.id), "name": c.name, "slug": c.slug}
                for c in params.available_categories
            ],
        }
        try:
            parsed, in_tok, out_tok = await self.llm.complete_json(
                system_prompt=system_prompt,
                user_prompt=json.dumps(user_payload),
                response_schema=CategoryLLMOutput,
            )
            cat = by_id.get(parsed.category_id, fallback)
            conf = parsed.confidence if parsed.category_id in by_id else 0.40
            return (
                ExpenseCategorizerOutput(
                    category_id=cat.id,
                    category_name=cat.name,
                    category_slug=cat.slug,
                    confidence=conf,
                    rationale=parsed.rationale,
                    needs_review=conf < self.confidence_threshold or cat.slug == "uncategorized",
                ),
                in_tok,
                out_tok,
            )
        except (httpx.HTTPError, KeyError, IndexError, TimeoutError, TypeError, ValueError):
            return (
                ExpenseCategorizerOutput(
                    category_id=fallback.id,
                    category_name=fallback.name,
                    category_slug=fallback.slug,
                    confidence=0.35,
                    rationale="Categorizer fallback routed ambiguous charge to Uncategorized for review.",
                    needs_review=True,
                ),
                0,
                0,
            )
