# AI Prompt & Audit Log — `structured-data-extractor`

## 1. Initial Generation Prompt
> "You are a Staff AI Systems Engineer specializing in reliable programmatic LLM integration. I need an automated, fault-tolerant unstructured data extractor in Python 3.11+ that parses raw PDF text or HTML documents into strictly validated Pydantic v2 models with `LineItem` and `InvoiceExtraction`, a cross-field `@model_validator(mode="after")` reconciliation check (within `0.02` tolerance), `extract_with_retry` with Stage 1 constrained decoding, Stage 2 reflection loop with `err['loc']` and `err['msg']` diffs, and Stage 3 `json_repair` / Dead-Letter Queue (DLQ) fallback."

## 2. Technical Audit & Fixes Applied
1. **Date & Type Coercion Fragility (`src/schemas.py`)**:
   - *Issue*: Raw invoice dates such as `"14th of Oct, 2026"` and currency strings like `"$290.00"` fail strict parsing if passed straight to Pydantic.
   - *Fix*: Added `mode="before"` hooks (`parse_loose_date` and `parse_loose_float`) while keeping strict post-coercion field bounds and reconciliation checks.
2. **Context Stuffing & Token Bloat (`src/fallback.py`)**:
   - *Issue*: Re-sending full multi-page documents on every retry bloats context tokens and dilutes error focus.
   - *Fix*: Extracted `loc -> msg` error diffs and bounded `build_reflection_prompt` context/payload lengths.
3. **Silent Failure vs. Deterministic DLQ (`src/extractor.py`, `src/fallback.py`)**:
   - *Issue*: Returning half-empty or all-`None` models hides corrupted records downstream.
   - *Fix*: Routed irrecoverable payloads to `dead_letter_queue.jsonl` with `execution_status="DLQ_FAILED"` and `validated_data=None`.
