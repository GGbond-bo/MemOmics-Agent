# -*- coding: utf-8 -*-
"""Executable literature-evidence deep-reading workflow.

Pipeline (deterministic, offline-capable):

    real PDF -> PyMuPDF per-page text -> atomic claim quote lookup on the page
    -> locator/page binding -> DOI verification (True only) -> L1 / L0
    -> versioned evidence artifacts + ExecutionRun receipt

Files written under ``results_dir``:

    pdf_pages.json          page-preserving extracted text (page numbers kept)
    evidence_items.json     per-claim evidence with quote/page/DOI checks
    claims.json             claim-level judgments (evidence_level / source_verified)
    evidence_report.json    deterministic summary report
    workflow.log            human-readable run log (not hashed as an artifact)

The run is registered through :mod:`research_runtime`, so completion is backed
by an ``execution_receipts`` receipt with real hashes.  Re-running with the
same inputs in the same results_dir reproduces byte-identical artifacts;
different inputs must use a fresh results_dir to keep old receipts valid.
"""
from __future__ import annotations

import hashlib
import json
import os
import platform
import re

from memomics.bio_tools import research_runtime
from memomics.bio_tools import source_verifier

WORKFLOW_SCHEMA = "memomics.literature_evidence_workflow.v1"
REPORT_SCHEMA = "memomics.literature_evidence_report.v1"
PAGES_SCHEMA = "memomics.pdf_pages.v1"
EVIDENCE_SCHEMA = "memomics.literature_evidence_items.v1"
CLAIMS_SCHEMA = "memomics.literature_claims.v1"
ARTIFACTS = ("pdf_pages.json", "evidence_items.json", "claims.json", "evidence_report.json")
LOG_NAME = "workflow.log"
_PAGE_RE = re.compile(r"(?:第\s*(\d+)\s*页|\bp(?:age)?\.?\s*(\d+)\b)", re.IGNORECASE)


def _norm_ws(text) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()


def _sha256_file(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _write_json(path: str, payload) -> str:
    text = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False) + "\n"
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)
    return text


def _parse_page(locator: str):
    match = _PAGE_RE.search(locator or "")
    if not match:
        return None
    return int(match.group(1) or match.group(2))


def _extract_pages(pdf_path: str):
    """Extract text per page with PyMuPDF; raises ValueError on unreadable PDF."""
    try:
        import fitz
    except Exception as exc:  # pragma: no cover - PyMuPDF is installed in this env
        raise RuntimeError("PyMuPDF (fitz) is required for literature_evidence_workflow") from exc
    pages = []
    try:
        doc = fitz.open(pdf_path)
    except Exception as exc:
        raise ValueError(f"cannot open PDF: {exc}") from exc
    try:
        for number, page in enumerate(doc, 1):
            try:
                text = page.get_text("text") or ""
            except Exception:
                text = ""
            pages.append({"page": number, "text": text})
    finally:
        doc.close()
    version = str(getattr(fitz, "VersionBind", "") or getattr(fitz, "__version__", "") or "")
    return pages, version


def _resolve_doi(doi: str, title: str, resolver, cache: dict):
    """Return True / False / None for a DOI, caching per workflow call."""
    if not doi:
        return False
    if doi.lower() in cache:
        return cache[doi.lower()]
    raw = None
    try:
        if resolver is None:
            raw = source_verifier.resolve_doi(doi, title)
        else:
            try:
                raw = resolver(doi, title)
            except TypeError:
                raw = resolver(doi)
    except Exception:
        raw = None
    resolved = True if raw is True else (False if raw is False else None)
    cache[doi.lower()] = resolved
    return resolved


