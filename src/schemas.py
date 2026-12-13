from __future__ import annotations

from datetime import date, datetime
import re
from typing import Any, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

_CURRENCY_SYMBOLS = {
    "$": "USD",
    "US$": "USD",
    "USD": "USD",
    "€": "EUR",
    "EUR": "EUR",
    "£": "GBP",
    "GBP": "GBP",
}

_ORDINAL_RE = re.compile(r"\b(\d{1,2})(st|nd|rd|th)\b", re.IGNORECASE)


def parse_loose_float(value: Any) -> float:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    if isinstance(value, str):
        cleaned = re.sub(r"[^0-9.-]", "", value.strip())
        if cleaned in ("", "-", ".", "-."):
            raise ValueError(f"Cannot parse numeric value from: {value!r}")
        return float(cleaned)
    raise ValueError(f"Unsupported numeric type: {type(value).__name__}")


def parse_loose_date(value: Any) -> date:
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, str):
        raw = _ORDINAL_RE.sub(r"\1", value.strip())
        raw = raw.replace(" of ", " ").replace(" OF ", " ").replace(",", "")
        raw = " ".join(raw.split())
        formats = (
            "%Y-%m-%d",
            "%m/%d/%Y",
            "%d/%m/%Y",
            "%b %d %Y",
            "%B %d %Y",
            "%d %b %Y",
            "%d %B %Y",
        )
        for fmt in formats:
            try:
                return datetime.strptime(raw, fmt).date()
            except ValueError:
                continue
    raise ValueError(f"Unparseable date value: {value!r}")

class LineItem(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    description: str = Field(..., min_length=1, max_length=300)
    quantity: int = Field(..., gt=0)
    unit_price: float = Field(..., gt=0.0)
    line_total: float = Field(..., ge=0.0)

    @field_validator("quantity", mode="before")
    @classmethod
    def _coerce_quantity(cls, v: Any) -> Any:
        if isinstance(v, str):
            num = parse_loose_float(v)
            if not num.is_integer():
                raise ValueError(f"Quantity must be a whole number, got {v!r}")
            return int(num)
        return v

    @field_validator("unit_price", "line_total", mode="before")
    @classmethod
    def _coerce_money(cls, v: Any) -> Any:
        return parse_loose_float(v)


class InvoiceExtraction(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    invoice_number: str = Field(..., min_length=1, pattern=r"^[A-Za-z0-9\-_./]+$")
    vendor_name: str = Field(..., min_length=1, max_length=200)
    invoice_date: date
    line_items: List[LineItem] = Field(..., min_length=1)
    subtotal: float = Field(..., ge=0.0)
    tax_amount: float = Field(..., ge=0.0)
    total_amount: float = Field(..., ge=0.0)
    currency: Literal["USD", "EUR", "GBP"] = "USD"

    @field_validator("invoice_date", mode="before")
    @classmethod
    def _parse_date(cls, v: Any) -> date:
        return parse_loose_date(v)

    @field_validator("subtotal", "tax_amount", "total_amount", mode="before")
    @classmethod
    def _parse_amounts(cls, v: Any) -> float:
        return parse_loose_float(v)

    @field_validator("currency", mode="before")
    @classmethod
    def _normalize_currency(cls, v: Any) -> Any:
        if isinstance(v, str):
            key = v.strip().upper()
            if key in _CURRENCY_SYMBOLS:
                return _CURRENCY_SYMBOLS[key]
            for sym, code in _CURRENCY_SYMBOLS.items():
                if sym in v:
                    return code
        return v

    @model_validator(mode="after")
    def _verify_totals_reconcile(self) -> "InvoiceExtraction":
        items_sum = round(sum(item.line_total for item in self.line_items), 2)
        expected_total = round(items_sum + self.tax_amount, 2)
        if abs(expected_total - self.total_amount) > 0.02:
            raise ValueError(
                f"Reconciliation mismatch: sum(line_items)={items_sum:.2f} + "
                f"tax={self.tax_amount:.2f} = {expected_total:.2f}, "
                f"but total_amount={self.total_amount:.2f} (tolerance 0.02)"
            )
        return self


class ReflectionStep(BaseModel):
    attempt: int
    error_diffs: List[str]
    corrective_prompt_preview: str


class ExtractionResult(BaseModel):
    validated_data: Optional[InvoiceExtraction] = None
    attempts_used: int = Field(..., ge=0)
    error_log: List[str] = Field(default_factory=list)
    reflection_steps: List[ReflectionStep] = Field(default_factory=list)
    execution_status: Literal["SUCCESS", "REPAIRED_VIA_REFLECTION", "DLQ_FAILED"]
    reconciled: bool = False
    raw_payload: Optional[str] = None
    dlq_path: Optional[str] = None
