from __future__ import annotations

import asyncio
import concurrent.futures
from io import BytesIO
import json
import os
from typing import Any, Awaitable, Callable, Dict, List, Optional

from bs4 import BeautifulSoup
import instructor
from openai import AsyncOpenAI
from pydantic import ValidationError
from pypdf import PdfReader

from src.fallback import (
    build_reflection_prompt,
    format_validation_diffs,
    try_heuristic_repair,
    write_dlq_record,
)
from src.schemas import ExtractionResult, InvoiceExtraction, ReflectionStep

CompletionFn = Callable[[str, Optional[str], int], Awaitable[str]]


def extract_text_from_pdf_bytes(pdf_bytes: bytes) -> str:
    reader = PdfReader(BytesIO(pdf_bytes))
    pages: List[str] = []
    for idx, page in enumerate(reader.pages, start=1):
        txt = (page.extract_text() or "").strip()
        if txt:
            pages.append(f"--- Page {idx} ---\n{txt}")
    return "\n\n".join(pages)


def extract_text_from_html(html_content: str) -> str:
    soup = BeautifulSoup(html_content, "html.parser")
    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()
    text = soup.get_text(separator="\n")
    lines_out = [ln.strip() for ln in text.splitlines() if ln.strip()]
    return "\n".join(lines_out)


class SchemaExtractor:
    def __init__(
        self,
        model: str = "gpt-4o-mini",
        api_key: Optional[str] = None,
        completion_fn: Optional[CompletionFn] = None,
    ) -> None:
        self.model = model
        self.api_key = api_key or os.getenv("OPENAI_API_KEY")
        self._completion_fn = completion_fn
        self._client: Optional[AsyncOpenAI] = None
        self._instructor_client: Any = None

    def _get_clients(self) -> tuple[AsyncOpenAI, Any]:
        if self._client is None:
            self._client = AsyncOpenAI(api_key=self.api_key)
            self._instructor_client = instructor.from_openai(self._client)
        return self._client, self._instructor_client

    async def _call_constrained_llm(
        self,
        prompt: str,
        system_instruction: str,
        attempt: int,
    ) -> str:
        if self._completion_fn is not None:
            return await self._completion_fn(prompt, system_instruction, attempt)

        client, instructor_client = self._get_clients()
        try:
            resp = await instructor_client.chat.completions.create(
                model=self.model,
                response_model=InvoiceExtraction,
                messages=[
                    {"role": "system", "content": system_instruction},
                    {"role": "user", "content": prompt},
                ],
                max_retries=0,
            )
            return resp.model_dump_json()
        except Exception:
            raw_resp = await client.chat.completions.create(
                model=self.model,
                response_format={"type": "json_object"},
                messages=[
                    {"role": "system", "content": system_instruction},
                    {"role": "user", "content": prompt},
                ],
            )
            return raw_resp.choices[0].message.content or "{}"

    async def extract_with_retry(
        self,
        raw_text: str,
        max_retries: int = 3,
        enable_reflection: bool = True,
        source_label: str = "document",
        dlq_dir: str = "dlq",
    ) -> ExtractionResult:
        system_msg = (
            "You are a precision data extraction engine. Extract structured invoice fields "
            "into JSON with invoice_number, vendor_name, invoice_date, line_items "
            "[{description, quantity, unit_price, line_total}], subtotal, tax_amount, "
            "total_amount, and currency (USD, EUR, or GBP)."
        )
        current_prompt = (
            "Extract a complete InvoiceExtraction JSON object from the following text:\n\n"
            f"{raw_text[:4000]}"
        )
        error_log: List[str] = []
        reflection_steps: List[ReflectionStep] = []
        last_payload: Optional[str] = None
        attempts_used = 0

        max_total_attempts = 1 + max(0, max_retries) if enable_reflection else 1

        for attempt in range(1, max_total_attempts + 1):
            attempts_used = attempt
            try:
                payload_str = await self._call_constrained_llm(current_prompt, system_msg, attempt)
                last_payload = payload_str
                parsed_obj: Dict[str, Any] = json.loads(payload_str)
                validated = InvoiceExtraction.model_validate(parsed_obj)
                status = "SUCCESS" if attempt == 1 else "REPAIRED_VIA_REFLECTION"
                return ExtractionResult(
                    validated_data=validated,
                    attempts_used=attempts_used,
                    error_log=error_log,
                    reflection_steps=reflection_steps,
                    execution_status=status,
                    reconciled=True,
                    raw_payload=last_payload,
                )
            except ValidationError as exc:
                diffs = format_validation_diffs(exc)
                err_summary = f"Attempt {attempt} ValidationError: " + "; ".join(diffs)
                error_log.append(err_summary)
                if enable_reflection and attempt < max_total_attempts:
                    reflection_prompt = build_reflection_prompt(
                        raw_context=raw_text,
                        previous_payload=last_payload or "",
                        error_diffs=diffs,
                    )
                    reflection_steps.append(
                        ReflectionStep(
                            attempt=attempt,
                            error_diffs=diffs,
                            corrective_prompt_preview=reflection_prompt[:300],
                        )
                    )
                    current_prompt = reflection_prompt
                else:
                    break
            except Exception as exc:
                err_summary = f"Attempt {attempt} {type(exc).__name__}: {exc}"
                error_log.append(err_summary)
                if enable_reflection and attempt < max_total_attempts:
                    reflection_prompt = build_reflection_prompt(
                        raw_context=raw_text,
                        previous_payload=last_payload or "",
                        error_diffs=[err_summary],
                    )
                    reflection_steps.append(
                        ReflectionStep(
                            attempt=attempt,
                            error_diffs=[err_summary],
                            corrective_prompt_preview=reflection_prompt[:300],
                        )
                    )
                    current_prompt = reflection_prompt
                else:
                    break

        if last_payload:
            repaired_model, repair_err = try_heuristic_repair(last_payload)
            if repaired_model is not None:
                return ExtractionResult(
                    validated_data=repaired_model,
                    attempts_used=attempts_used,
                    error_log=error_log,
                    reflection_steps=reflection_steps,
                    execution_status="REPAIRED_VIA_REFLECTION",
                    reconciled=True,
                    raw_payload=last_payload,
                )
            if repair_err:
                error_log.append(repair_err)

        dlq_file = write_dlq_record(
            dlq_dir=dlq_dir,
            source_label=source_label,
            raw_text=raw_text,
            error_log=error_log,
            last_payload=last_payload,
        )
        return ExtractionResult(
            validated_data=None,
            attempts_used=attempts_used,
            error_log=error_log,
            reflection_steps=reflection_steps,
            execution_status="DLQ_FAILED",
            reconciled=False,
            raw_payload=last_payload,
            dlq_path=dlq_file,
        )

    def extract_sync(
        self,
        raw_text: str,
        max_retries: int = 3,
        enable_reflection: bool = True,
        source_label: str = "document",
        dlq_dir: str = "dlq",
    ) -> ExtractionResult:
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(
                self.extract_with_retry(
                    raw_text=raw_text,
                    max_retries=max_retries,
                    enable_reflection=enable_reflection,
                    source_label=source_label,
                    dlq_dir=dlq_dir,
                )
            )
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            fut = pool.submit(
                asyncio.run,
                self.extract_with_retry(
                    raw_text=raw_text,
                    max_retries=max_retries,
                    enable_reflection=enable_reflection,
                    source_label=source_label,
                    dlq_dir=dlq_dir,
                ),
            )
            return fut.result()
