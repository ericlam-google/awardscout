"""Strict Pydantic v2 schemas for AwardScout tools, state, and agent outputs."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

CabinClass = Literal["economy", "premium_economy", "business", "first"]
HoldStatus = Literal["pending_confirmation", "simulated_hold_created", "cancelled"]


class ToolError(BaseModel):
    """Structured error returned to the LLM with actionable recovery guidance."""

    model_config = ConfigDict(extra="forbid")

    error_code: str = Field(..., description="Machine-readable error identifier.")
    message: str = Field(..., description="Concise description of what failed.")
    recovery_hint: str = Field(
        ..., description="Actionable instruction telling the LLM how to recover."
    )
    details: dict[str, Any] = Field(default_factory=dict)


class AwardPromo(BaseModel):
    """Single synthetic airline promotional award listing."""

    model_config = ConfigDict(extra="forbid")

    promo_id: str
    program: str
    alliance: str
    origin: str = Field(..., pattern=r"^[A-Z]{3}$")
    destination: str = Field(..., pattern=r"^[A-Z]{3}$")
    region: str
    cabin: CabinClass
    points_required: int = Field(..., gt=0)
    standard_points: int = Field(..., gt=0)
    taxes_usd: float = Field(..., ge=0)
    cash_fare_usd: float = Field(..., gt=0)
    travel_window_start: str
    travel_window_end: str
    blackout_dates: list[str] = Field(default_factory=list)
    seats_available: int = Field(..., ge=0)
    expires_at: str


class PromoSearchInput(BaseModel):
    """Validated query parameters for searching synthetic award promos."""

    model_config = ConfigDict(extra="forbid")

    origins: list[str] = Field(..., min_length=1, description="List of 3-letter US IATA codes.")
    region: str | None = Field(default=None, description="Target region, e.g. Europe or Asia.")
    cabin: CabinClass | None = Field(default=None, description="Cabin filter.")
    max_points: int | None = Field(default=None, gt=0, description="Max airline miles per ticket.")
    avoid_dates: list[str] = Field(
        default_factory=list, description="ISO dates that must not fall in blackout dates."
    )


class PromoSearchOutput(BaseModel):
    """Result envelope for promotional award searches."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["ok", "error"]
    matches: list[AwardPromo] = Field(default_factory=list)
    total_scanned: int = Field(default=0, ge=0)
    error: ToolError | None = None


class TransferPartner(BaseModel):
    """Credit-card-to-airline transfer partner ratio and optional bonus."""

    model_config = ConfigDict(extra="forbid")

    card_program: str
    airline_program: str
    base_ratio: float = Field(..., gt=0)
    promo_bonus_pct: float = Field(..., ge=0)
    bonus_expires: str | None = None


class TransferValuationInput(BaseModel):
    """Inputs required to calculate effective transfer points and CPP value."""

    model_config = ConfigDict(extra="forbid")

    promo_id: str
    card_program: str
    user_balance: int = Field(..., ge=0)


class TransferValuationOutput(BaseModel):
    """Calculated effective transfer requirements and cents-per-point score."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["ok", "error"]
    promo_id: str | None = None
    airline_program: str | None = None
    card_program: str | None = None
    airline_miles_required: int | None = None
    promo_bonus_pct: float = 0.0
    effective_bank_points_needed: int | None = None
    sufficient_balance: bool = False
    net_cash_value_usd: float | None = None
    cents_per_point: float | None = None
    discount_vs_standard_pct: float | None = None
    error: ToolError | None = None


class WalletProfile(BaseModel):
    """Synthetic traveler profile and saved points balances."""

    model_config = ConfigDict(extra="forbid")

    user_id: str
    email: str
    frequent_flyer_number: str
    home_airports: list[str]
    preferred_cabins: list[CabinClass]
    balances: dict[str, int]


class AwardHoldInput(BaseModel):
    """Inputs for staging a simulated award hold behind a HITL gate."""

    model_config = ConfigDict(extra="forbid")

    promo_id: str
    card_program: str
    user_id: str = "demo-traveler-01"
    travel_date: str = Field(..., pattern=r"^\d{4}-\d{2}-\d{2}$")
    confirmed: bool = Field(
        default=False,
        description="Must be explicitly set to True only after human confirmation.",
    )


class AwardHoldOutput(BaseModel):
    """Response from the HITL-gated simulated hold tool."""

    model_config = ConfigDict(extra="forbid")

    status: HoldStatus | Literal["error"]
    hold_reference: str | None = None
    promo_id: str | None = None
    confirmation_prompt: str | None = None
    summary: dict[str, Any] = Field(default_factory=dict)
    error: ToolError | None = None


class RankedDeal(BaseModel):
    """Ranked promo deal produced by the Valuation & Transfer Optimizer agent."""

    model_config = ConfigDict(extra="forbid")

    rank: int = Field(..., ge=1)
    promo_id: str
    route: str
    program: str
    cabin: CabinClass
    best_card_program: str
    bank_points_needed: int = Field(..., gt=0)
    taxes_usd: float = Field(..., ge=0)
    cents_per_point: float = Field(..., ge=0)
    sufficient_balance: bool
    promo_bonus_pct: float = Field(..., ge=0)
    expires_at: str


class ConciergeResponse(BaseModel):
    """Final structured response returned by the AwardScout Coordinator."""

    model_config = ConfigDict(extra="forbid")

    user_query: str
    ranked_deals: list[RankedDeal] = Field(default_factory=list)
    hold_result: AwardHoldOutput | None = None
    guardrail_passed: bool = True
    self_eval_score: float = Field(..., ge=0.0, le=1.0)
    trace_id: str
    notes: list[str] = Field(default_factory=list)
