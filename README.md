# Resilient Unstructured Data Extraction & Pydantic Validation Pipeline

A Python 3.11+ extraction and validation pipeline (`structured-data-extractor`) that parses unstructured PDF and HTML invoices/contracts into **Pydantic v2** models with reflection self-healing, `json_repair` fallback, and Dead-Letter Queue (DLQ) logging.

## Architecture & Data Flow

```mermaid
flowchart LR
    A[Ingest PDF / HTML / Text] --> B[Extract Text: pypdf / BeautifulSoup]
    B --> C[Stage 1: Constrained LLM Decoding]
    C --> D{Pydantic v2 Validation Gate}
    D -->|Valid & Reconciled| E[Validated InvoiceExtraction -> UI]
    D -->|ValidationError| F{Retries Left?}
    F -->|Yes| G[Stage 2: Reflection Loop with Error Diffs]
    G --> C
    F -->|No| H[Stage 3: json_repair Fallback]
    H -->|Valid| E
    H -->|Invalid| I[Dead-Letter Queue JSONL -> DLQ_FAILED]
```

## Schema Contract (`src/schemas.py`)
- `LineItem`: `description` (`str`), `quantity` (`int > 0`), `unit_price` (`float > 0.0`), `line_total` (`float >= 0.0`).
- `InvoiceExtraction`: `invoice_number` (`str`), `vendor_name` (`str`), `invoice_date` (`date`), `line_items` (`List[LineItem]`), `subtotal` (`float >= 0.0`), `tax_amount` (`float >= 0.0`), `total_amount` (`float >= 0.0`), `currency` (`Literal["USD", "EUR", "GBP"]`).
- Reconciliation (`@model_validator(mode="after")`): Checks `abs((sum(item.line_total) + tax_amount) - total_amount) <= 0.02`.

## Setup & Commands
```bash
uv python pin 3.11
uv sync
.venv/Scripts/pytest.exe -v
.venv/Scripts/streamlit.exe run src/app.py
```

## AI Audit Log Summary
See `ai_prompt_log.md` for pre-validation date/currency coercion, bounded reflection diffs, and deterministic DLQ routing.