def _evaluate_claims(raw_claims, pages, default_doi: str, title: str,
                     resolver):
    if not isinstance(raw_claims, (list, tuple)) or not raw_claims:
        raise ValueError("claims 必须是非空列表")
    normalized_pages = [(page["page"], _norm_ws(page["text"])) for page in pages]
    cache = {}
    evidence_items = []
    claims_out = []
    for index, raw in enumerate(raw_claims, 1):
        if not isinstance(raw, dict):
            raise ValueError(f"claims[{index}] 必须是 JSON 对象")
        text = str(raw.get("text") or "").strip()
        if not text:
            raise ValueError(f"claims[{index}].text 不能为空")
        quote = str(raw.get("quote") or "").strip()
        locator = str(raw.get("locator") or "").strip()
        doi = str(raw.get("doi") or default_doi or "").strip()

        quote_page = None
        quote_matched = False
        if quote:
            needle = _norm_ws(quote)
            if needle:
                for page_no, page_text in normalized_pages:
                    if needle in page_text:
                        quote_page = page_no
                        quote_matched = True
                        break
        expected_page = _parse_page(locator)
        if not locator:
            locator_ok = False
        elif expected_page is not None:
            locator_ok = quote_matched and quote_page == expected_page
        else:
            # Label-only locator (e.g. "Fig. 1") cannot be bound to a page from
            # text extraction alone; accept it only when the quote is real.
            locator_ok = quote_matched

        doi_resolved = _resolve_doi(doi, title, resolver, cache) if doi else False

        reason = ""
        if not quote:
            reason = "缺少原文 quote，不能核实"
        elif not quote_matched:
            reason = "quote 未能在 PDF 原文中回查命中"
        elif not locator:
            reason = "缺少 locator 定位"
        elif expected_page is not None and quote_page != expected_page:
            reason = f"locator 页码 p.{expected_page} 与 quote 所在页 p.{quote_page} 不一致"
        elif doi_resolved is None:
            reason = "DOI 未核实（resolve 返回 None / 网络失败）"
        elif doi_resolved is not True:
            reason = "DOI 未核实（缺失或核实失败）"

        source_verified = bool(quote_matched and locator_ok and doi_resolved is True)
        level = "L1" if source_verified else "L0"
        claim_id = f"claim-{index:04d}"
        evidence_id = f"ev-{index:04d}"
        evidence_items.append({
            "evidence_id": evidence_id,
            "claim_id": claim_id,
            "kind": "literature_quote",
            "source": {
                "type": "pdf",
                "doi": doi or None,
                "locator": locator or None,
                "quote_page": quote_page,
            },
            "quote": quote,
            "validation_status": "verified" if source_verified else "unverified",
            "quote_matched": quote_matched,
            "quote_page": quote_page,
            "expected_page": expected_page,
            "locator_ok": bool(locator_ok),
            "doi_resolved": doi_resolved,
            "evidence_level": level,
            "source_verified": source_verified,
            "review_required": not source_verified,
            "level_cap_reason": reason,
        })
        claims_out.append({
            "claim_id": claim_id,
            "evidence_id": evidence_id,
            "text": text,
            "evidence_level": level,
            "source_verified": source_verified,
            "review_required": not source_verified,
            "doi": doi or None,
            "doi_resolved": doi_resolved,
            "locator": locator or None,
            "quote_page": quote_page,
            "quote_matched": quote_matched,
            "locator_ok": bool(locator_ok),
            "level_cap_reason": reason,
        })
    return evidence_items, claims_out


