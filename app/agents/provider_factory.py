"""Provider-agnostic LLM adapter supporting Gemini (primary), OpenAI, Anthropic, and Mock."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Protocol, TypeVar

import httpx
from pydantic import BaseModel

from app.config import Settings

T = TypeVar("T", bound=BaseModel)


@dataclass
class LLMCallResult:
    raw_text: str
    input_tokens: int
    output_tokens: int


class LLMProviderAdapter(Protocol):
    provider_name: str
    model_name: str

    async def complete_json(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        response_schema: type[T],
    ) -> tuple[T, int, int]:
        """Execute structured JSON completion and validate against Pydantic schema."""


def _extract_json_block(text: str) -> dict:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    return json.loads(cleaned)


class MockLLMAdapter:
    """Deterministic offline adapter for zero-flakiness testing and offline showcase."""

    provider_name = "mock"

    def __init__(self, model_name: str = "mock-deterministic-v1") -> None:
        self.model_name = model_name

    async def complete_json(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        response_schema: type[T],
    ) -> tuple[T, int, int]:
        schema_name = response_schema.__name__
        in_tokens = max(60, len(user_prompt) // 4)
        out_tokens = 85

        if schema_name == "MerchantLLMOutput":
            # Extract literal merchant text inside <untrusted_transaction_data>...</untrusted_transaction_data>
            match = re.search(
                r"<untrusted_transaction_data>(.*?)</untrusted_transaction_data>",
                user_prompt,
                re.DOTALL,
            )
            raw = (match.group(1) if match else user_prompt).strip()
            cleaned = re.sub(r"^(SQ \*|TST\*|POS\s+DEBIT\s*)", "", raw, flags=re.IGNORECASE)
            cleaned = re.sub(r"\s*#\d+.*$", "", cleaned)
            cleaned = re.sub(r"\s+PENDING$", "", cleaned, flags=re.IGNORECASE).strip()
            canonical = cleaned.title() if cleaned else "Unknown Merchant"
            payload = response_schema.model_validate(
                {
                    "canonical_merchant": canonical[:80],
                    "merchant_type": "general_retail",
                    "is_recurring_candidate": any(
                        w in raw.lower() for w in ("cloud", "studio", "saas", "sub", "netflix", "spotify")
                    ),
                    "is_multi_category": any(w in raw.lower() for w in ("amazon", "target", "walmart")),
                    "confidence": 0.82,
                }
            )
            return payload, in_tokens, out_tokens

        if schema_name == "CategoryLLMOutput":
            data = json.loads(user_prompt)
            cats = data.get("available_categories", [])
            merchant = str(data.get("canonical_merchant", "")).lower()
            chosen = None
            keyword_map = {
                "food-dining": ("coffee", "cafe", "starbucks", "blue bottle", "eats", "burger", "pizza", "bistro", "kitchen", "grocery", "market"),
                "transportation": ("uber", "lyft", "metro", "transit", "shell", "chevron", "parking", "airline"),
                "subscriptions": ("cloud", "studio", "spotify", "netflix", "saas", "adobe", "pro", "membership"),
                "utilities": ("electric", "water", "internet", "fiber", "mobile", "verizon", "at&t"),
                "entertainment": ("cinema", "theater", "steam", "game", "concert"),
                "shopping": ("store", "apparel", "electronics", "boutique", "mart"),
            }
            for slug, keywords in keyword_map.items():
                if any(kw in merchant for kw in keywords):
                    chosen = next((c for c in cats if c["slug"] == slug), None)
                    if chosen:
                        break
            if chosen is None:
                chosen = next((c for c in cats if c["slug"] == "uncategorized"), cats[0])
                conf = 0.55
                rationale = f"No strong category match for '{merchant}'; routed to review fallback."
            else:
                conf = 0.89
                rationale = f"Matched merchant semantics of '{merchant}' to '{chosen['name']}'."
            payload = response_schema.model_validate(
                {
                    "category_id": chosen["id"],
                    "confidence": conf,
                    "rationale": rationale,
                }
            )
            return payload, in_tokens, out_tokens

        if schema_name == "RecommendationLLMOutput":
            ctx = json.loads(user_prompt)
            payload = response_schema.model_validate(
                {
                    "title": ctx["suggested_title"],
                    "summary_message": ctx["deterministic_summary"],
                    "reasoning_why": ctx["deterministic_why"],
                    "suggested_action": ctx["deterministic_action"],
                    "confidence_score": ctx["base_confidence"],
                }
            )
            return payload, in_tokens, out_tokens

        raise ValueError(f"Unsupported schema for MockLLMAdapter: {schema_name}")


class GeminiHTTPAdapter:
    """Gemini adapter using official Generative Language REST API over async httpx."""

    provider_name = "gemini"

    def __init__(self, api_key: str, model_name: str, temperature: float = 0.1) -> None:
        self.api_key = api_key
        self.model_name = model_name
        self.temperature = temperature

    async def complete_json(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        response_schema: type[T],
    ) -> tuple[T, int, int]:
        url = (
            f"https://generativelanguage.googleapis.com/v1beta/models/"
            f"{self.model_name}:generateContent?key={self.api_key}"
        )
        schema_json = json.dumps(response_schema.model_json_schema())
        body = {
            "systemInstruction": {"parts": [{"text": system_prompt}]},
            "contents": [
                {
                    "role": "user",
                    "parts": [
                        {
                            "text": (
                                f"{user_prompt}\n\nRespond ONLY with valid JSON matching this JSON Schema:\n{schema_json}"
                            )
                        }
                    ],
                }
            ],
            "generationConfig": {
                "temperature": self.temperature,
                "responseMimeType": "application/json",
            },
        }
        async with httpx.AsyncClient(timeout=12.0) as client:
            resp = await client.post(url, json=body)
            resp.raise_for_status()
            data = resp.json()

        candidates = data.get("candidates", [])
        text = candidates[0]["content"]["parts"][0]["text"]
        usage = data.get("usageMetadata", {})
        in_tok = int(usage.get("promptTokenCount", 0))
        out_tok = int(usage.get("candidatesTokenCount", 0))
        parsed = response_schema.model_validate(_extract_json_block(text))
        return parsed, in_tok, out_tok


class OpenAIHTTPAdapter:
    """OpenAI-compatible structured JSON adapter."""

    provider_name = "openai"

    def __init__(self, api_key: str, model_name: str, temperature: float = 0.1) -> None:
        self.api_key = api_key
        self.model_name = model_name
        self.temperature = temperature

    async def complete_json(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        response_schema: type[T],
    ) -> tuple[T, int, int]:
        schema_json = json.dumps(response_schema.model_json_schema())
        body = {
            "model": self.model_name,
            "temperature": self.temperature,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": f"{system_prompt}\nJSON schema: {schema_json}"},
                {"role": "user", "content": user_prompt},
            ],
        }
        headers = {"Authorization": f"Bearer {self.api_key}"}
        async with httpx.AsyncClient(timeout=12.0) as client:
            resp = await client.post("https://api.openai.com/v1/chat/completions", json=body, headers=headers)
            resp.raise_for_status()
            data = resp.json()

        text = data["choices"][0]["message"]["content"]
        usage = data.get("usage", {})
        parsed = response_schema.model_validate(_extract_json_block(text))
        return parsed, int(usage.get("prompt_tokens", 0)), int(usage.get("completion_tokens", 0))


class AnthropicHTTPAdapter:
    """Anthropic Messages API structured JSON adapter."""

    provider_name = "anthropic"

    def __init__(self, api_key: str, model_name: str, temperature: float = 0.1) -> None:
        self.api_key = api_key
        self.model_name = model_name
        self.temperature = temperature

    async def complete_json(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        response_schema: type[T],
    ) -> tuple[T, int, int]:
        schema_json = json.dumps(response_schema.model_json_schema())
        body = {
            "model": self.model_name,
            "max_tokens": 1024,
            "temperature": self.temperature,
            "system": f"{system_prompt}\nRespond ONLY with valid JSON matching schema: {schema_json}",
            "messages": [{"role": "user", "content": user_prompt}],
        }
        headers = {
            "x-api-key": self.api_key,
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        }
        async with httpx.AsyncClient(timeout=12.0) as client:
            resp = await client.post("https://api.anthropic.com/v1/messages", json=body, headers=headers)
            resp.raise_for_status()
            data = resp.json()

        text = data["content"][0]["text"]
        usage = data.get("usage", {})
        parsed = response_schema.model_validate(_extract_json_block(text))
        return parsed, int(usage.get("input_tokens", 0)), int(usage.get("output_tokens", 0))


def create_llm_adapter(settings: Settings) -> LLMProviderAdapter:
    """Factory resolving configured provider without coupling tools or policies."""
    if settings.llm_provider == "gemini" and settings.gemini_api_key:
        return GeminiHTTPAdapter(
            api_key=settings.gemini_api_key,
            model_name=settings.llm_model_name,
            temperature=settings.llm_temperature,
        )
    if settings.llm_provider == "openai" and settings.openai_api_key:
        return OpenAIHTTPAdapter(
            api_key=settings.openai_api_key,
            model_name=settings.llm_model_name,
            temperature=settings.llm_temperature,
        )
    if settings.llm_provider == "anthropic" and settings.anthropic_api_key:
        return AnthropicHTTPAdapter(
            api_key=settings.anthropic_api_key,
            model_name=settings.llm_model_name,
            temperature=settings.llm_temperature,
        )
    return MockLLMAdapter()
