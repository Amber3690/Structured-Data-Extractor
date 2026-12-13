from __future__ import annotations

import json
from pathlib import Path

from pydantic import ValidationError
import pytest

from src.extractor import SchemaExtractor, extract_text_from_pdf_bytes
from src.schemas import InvoiceExtraction


def test_golden_document_extraction() -> None:
    pdf_bytes = Path("samples/invoice_messy.pdf").read_bytes()
    extracted_text = extract_text_from_pdf_bytes(pdf_bytes)
    assert "INV-2026-089" in extracted_text

    payload = json.dumps({
        "invoice_number": "INV-2026-089",
        "vendor_name": "Cascadia Supply & Telemetry Co.",
        "invoice_date": "14th of Oct, 2026",
        "line_items": [
            {"description": "Industrial Edge Sensor", "quantity": 2, "unit_price": "$145.00", "line_total": "$290.00"},
            {"description": "Shielded Cat6A Patch Kit", "quantity": 3, "unit_price": "$35.00", "line_total": "$105.00"},
        ],
        "subtotal": "$395.00",
        "tax_amount": "$33.58",
        "total_amount": "$428.58",
        "currency": "USD",
    })

    async def _golden_llm(prompt: str, sys_msg: str, attempt: int) -> str:
        return payload

    extractor = SchemaExtractor(completion_fn=_golden_llm)
    result = extractor.extract_sync(extracted_text, max_retries=3)

    assert result.execution_status == "SUCCESS"
    assert result.attempts_used == 1
    assert result.error_log == []
    assert result.reconciled is True
    assert result.validated_data is not None
    assert str(result.validated_data.invoice_date) == "2026-10-14"
    assert result.validated_data.total_amount == pytest.approx(428.58)


def test_schema_constraint_assertions() -> None:
    with pytest.raises(ValidationError):
        InvoiceExtraction(
            invoice_number="INV-BAD-QTY",
            vendor_name="Test Vendor",
            invoice_date="2026-10-14",
            line_items=[{"description": "Widget", "quantity": 0, "unit_price": 10.0, "line_total": 0.0}],
            subtotal=0.0,
            tax_amount=0.0,
            total_amount=0.0,
            currency="USD",
        )

    with pytest.raises(ValidationError):
        InvoiceExtraction(
            invoice_number="INV-NEG-TOTAL",
            vendor_name="Test Vendor",
            invoice_date="2026-10-14",
            line_items=[{"description": "Widget", "quantity": 1, "unit_price": 50.0, "line_total": 50.0}],
            subtotal=50.0,
            tax_amount=0.0,
            total_amount=-50.0,
            currency="USD",
        )


def test_cross_field_reconciliation_check() -> None:
    with pytest.raises(ValidationError):
        InvoiceExtraction(
            invoice_number="INV-MISMATCH",
            vendor_name="Test Vendor",
            invoice_date="2026-10-14",
            line_items=[{"description": "Sensor", "quantity": 1, "unit_price": 100.0, "line_total": 100.0}],
            subtotal=100.0,
            tax_amount=10.0,
            total_amount=150.0,
            currency="USD",
        )
