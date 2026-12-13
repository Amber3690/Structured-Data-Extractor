from __future__ import annotations

import json
from pathlib import Path

from src.extractor import SchemaExtractor


def test_reflection_loop_success(tmp_path: Path) -> None:
    bad_first = json.dumps({
        "invoice_number": "INV-REFLECT-1",
        "vendor_name": "Reflective Goods Inc.",
        "invoice_date": "10/14/2026",
        "line_items": [{"description": "Cable", "quantity": 2, "unit_price": 25.0, "line_total": 50.0}],
        "subtotal": 50.0,
        "tax_amount": 5.0,
        "total_amount": 999.0,
        "currency": "USD",
    })
    fixed_second = json.dumps({
        "invoice_number": "INV-REFLECT-1",
        "vendor_name": "Reflective Goods Inc.",
        "invoice_date": "2026-10-14",
        "line_items": [{"description": "Cable", "quantity": 2, "unit_price": 25.0, "line_total": 50.0}],
        "subtotal": 50.0,
        "tax_amount": 5.0,
        "total_amount": 55.0,
        "currency": "USD",
    })

    async def _flaky_llm(prompt: str, sys_msg: str, attempt: int) -> str:
        return bad_first if attempt == 1 else fixed_second

    extractor = SchemaExtractor(completion_fn=_flaky_llm)
    result = extractor.extract_sync(
        raw_text="Cable x2 @ $25 + $5 tax = $55",
        max_retries=3,
        enable_reflection=True,
        dlq_dir=str(tmp_path),
    )

    assert result.execution_status == "REPAIRED_VIA_REFLECTION"
    assert result.attempts_used == 2
    assert result.reconciled is True
    assert len(result.reflection_steps) == 1
    assert result.validated_data is not None
    assert result.validated_data.total_amount == 55.0


def test_dlq_routing_on_hard_failures(tmp_path: Path) -> None:
    async def _nonsense_llm(prompt: str, sys_msg: str, attempt: int) -> str:
        return "%%% NOT VALID JSON AT ALL // CORRUPTED STREAM %%%"

    extractor = SchemaExtractor(completion_fn=_nonsense_llm)
    result = extractor.extract_sync(
        raw_text="Unreadable scan artifact noise",
        max_retries=3,
        enable_reflection=True,
        source_label="bad_scan.pdf",
        dlq_dir=str(tmp_path),
    )

    assert result.execution_status == "DLQ_FAILED"
    assert result.attempts_used == 4
    assert result.validated_data is None
    assert result.reconciled is False
    assert result.dlq_path is not None
    dlq_file = Path(result.dlq_path)
    assert dlq_file.exists()
    lines_out = dlq_file.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines_out) == 1
    record = json.loads(lines_out[0])
    assert record["source"] == "bad_scan.pdf"
    assert len(record["errors"]) >= 1
