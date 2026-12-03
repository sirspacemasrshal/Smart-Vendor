"""Deterministic compliance engine.

Status precedence (worst wins): Rejected > Pending > Review > Approved
  * Rejected – a hard official-source failure (inactive GSTIN, blacklisted,
               bank says the account belongs to someone else, ...).
  * Pending  – one or more documents could not be read.
  * Review   – something needs a human look.
  * Approved – every check passed.
"""
import re
from datetime import date

from utils import gov_verify as gov
from utils import validators as v

ICONS = {"pass": "✅ Pass", "fail": "❌ Fail", "warn": "⚠️ Warning", "skipped": "⏭️ Skipped"}
SEVERITY = {"Approved": 0, "Review": 1, "Pending": 2, "Rejected": 3}
BANK_PROOF_MAX_AGE_DAYS = 90

# Dates on these lines say when the PDF was printed/downloaded, not when the bank
# issued it, so they must not make a stale letter look fresh.
_NON_ISSUE_DATE_LINE = re.compile(
    r"\b(printed|downloaded|generated|exported|accessed|viewed)\b", re.IGNORECASE)

_MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}


class _Report:
    def __init__(self):
        self.status = "Approved"
        self.checks = []
        self.issues = []
        self.external = []

    def add(self, name, outcome, details, escalate_to=None):
        self.checks.append({"Check": name, "Status": ICONS[outcome], "Details": details})
        if outcome in ("fail", "warn"):
            self.issues.append(f"{name}: {details}")
        if escalate_to:
            self.escalate(escalate_to)

    def add_external(self, res, fail_status="Review", warn_status="Review"):
        self.external.append(res)
        escalate = {"fail": fail_status, "warn": warn_status}.get(res["status"])
        self.add(res["check"], res["status"], res["details"], escalate)

    def escalate(self, status):
        if SEVERITY[status] > SEVERITY[self.status]:
            self.status = status

    def as_dict(self):
        return {"status": self.status, "checks": self.checks,
                "issues": self.issues, "external": self.external}


def extract_dates(text):
    """Find plausible dates in OCR text (dd/mm/yyyy, dd-Mon-yyyy, yyyy-mm-dd)."""
    found = []
    text = text or ""
    for d, m, y in re.findall(r"\b(\d{1,2})[/\-.](\d{1,2})[/\-.](\d{4})\b", text):
        found.append((int(y), int(m), int(d)))
    for y, m, d in re.findall(r"\b(\d{4})-(\d{1,2})-(\d{1,2})\b", text):
        found.append((int(y), int(m), int(d)))
    for d, mon, y in re.findall(r"\b(\d{1,2})[\s\-]([A-Za-z]{3})[A-Za-z]*[\s\-,]+(\d{4})\b", text):
        if mon.lower()[:3] in _MONTHS:
            found.append((int(y), _MONTHS[mon.lower()[:3]], int(d)))
    # "December 3, 2026" / "Dec 03 2026"
    for mon, d, y in re.findall(r"\b([A-Za-z]{3})[A-Za-z]*\.?\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(\d{4})\b", text):
        if mon.lower()[:3] in _MONTHS:
            found.append((int(y), _MONTHS[mon.lower()[:3]], int(d)))
    out = []
    for y, m, d in found:
        try:
            out.append(date(y, m, d))
        except ValueError:
            continue
    return out


def _proprietor_name(gst_text):
    m = re.search(r"(?:name of (?:the )?proprietor|proprietor(?:'s)? name|proprietor"
                  r"|legal name(?: of (?:the )?business)?)\s*[:\-]?\s*([A-Za-z .]{3,60})",
                  gst_text or "", re.IGNORECASE)
    return m.group(1).strip() if m else None


