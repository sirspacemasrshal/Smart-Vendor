"""Combine rule-engine and AI outcomes. The AI can only make things stricter."""

SEVERITY = {"Approved": 0, "Review": 1, "Pending": 2, "Rejected": 3}


def final_status(rule_status: str, ai_report: dict, duplicate: dict = None):
    """Return (status, extra_issues)."""
    status = rule_status
    extra = []

    if duplicate:
        kind = duplicate.get("kind")
        if kind == "exact_gstin":
            extra.append(f"Duplicate: GSTIN already registered as record #{duplicate['id']} "
                         f"({duplicate['company_name']}, status {duplicate['status']}).")
            status = _max(status, "Review")
        elif kind == "branch":
            extra.append(f"Same PAN as record #{duplicate['id']} with a different GSTIN — "
                         "likely a new branch / multi-state registration. Confirm with the vendor.")
            status = _max(status, "Review")
        elif kind == "name_only":
            extra.append(f"Company name matches record #{duplicate['id']} but the PAN differs — "
                         "possible impersonation.")
            status = _max(status, "Review")

    if ai_report.get("status") == "Success":
        if ai_report.get("injection_suspected"):
            extra.append("AI: document text appears to contain instructions aimed at the auditor "
                         "(prompt-injection attempt).")
            status = _max(status, "Review")
        if ai_report.get("risk_score") == "HIGH" or ai_report.get("recommendation") in ("REJECTED", "REVIEW REQUIRED"):
            if status == "Approved":
                extra.append(f"AI flagged risk {ai_report.get('risk_score')} / "
                             f"{ai_report.get('recommendation')} — escalated for human review.")
            status = _max(status, "Review")
    return status, extra


def _max(a, b):
    return a if SEVERITY[a] >= SEVERITY[b] else b
