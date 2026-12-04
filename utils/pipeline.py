"""End-to-end submission pipeline, kept outside app.py so it can be tested
and later moved behind a FastAPI/Celery worker without touching the UI."""
import os

from utils import storage
from utils.ai_engine import analyze_documents_with_ai
from utils.db import check_duplicate_vendor, fetch_blacklist, save_vendor_record, update_vendor_evidence
from utils.decision import final_status
from utils.extractor import extract_document
from utils.validators import mask_account, normalize_account
from utils.verifier import verify_vendor

DOC_LABELS = ["Business Registration Certificate", "Tax Registration Document", "Bank Proof"]
MIME = {".pdf": "application/pdf", ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg"}

# Stages reported to the optional progress callback, in order.
STAGES = ["read", "verify", "ai", "save"]


def process_submission(company_name, tax_id, company_address, bank_name, entity_type,
                       account_number, ifsc, business_doc, tax_doc, bank_doc, api_key="",
                       *, progress=None):
    """Run one submission end to end.

    progress: optional callable(stage) called as each stage in STAGES starts, and
    with "done" at the end, so a UI can show live progress. Errors raised by the
    callback are ignored: progress display must never break a submission.
    """
    def step(stage):
        if progress:
            try:
                progress(stage)
            except Exception:  # noqa: BLE001
                pass

    company_name, bank_name = company_name.strip(), bank_name.strip()
    account_number, ifsc = normalize_account(account_number), (ifsc or "").strip().upper()

    step("read")
    duplicate = check_duplicate_vendor(tax_id, company_name)
    uploads = dict(zip(DOC_LABELS, [business_doc, tax_doc, bank_doc]))
    docs = {label: extract_document(f) for label, f in uploads.items()}
    texts = [docs[label]["text"] for label in DOC_LABELS]

    step("verify")
    report = verify_vendor(
        company_name=company_name, tax_id=tax_id, bank_name=bank_name,
        business_text=texts[0], tax_text=texts[1], bank_text=texts[2],
        company_address=company_address, entity_type=entity_type,
        account_number=account_number, ifsc=ifsc, docs=docs, blacklist=fetch_blacklist(),
    )

    # Documents OCR could not read go to Gemini as files (multimodal fallback).
    attachments = [
        (d["filename"], d["bytes"],
         MIME.get(os.path.splitext(d["filename"])[1].lower(), "application/octet-stream"))
        for d in docs.values() if d["error"] and d["bytes"] and "MB limit" not in d["error"]
    ]
    step("ai")
    ai_report = analyze_documents_with_ai(
        company_name=company_name, tax_id=tax_id, bank_name=bank_name,
        company_address=company_address, business_text=texts[0], tax_text=texts[1],
        bank_text=texts[2], api_key=api_key, entity_type=entity_type,
        rule_checks=report["checks"], attachments=attachments,
    )

    status, extra_issues = final_status(report["status"], ai_report, duplicate)
    issues = report["issues"] + extra_issues

    step("save")
    record_id = save_vendor_record(
        company_name=company_name, tax_id=tax_id, company_address=company_address,
        bank_name=bank_name, status=status, risk_score=ai_report.get("risk_score", "N/A"),
        executive_summary=ai_report.get("executive_summary") or "Standard rule verification performed.",
        issues=issues, entity_type=entity_type,
        account_masked=mask_account(account_number) if account_number else None,
        account_encrypted=storage.encrypt_text(account_number) if account_number else None,
        ifsc=ifsc or None, ai_recommendation=ai_report.get("recommendation"),
        ai_findings=ai_report.get("findings", []), rule_checks=report["checks"],
    )
    evidence = {label: storage.save_evidence(record_id, label, d["filename"], d["bytes"], d["sha256"])
                for label, d in docs.items() if d["bytes"]}
    update_vendor_evidence(record_id, evidence)
    step("done")

    return {"record_id": record_id, "status": status, "rule_status": report["status"],
            "report": report, "issues": issues, "ai_report": ai_report,
            "duplicate": duplicate, "docs": docs}