def verify_vendor(
    company_name: str,
    tax_id: str,
    bank_name: str,
    business_text: str,
    tax_text: str,
    bank_text: str,
    company_address: str = "",
    entity_type: str = "Private Limited",
    account_number: str = "",
    ifsc: str = "",
    docs: dict = None,
    blacklist: list = None,
    today: date = None,
) -> dict:
    """Run all deterministic and (optionally) live registry checks."""
    r = _Report()
    docs = docs or {}
    today = today or date.today()
    gstin = v.normalize_gstin(tax_id)
    texts = {"Business Registration Certificate": business_text,
             "Tax Registration Document": tax_text, "Bank Proof": bank_text}

    # 1. Readability ------------------------------------------------------
    unreadable = []
    for label, text in texts.items():
        err = (docs.get(label) or {}).get("error")
        if err or not (text or "").strip():
            unreadable.append(label)
            r.add(f"Readability — {label}", "fail", err or "No readable text extracted.", "Pending")
    if not unreadable:
        r.add("Document readability", "pass", "All three documents produced readable text.")
    for label, meta in docs.items():
        if meta and meta.get("truncated"):
            r.add(f"Page limit — {label}", "warn",
                  f"Only the first {meta.get('pages_read')} pages were read.")

    # 2. GSTIN format + checksum -------------------------------------------
    if not v.gstin_format_ok(gstin):
        r.add("GSTIN format", "fail", f"'{tax_id}' is not a valid 15-character GSTIN.", "Review")
        gstin_ok = False
    elif not v.gstin_checksum_ok(gstin):
        expected = v.gstin_check_digit(gstin[:14])
        r.add("GSTIN checksum", "fail",
              f"Check digit is '{gstin[14]}' but should be '{expected}' — likely a typo or a fabricated number.",
              "Review")
        gstin_ok = False
    else:
        r.add("GSTIN format & checksum", "pass", "Format and mod-36 check digit are valid.")
        gstin_ok = True

    # 3. State code vs address --------------------------------------------
    if gstin_ok:
        code, state = v.gstin_state(gstin)
        addr_code = v.detect_state_code_in_text(company_address)
        if state is None:
            r.add("GSTIN state code", "fail", f"State code '{code}' does not exist.", "Review")
        elif addr_code is None:
            r.add("GSTIN state vs address", "warn",
                  f"GSTIN is from {state} ({code}); could not detect a state in the address.", "Review")
        elif addr_code != code:
            r.add("GSTIN state vs address", "fail",
                  f"GSTIN is registered in {state} ({code}) but the address is in "
                  f"{v.GST_STATE_CODES.get(addr_code)} ({addr_code}).", "Review")
        else:
            r.add("GSTIN state vs address", "pass", f"Both point to {state} ({code}).")

    # 4. PAN entity type ---------------------------------------------------
    pan = v.pan_from_gstin(gstin) if gstin_ok else None
    if pan:
        char, kind = v.pan_entity_type(pan)
        allowed = v.ENTITY_PAN_RULES.get(entity_type, set(v.PAN_ENTITY_TYPES))
        if char in allowed:
            r.add("PAN entity type", "pass", f"PAN {pan} → {kind}, consistent with '{entity_type}'.")
        else:
            r.add("PAN entity type", "fail",
                  f"PAN {pan} indicates '{kind or char}', but vendor declared '{entity_type}'.", "Review")

    # 5. Company name across documents (fuzzy) -----------------------------
    for label in ("Business Registration Certificate", "Tax Registration Document"):
        if label in unreadable:
            continue
        found, score = v.name_in_text(company_name, texts[label])
        r.add(f"Company name in {label}", "pass" if found else "fail",
              f"Best match {score:.0f}%." if found else
              f"'{company_name}' not found (best match {score:.0f}%).",
              None if found else "Review")

    # 6. GSTIN in tax document --------------------------------------------
    if "Tax Registration Document" not in unreadable:
        tax_compact = re.sub(r"\s+", "", tax_text or "").upper()
        if gstin and gstin in tax_compact:
            r.add("GSTIN in Tax Document", "pass", "GSTIN appears on the certificate.")
        else:
            r.add("GSTIN in Tax Document", "fail", f"'{gstin}' does not appear on the certificate.", "Review")

    # 7. Bank holder name ---------------------------------------------------
    proprietor = _proprietor_name(tax_text) if entity_type == "Sole Proprietorship" else None
    if "Bank Proof" not in unreadable:
        found, score = v.name_in_text(bank_name, bank_text)
        r.add("Account holder in Bank Proof", "pass" if found else "fail",
              f"Best match {score:.0f}%." if found else
              f"'{bank_name}' not found on the bank proof (best {score:.0f}%).",
              None if found else "Review")
    holder_vs_company = v.name_similarity(bank_name, company_name)
    if holder_vs_company >= 85:
        r.add("Account holder vs company", "pass", f"Match {holder_vs_company:.0f}%.")
    elif entity_type == "Sole Proprietorship" and proprietor and v.name_similarity(bank_name, proprietor) >= 85:
        r.add("Account holder vs proprietor", "pass",
              f"Sole proprietorship: holder matches proprietor '{proprietor}'.")
    elif entity_type == "Sole Proprietorship":
        r.add("Account holder vs company", "warn",
              "Sole proprietorship: holder differs from trade name and proprietor name "
              "could not be read from the GST certificate — confirm manually.", "Review")
    else:
        r.add("Account holder vs company", "fail",
              f"'{bank_name}' does not match '{company_name}' ({holder_vs_company:.0f}%). "
              "Payments to a differently-named account are a diversion risk.", "Review")

    # 8. Bank proof recency ------------------------------------------------
    if "Bank Proof" not in unreadable:
        issue_text = "\n".join(line for line in (bank_text or "").splitlines()
                               if not _NON_ISSUE_DATE_LINE.search(line))
        dates = [d for d in extract_dates(issue_text) if d <= today]
        if not dates:
            r.add("Bank proof recency", "warn", "No issue/statement date found on the bank proof.", "Review")
        else:
            newest = max(dates)
            age = (today - newest).days
            if age > BANK_PROOF_MAX_AGE_DAYS:
                r.add("Bank proof recency", "fail",
                      f"Latest date on the bank proof is {newest:%d %b %Y} ({age} days old; limit "
                      f"{BANK_PROOF_MAX_AGE_DAYS}).", "Review")
            else:
                r.add("Bank proof recency", "pass", f"Dated {newest:%d %b %Y} ({age} days old).")

    # 9. Bank account fields ----------------------------------------------
    account_number = v.normalize_account(account_number)
    ifsc = (ifsc or "").strip().upper()
    if not account_number or not ifsc:
        missing = " and ".join(x for x, val in (("account number", account_number), ("IFSC", ifsc)) if not val)
        r.add("Bank details completeness", "warn",
              f"No {missing} provided — the bank account cannot be verified with the bank (penny drop).",
              "Review")
    if account_number:
        if not v.account_number_ok(account_number):
            r.add("Account number format", "fail", "Account number must be 9–18 digits.", "Review")
        elif account_number not in v.normalize_account(bank_text):
            r.add("Account number on Bank Proof", "warn",
                  f"Account {v.mask_account(account_number)} does not appear on the bank proof.", "Review")
        else:
            r.add("Account number on Bank Proof", "pass", f"{v.mask_account(account_number)} found.")
    if ifsc:
        if not v.ifsc_format_ok(ifsc):
            r.add("IFSC format", "fail", f"'{ifsc}' is not a valid IFSC.", "Review")
        else:
            r.add_external(gov.lookup_ifsc(ifsc.upper()))

    # 10. Document integrity (QR / signatures) ------------------------------
    for label, meta in docs.items():
        if not meta:
            continue
        sig = meta.get("signature") or {}
        if sig.get("valid") is False:
            r.add(f"Digital signature — {label}", "fail", sig.get("detail"), "Review")
        elif sig.get("has_signature"):
            r.add(f"Digital signature — {label}", "pass", sig.get("detail"))
        for payload in meta.get("qr_payloads") or []:
            if gstin and gstin in payload.upper().replace(" ", ""):
                r.add(f"QR code — {label}", "pass", "QR payload contains the GSTIN.")
            else:
                r.add(f"QR code — {label}", "warn",
                      f"QR payload does not contain the GSTIN: {payload[:80]}", "Review")

    # 11. Official registries (Phase 6) -------------------------------------
    if gov.provider_mode() == "off":
        r.add("Official registry verification", "warn",
              "Registry checks are disabled (VERIFICATION_PROVIDER=off); nothing was confirmed "
              "against GST/MCA/PAN/bank records — verify manually.", "Review")
    if gstin_ok:
        r.add_external(gov.verify_gstin_live(gstin, company_name, company_address), fail_status="Rejected")
        r.add_external(gov.verify_pan_live(pan, company_name))
    r.add_external(gov.verify_mca(v.extract_cin(business_text), company_name), fail_status="Rejected")
    if account_number and ifsc:
        r.add_external(gov.penny_drop(account_number, ifsc.upper(),
                                      [company_name, bank_name, proprietor]), fail_status="Rejected")

    # 12. Internal blacklist -------------------------------------------------
    r.add_external(gov.screen_watchlist(company_name, blacklist or [], gstin=gstin), fail_status="Rejected")

    return r.as_dict()
