from __future__ import annotations

import json
from pathlib import Path
import sys

_ROOT = str(Path(__file__).resolve().parent.parent)
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from dotenv import load_dotenv
import streamlit as st

from src.extractor import (
    SchemaExtractor,
    extract_text_from_html,
    extract_text_from_pdf_bytes,
)

load_dotenv()

st.set_page_config(page_title="Resilient Schema Extractor", layout="wide")
st.title("Resilient Unstructured Data Extraction & Validation")
st.caption("Pydantic v2 schema enforcement, reflection self-correction loop, heuristic JSON repair, and DLQ fallback.")

if "raw_doc_text" not in st.session_state:
    st.session_state.raw_doc_text = Path("samples/vendor_contract.html").read_text(encoding="utf-8")
if "source_label" not in st.session_state:
    st.session_state.source_label = "vendor_contract.html"
if "last_result" not in st.session_state:
    st.session_state.last_result = None

with st.sidebar:
    st.header("Pipeline Controls")
    model_name = st.selectbox("Model", ["gpt-4o-mini", "gpt-4o"], index=0)
    enable_reflection = st.toggle("Enable Reflection Self-Correction Loop", value=True)
    max_retries = st.slider("Max Reflection Retries", min_value=1, max_value=4, value=3)
    st.divider()
    st.subheader("Quick Samples")
    if st.button("Load Messy PDF Sample", use_container_width=True):
        pdf_bytes = Path("samples/invoice_messy.pdf").read_bytes()
        st.session_state.raw_doc_text = extract_text_from_pdf_bytes(pdf_bytes)
        st.session_state.source_label = "invoice_messy.pdf"
        st.rerun()
    if st.button("Load Vendor HTML Sample", use_container_width=True):
        html_raw = Path("samples/vendor_contract.html").read_text(encoding="utf-8")
        st.session_state.raw_doc_text = extract_text_from_html(html_raw)
        st.session_state.source_label = "vendor_contract.html"
        st.rerun()

uploaded = st.file_uploader("Upload PDF or HTML/Text file", type=["pdf", "html", "htm", "txt"])
if uploaded is not None:
    if uploaded.name.lower().endswith(".pdf"):
        st.session_state.raw_doc_text = extract_text_from_pdf_bytes(uploaded.getvalue())
    else:
        decoded = uploaded.getvalue().decode("utf-8", errors="replace")
        if "<html" in decoded.lower() or "<table" in decoded.lower():
            st.session_state.raw_doc_text = extract_text_from_html(decoded)
        else:
            st.session_state.raw_doc_text = decoded
    st.session_state.source_label = uploaded.name

raw_input = st.text_area(
    "Raw Unstructured Document / Extracted Text",
    value=st.session_state.raw_doc_text,
    height=220,
)
st.session_state.raw_doc_text = raw_input

col_run, col_sim = st.columns([1, 1])
with col_run:
    run_clicked = st.button("Run Extraction", type="primary", use_container_width=True)
with col_sim:
    sim_clicked = st.button("Simulate Edge Case Failure (DLQ)", use_container_width=True)

if run_clicked:
    extractor = SchemaExtractor(model=model_name)
    st.session_state.last_result = extractor.extract_sync(
        raw_text=st.session_state.raw_doc_text,
        max_retries=max_retries,
        enable_reflection=enable_reflection,
        source_label=st.session_state.source_label,
    )

if sim_clicked:
    async def _bad_payload(prompt: str, sys_msg: str, attempt: int) -> str:
        return '{"invoice_number": "BAD-000", "vendor_name": "", "invoice_date": "not-a-date", "line_items": [], "subtotal": -10, "tax_amount": 5, "total_amount": 9999, "currency": "JPY"}'

    sim_extractor = SchemaExtractor(model=model_name, completion_fn=_bad_payload)
    st.session_state.last_result = sim_extractor.extract_sync(
        raw_text="CORRUPTED STREAM // INVALID TOTALS & MISSING ITEMS",
        max_retries=max_retries,
        enable_reflection=enable_reflection,
        source_label="simulated_edge_case.txt",
    )

res = st.session_state.last_result
if res is not None:
    st.subheader("Extraction & Reconciliation Status")
    m1, m2, m3 = st.columns(3)
    m1.metric("Execution Status", res.execution_status)
    m2.metric("Attempts Used", res.attempts_used)
    m3.metric("Reconciled", "PASS" if res.reconciled else "FAIL")

    if res.reconciled:
        st.success("Reconciliation Check PASSED: sum(line_items) + tax_amount matches total_amount within $0.02.")
    else:
        st.error("Reconciliation / Validation FAILED: routed to Dead-Letter Queue (DLQ) without crashing.")

    left_col, right_col = st.columns(2)
    with left_col:
        st.markdown("### Raw Input Excerpt")
        st.code(st.session_state.raw_doc_text[:2500] or "<empty>", language="text")
    with right_col:
        st.markdown("### Validated Pydantic Payload")
        if res.validated_data is not None:
            st.json(json.loads(res.validated_data.model_dump_json()))
        else:
            st.warning("No validated InvoiceExtraction object produced.")
            if res.dlq_path:
                st.caption(f"DLQ record written to: `{res.dlq_path}`")

    st.markdown("### Audit, Reflection & Error Log")
    if res.reflection_steps:
        for step in res.reflection_steps:
            with st.expander(f"Reflection after Attempt {step.attempt} ({len(step.error_diffs)} error diff(s))"):
                st.write("**Error Diffs:**", step.error_diffs)
                st.code(step.corrective_prompt_preview, language="text")
    if res.error_log:
        for err in res.error_log:
            st.text(f"• {err}")
    elif not res.reflection_steps:
        st.info("Zero validation errors recorded.")
