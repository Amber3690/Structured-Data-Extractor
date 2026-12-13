from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any, List, Optional, Tuple

from json_repair import repair_json
from pydantic import ValidationError

from src.schemas import InvoiceExtraction


def format_validation_diffs(exc: ValidationError) -> List[str]:
    diffs: List[str] = []
    for err in exc.errors():
        loc = " -> ".join(str(part) for part in err.get("loc", ())) or "<root>"
        msg = err.get("msg", "Invalid value")
        diffs.append(f"{loc}: {msg}")
    return diffs


def build_reflection_prompt(
    raw_context: str,
    previous_payload: str,
    error_diffs: List[str],
    max_context_chars: int = 800,
    max_payload_chars: int = 1200,
) -> str:
    clipped_context = raw_context[:max_context_chars]
    if len(raw_context) > max_context_chars:
        clipped_context += " ... [truncated]"

    clipped_payload = previous_payload[:max_payload_chars]
    if len(previous_payload) > max_payload_chars:
        clipped_payload += " ... [truncated]"

    diffs_text = "\n".join(f"- {d}" for d in error_diffs) or "- Schema validation failed"
    return (
        "Your previous JSON extraction failed strict Pydantic v2 validation.\n"
        f"Validation Errors:\n{diffs_text}\n\n"
        f"Previous Payload:\n{clipped_payload}\n\n"
        f"Source Document Excerpt:\n{clipped_context}\n\n"
        "Return ONLY valid JSON matching InvoiceExtraction with accurate line items, "
        "tax_amount, and total_amount so line items + tax equal total_amount within 0.02."
    )


def try_heuristic_repair(raw_text: str) -> Tuple[Optional[InvoiceExtraction], Optional[str]]:
    if not raw_text or not raw_text.strip():
        return None, "Empty payload for heuristic repair"
    try:
        repaired_str = repair_json(raw_text)
        parsed = json.loads(repaired_str)
        if not isinstance(parsed, dict):
            return None, "Repaired JSON root was not an object"
        model = InvoiceExtraction.model_validate(parsed)
        return model, None
    except Exception as exc:
        return None, f"Heuristic repair failed: {type(exc).__name__}: {exc}"


def write_dlq_record(
    dlq_dir: str | Path,
    source_label: str,
    raw_text: str,
    error_log: List[str],
    last_payload: Optional[str] = None,
) -> str:
    target_dir = Path(dlq_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    dlq_file = target_dir / "dead_letter_queue.jsonl"

    record: dict[str, Any] = {
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "source": source_label,
        "errors": error_log,
        "last_payload": last_payload,
        "raw_excerpt": raw_text[:1000],
    }
    with dlq_file.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + "\n")
    return str(dlq_file)
