"""LLM usage accounting and per-organisation monthly token budgets."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import RateLimitedError
from app.db.models import Organization, UsageEvent
from app.llm.pricing import cost_usd
from app.ports.llm import LLMResult
from app.services.authz import Principal


class QuotaExceededError(RateLimitedError):
    code = "quota_exceeded"


def record(
    db: AsyncSession,
    principal: Principal,
    *,
    kind: str,
    result: LLMResult,
    workspace_id: uuid.UUID | None,
) -> Decimal:
    cost = cost_usd(result.model, result.usage) or Decimal(0)
    db.add(
        UsageEvent(
            org_id=principal.org_id,
            workspace_id=workspace_id,
            user_id=principal.user_id,
            kind=kind,
            model=result.model,
            input_tokens=result.usage.input_tokens,
            output_tokens=result.usage.output_tokens,
            cache_read_tokens=result.usage.cache_read_input_tokens,
            cache_write_tokens=result.usage.cache_creation_input_tokens,
            cost_usd=cost,
            latency_ms=result.latency_ms,
        )
    )
    return cost


async def check_budget(db: AsyncSession, principal: Principal) -> None:
    """Refuse new LLM work once the organisation's monthly token budget is used up.

    The budget is ``organizations.settings.monthly_token_budget`` (absent = unlimited).
    """
    org = await db.get(Organization, principal.org_id)
    budget = (org.settings or {}).get("monthly_token_budget") if org else None
    if not budget:
        return
    month_start = datetime.now(UTC).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    used = (
        await db.execute(
            select(
                func.coalesce(
                    func.sum(
                        UsageEvent.input_tokens
                        + UsageEvent.output_tokens
                        + UsageEvent.cache_read_tokens
                    ),
                    0,
                )
            ).where(UsageEvent.org_id == principal.org_id, UsageEvent.created_at >= month_start)
        )
    ).scalar_one()
    if int(used) >= int(budget):
        raise QuotaExceededError("The organisation's monthly AI usage budget is exhausted")