def run_literature_evidence_workflow(pdf_path: str, claims, results_dir: str, *,
                                     title: str = "", default_doi: str = "",
                                     doi_resolver=None, tool_call_ids=None,
                                     run_id: str = "") -> dict:
    """Run the deep-reading workflow and return a result summary dictionary."""
    pdf_path = os.path.abspath(os.fspath(pdf_path))
    results_dir = os.path.abspath(os.fspath(results_dir))
    if not os.path.isfile(pdf_path):
        raise FileNotFoundError(f"PDF 不存在: {pdf_path}")
    pages, fitz_version = _extract_pages(pdf_path)
    if not pages:
        raise ValueError("PDF 没有任何页面")
    pdf_sha256 = _sha256_file(pdf_path)
    evidence_items, claims_out = _evaluate_claims(
        claims, pages, default_doi, title, doi_resolver)

    page_payload = {"schema": PAGES_SCHEMA, "page_count": len(pages), "pages": pages}
    evidence_payload = {"schema": EVIDENCE_SCHEMA, "items": evidence_items}
    claims_payload = {"schema": CLAIMS_SCHEMA, "claims": claims_out}
    verified = sum(1 for item in claims_out if item["source_verified"])
    report_payload = {
        "schema": REPORT_SCHEMA,
        "workflow": WORKFLOW_SCHEMA,
        "pdf": {"file": os.path.basename(pdf_path), "sha256": pdf_sha256,
                "page_count": len(pages)},
        "summary": {
            "total": len(claims_out),
            "verified_L1": verified,
            "unverified_L0": len(claims_out) - verified,
            "quote_matched": sum(1 for item in claims_out if item["quote_matched"]),
            "doi_verified": sum(1 for item in claims_out if item["doi_resolved"] is True),
        },
        "claims": claims_out,
    }
    payloads = {
        "pdf_pages.json": page_payload,
        "evidence_items.json": evidence_payload,
        "claims.json": claims_payload,
        "evidence_report.json": report_payload,
    }
    calls = [str(x) for x in (tool_call_ids or ["lit-extract-pages", "lit-verify-claims"])]
    if not calls or any(not item.strip() for item in calls):
        raise ValueError("tool_call_ids 必须是非空字符串列表")
    input_digest = hashlib.sha256(
        json.dumps({"pdf_sha256": pdf_sha256, "title": title, "default_doi": default_doi,
                    "claims": claims_out},
                   ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()

    os.makedirs(results_dir, exist_ok=True)
    runtime = research_runtime.ResearchRuntime(results_dir)
    # Fail closed when this results_dir already holds a completed run for a
    # different input: overwriting its artifacts would invalidate old receipts.
    for existing in runtime.runs.values():
        if existing.status == "completed" and existing.params.get("workflow") == WORKFLOW_SCHEMA:
            if existing.params.get("input_digest") != input_digest:
                raise ValueError(
                    "results_dir 已有不同输入的完成回执；请改用新的 results_dir 以保留审计链")

    # Write deterministic artifacts.
    for name in ARTIFACTS:
        _write_json(os.path.join(results_dir, name), payloads[name])
    log_path = os.path.join(results_dir, LOG_NAME)
    with open(log_path, "a", encoding="utf-8", newline="\n") as handle:
        handle.write("literature_evidence_workflow pdf_sha256=%s pages=%d claims=%d verified=%d\n"
                     % (pdf_sha256, len(pages), len(claims_out), verified))

    task_kwargs = {"title": "文献证据深读", "objective": f"核实 {len(claims_out)} 条文献结论的原文与 DOI"}
    task = runtime.create_task(**task_kwargs)
    step = runtime.create_step(task_id=task.task_id, step_id=f"step-{task.task_id}",
                               name="PDF 原文回查 + DOI 核实")
    run_kwargs = {
        "step_id": step.step_id,
        "tool": "literature_evidence_workflow",
        "tool_version": "1.0",
        "command": "literature_evidence_workflow: pymupdf pages + quote/page/doi verification",
        "params": {"workflow": WORKFLOW_SCHEMA, "title": title, "default_doi": default_doi,
                   "claims_count": len(claims_out), "input_digest": input_digest},
        "env": {"python": platform.python_version(), "pymupdf": fitz_version},
        "exit_code": 0,
        "log": LOG_NAME,
        "artifacts": list(ARTIFACTS),
        "tool_call_ids": calls,
        "data_accession": "",
        "data_version": "",
        "input_schema": {"pdf": "file", "claims": "list[claim{text,quote,locator,doi?}]"},
        "output_schema": {"report": REPORT_SCHEMA},
    }
    if run_id:
        run_kwargs["run_id"] = run_id
    run = runtime.create_run(**run_kwargs)
    runtime.start_run(run)
    completed = runtime.complete_run(run)
    return {
        "run_id": completed.run_id,
        "task_id": task.task_id,
        "step_id": step.step_id,
        "receipt_path": completed.receipt_path,
        "execution_proof": completed.has_complete_hashes,
        "output_hash": completed.output_hash,
        "artifacts": {name: os.path.join(results_dir, name) for name in ARTIFACTS},
        "log": log_path,
        "summary": report_payload["summary"],
        "claims": claims_out,
        "evidence_items": evidence_items,
    }


__all__ = ["run_literature_evidence_workflow", "WORKFLOW_SCHEMA", "REPORT_SCHEMA", "ARTIFACTS"]
