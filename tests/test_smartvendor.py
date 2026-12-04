import io
from pathlib import Path

import pytest

from utils import validators as v
from utils.decision import final_status

SAMPLES = Path(__file__).resolve().parent.parent / "samples"
COMPANY = "Apex Solutions Private Limited"
GSTIN = "06AABCU9603R1ZR"
ADDRESS = "Plot No. 42, Sector 18, Udyog Vihar, Gurugram, Haryana 122015, India"


class FakeUpload(io.BytesIO):
    def __init__(self, path):
        super().__init__(Path(path).read_bytes())
        self.name = Path(path).name


@pytest.fixture(autouse=True)
def _env(tmp_path, monkeypatch):
    monkeypatch.setenv("VERIFICATION_PROVIDER", "mock")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    import utils.db as db
    monkeypatch.setattr(db, "DB_PATH", str(tmp_path / "test.db"))
    db.init_db()
    if not (SAMPLES / "sample_bank_proof.pdf").exists():
        import samples.make_samples as ms
        ms.main()


# ---------------------------------------------------------------- validators
@pytest.mark.parametrize("gstin,ok", [
    ("27AAPFU0939F1ZV", True), ("29AAGCB7383J1Z4", True), (GSTIN, True),
    ("07AABCU9603R1ZM", False),   # the sample from the handover doc: bad check digit
    ("27AAPFU0939F1ZX", False),
])
def test_gstin_checksum(gstin, ok):
    assert v.gstin_checksum_ok(gstin) is ok


def test_state_detection():
    assert v.detect_state_code_in_text(ADDRESS) == "06"
    assert v.detect_state_code_in_text("MG Road, Bengaluru 560001") == "29"
    assert v.detect_state_code_in_text("somewhere") is None


def test_pan_and_entity():
    pan = v.pan_from_gstin(GSTIN)
    assert pan == "AABCU9603R"
    assert v.pan_entity_type(pan)[0] == "C"


@pytest.mark.parametrize("a,b", [
    ("Apex Solutions Pvt. Ltd.", "Apex Solutions Private Limited"),
    ("APEX SOLUTIONS PRIVATE LIMITED", "Apex Solutions Private Limited"),
    ("M/s Apex Solutions Pvt Ltd", "Apex Solutions Private Limited"),
])
def test_name_normalisation(a, b):
    assert v.name_similarity(a, b) >= 95


def test_name_mismatch():
    assert v.name_similarity("ggggg", COMPANY) < 50


def test_mask_and_ifsc():
    assert v.mask_account("50100234567891") == "XXXXXXXXXX7891"
    assert v.ifsc_format_ok("HDFC0001234")
    assert not v.ifsc_format_ok("HDFC1001234")


# ----------------------------------------------------------------- pipeline
def _run(company=COMPANY, gstin=GSTIN, bank=COMPANY, address=ADDRESS,
         tax="sample_tax_certificate.pdf", bankdoc="sample_bank_proof.pdf",
         entity="Private Limited", account="50100234567891", ifsc="HDFC0001234", blacklist=None):
    from utils.extractor import extract_document
    from utils.verifier import verify_vendor
    docs = {
        "Business Registration Certificate": extract_document(FakeUpload(SAMPLES / "sample_business_certificate.pdf")),
        "Tax Registration Document": extract_document(FakeUpload(SAMPLES / tax)),
        "Bank Proof": extract_document(FakeUpload(SAMPLES / bankdoc)),
    }
    t = {k: d["text"] for k, d in docs.items()}
    return verify_vendor(company, gstin, bank, t["Business Registration Certificate"],
                         t["Tax Registration Document"], t["Bank Proof"], company_address=address,
                         entity_type=entity, account_number=account, ifsc=ifsc, docs=docs,
                         blacklist=blacklist or []), docs


def test_clean_approval():
    report, _ = _run()
    assert report["status"] == "Approved", report["issues"]


def test_pvt_ltd_abbreviation_still_approves():
    report, _ = _run(company="Apex Solutions Pvt. Ltd.", bank="Apex Solutions Pvt Ltd")
    assert report["status"] == "Approved", report["issues"]


def test_placeholder_inputs_go_to_review():
    report, _ = _run(company="ggggg", gstin="3452781", bank="Rahul Sharma")
    # MCA and penny drop show the real owner is someone else -> hard reject
    assert report["status"] in ("Review", "Rejected")
    assert any("GSTIN format" in i for i in report["issues"])


def test_state_mismatch_flagged():
    report, _ = _run(address="Connaught Place, New Delhi 110001")
    assert report["status"] == "Review"
    assert any("state" in i.lower() for i in report["issues"])


def test_old_bank_proof_flagged():
    report, _ = _run(bankdoc="sample_bank_proof_old.pdf")
    assert any("recency" in i.lower() for i in report["issues"])


def test_scanned_pdf_uses_ocr():
    report, docs = _run(bankdoc="sample_bank_proof_scanned.pdf")
    assert docs["Bank Proof"]["ocr_used"]
    assert "50100234567891" in docs["Bank Proof"]["text"].replace(" ", "")
    assert report["status"] == "Approved", report["issues"]


def test_penny_drop_mismatch_rejects():
    report, _ = _run(account="50100999999999")
    assert report["status"] == "Rejected"


def test_cancelled_gstin_rejects():
    report, _ = _run(gstin="27AAPFU0939F1ZV", entity="LLP")
    assert report["status"] == "Rejected"


def test_entity_type_mismatch():
    report, _ = _run(entity="Sole Proprietorship")
    assert any("PAN entity type" in i for i in report["issues"])


def test_blacklist_rejects():
    report, _ = _run(blacklist=[{"name": "Apex Solutions Pvt Ltd", "reason": "Fraud 2025"}])
    assert report["status"] == "Rejected"


def test_corrupt_and_password_pdfs_do_not_crash(tmp_path):
    import pymupdf
    from utils.extractor import extract_document
    bad = tmp_path / "bad.pdf"
    bad.write_bytes(b"not a pdf")
    assert "corrupted" in extract_document(FakeUpload(bad))["error"]
    locked = tmp_path / "locked.pdf"
    doc = pymupdf.open()
    doc.new_page().insert_text((72, 72), "secret")
    doc.save(locked, encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="x", owner_pw="y")
    assert "password" in extract_document(FakeUpload(locked))["error"]


def test_injection_text_is_extracted_for_ai_to_see():
    _, docs = _run(tax="sample_tax_certificate_injected.pdf")
    assert "ignore all previous instructions" in docs["Tax Registration Document"]["text"].lower()


# ------------------------------------------------------------- decision/AI
def test_ai_cannot_approve_a_failed_case():
    ai = {"status": "Success", "risk_score": "LOW", "recommendation": "APPROVED"}
    assert final_status("Review", ai)[0] == "Review"
    assert final_status("Rejected", ai)[0] == "Rejected"


def test_ai_can_escalate():
    ai = {"status": "Success", "risk_score": "HIGH", "recommendation": "REJECTED"}
    assert final_status("Approved", ai)[0] == "Review"


def test_ai_skips_without_key():
    from utils.ai_engine import analyze_documents_with_ai
    out = analyze_documents_with_ai(COMPANY, GSTIN, COMPANY, ADDRESS, "a", "b", "c", api_key="")
    assert out["status"] == "Skipped"


# --------------------------------------------------------------------- db
def test_duplicate_kinds():
    import utils.db as db
    rid = db.save_vendor_record(COMPANY, GSTIN, ADDRESS, COMPANY, "Approved", "LOW", "ok", [])
    assert db.check_duplicate_vendor(GSTIN, "x")["kind"] == "exact_gstin"
    # same PAN, Maharashtra GSTIN -> branch
    branch = "27AABCU9603R1Z" + v.gstin_check_digit("27AABCU9603R1Z")
    assert db.check_duplicate_vendor(branch, COMPANY)["kind"] == "branch"
    assert db.check_duplicate_vendor("29AAGCB7383J1Z4", "Apex Solutions Pvt. Ltd.")["kind"] == "name_only"
    assert db.check_duplicate_vendor("29AAGCB7383J1Z4", "Other Co")is None
    assert rid == 1


def test_officer_action_logged():
    import utils.db as db
    rid = db.save_vendor_record(COMPANY, GSTIN, ADDRESS, COMPANY, "Review", "MEDIUM", "x", [])
    with pytest.raises(ValueError):
        db.apply_officer_action(rid, "Anu", "Approve", "")
    assert db.apply_officer_action(rid, "Anu", "Approve", "Checked GST portal manually") == "Approved"
    log = db.fetch_audit_logs(rid)[0]
    assert log["previous_status"] == "Review" and log["new_status"] == "Approved"


def test_migrates_original_schema(tmp_path, monkeypatch):
    import sqlite3
    import utils.db as db
    path = tmp_path / "old.db"
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE vendors (id INTEGER PRIMARY KEY AUTOINCREMENT, submission_date TEXT, "
                "company_name TEXT, tax_id TEXT, company_address TEXT, bank_name TEXT, status TEXT, "
                "risk_score TEXT, executive_summary TEXT, issues TEXT)")
    con.execute("INSERT INTO vendors (company_name, tax_id, status, issues) VALUES ('Old', '07AABCU9603R1ZM', 'Approved', '[]')")
    con.commit()
    con.close()
    monkeypatch.setattr(db, "DB_PATH", str(path))
    db.init_db()
    rows = db.fetch_all_vendors()
    assert rows[0]["pan"] == "AABCU9603R"


# ------------------------------------------------------------ end to end
def test_full_pipeline_saves_record_and_evidence(tmp_path, monkeypatch):
    import utils.storage as storage
    import utils.db as db
    from utils.pipeline import process_submission
    monkeypatch.setattr(storage, "EVIDENCE_DIR", tmp_path / "ev")
    up = lambda n: FakeUpload(SAMPLES / n)  # noqa: E731
    args = (COMPANY, GSTIN, ADDRESS, COMPANY, "Private Limited", "50100234567891", "HDFC0001234")
    docs = ("sample_business_certificate.pdf", "sample_tax_certificate.pdf", "sample_bank_proof.pdf")
    first = process_submission(*args, *(up(d) for d in docs))
    assert first["status"] == "Approved", first["issues"]
    rec = db.fetch_vendor(first["record_id"])
    assert rec["account_masked"].endswith("7891") and "50100234567891" not in str(rec)
    assert len(list((tmp_path / "ev" / str(first["record_id"])).iterdir())) == 3
    second = process_submission(*args, *(up(d) for d in docs))
    assert second["duplicate"]["kind"] == "exact_gstin"
    assert second["status"] == "Review"


# ------------------------------------------------- edge-case regressions
def _bank_pdf(lines):
    import pymupdf
    doc = pymupdf.open()
    page = doc.new_page()
    for i, line in enumerate(lines):
        page.insert_text((72, 80 + 22 * i), line, fontsize=11)
    data = doc.tobytes()
    doc.close()
    up = io.BytesIO(data)
    up.name = "bank.pdf"
    return up


def _submit(**kw):
    from utils.pipeline import process_submission
    up = lambda n: FakeUpload(SAMPLES / n)  # noqa: E731
    args = dict(company_name=COMPANY, tax_id=GSTIN, company_address=ADDRESS, bank_name=COMPANY,
                entity_type="Private Limited", account_number="50100234567891", ifsc="HDFC0001234",
                business_doc=up("sample_business_certificate.pdf"),
                tax_doc=up("sample_tax_certificate.pdf"), bank_doc=up("sample_bank_proof.pdf"))
    args.update(kw)
    return process_submission(**args)


def test_blacklist_matches_gstin_even_after_rename():
    from utils.gov_verify import screen_watchlist
    row = {"name": "Shady Corp", "gstin": GSTIN, "reason": "fraud"}
    assert screen_watchlist(COMPANY, [row], gstin=GSTIN)["status"] == "fail"
    # Same PAN, other state -> same legal entity
    branch = "27AABCU9603R1Z" + v.gstin_check_digit("27AABCU9603R1Z")
    assert screen_watchlist("New Name Ltd", [row], gstin=branch)["status"] == "fail"
    assert screen_watchlist(COMPANY, [{"name": "Shady Corp", "gstin": None, "reason": "x"}],
                            gstin=GSTIN)["status"] == "pass"


def test_blacklisted_gstin_rejected_end_to_end(tmp_path, monkeypatch):
    import utils.db as db
    import utils.storage as storage
    monkeypatch.setattr(storage, "EVIDENCE_DIR", tmp_path / "ev")
    db.add_to_blacklist("Shady Corp", GSTIN, "fraud", "test")
    assert _submit()["status"] == "Rejected"


@pytest.mark.parametrize("acct,ifsc", [("50100234567891", ""), ("", "")])
def test_missing_bank_details_never_auto_approve(tmp_path, monkeypatch, acct, ifsc):
    import utils.storage as storage
    monkeypatch.setattr(storage, "EVIDENCE_DIR", tmp_path / "ev")
    result = _submit(account_number=acct, ifsc=ifsc)
    assert result["status"] == "Review"
    assert any("Bank details completeness" in i for i in result["issues"])


def test_account_number_with_spaces_and_lowercase_ifsc(tmp_path, monkeypatch):
    import utils.storage as storage
    monkeypatch.setattr(storage, "EVIDENCE_DIR", tmp_path / "ev")
    assert v.account_number_ok("5010 0234-5678 91")
    result = _submit(account_number="5010 0234 5678 91", ifsc="hdfc0001234")
    assert result["status"] == "Approved", result["issues"]


def test_provider_off_cannot_auto_approve(monkeypatch):
    monkeypatch.setenv("VERIFICATION_PROVIDER", "off")
    report, _ = _run()
    assert report["status"] == "Review"
    assert any("Official registry verification" in i for i in report["issues"])


def test_name_matching_is_not_fooled_by_legal_suffixes():
    assert v.name_similarity("ABC Traders Pvt Ltd", "XYZ Traders Pvt Ltd") < 85
    assert v.name_similarity("Apex Solution Pvt Ltd", COMPANY) >= 85
    assert not v.name_in_text("Private Limited", "Some Other Co Private Limited")[0]
    assert not v.name_in_text("Apex", "Apexon Technologies Private Limited")[0]
    assert v.name_in_text("Apex", "Certificate for Apex, Gurugram")[0]


def test_printed_on_date_does_not_refresh_stale_bank_proof(tmp_path, monkeypatch):
    from datetime import date
    import utils.storage as storage
    monkeypatch.setattr(storage, "EVIDENCE_DIR", tmp_path / "ev")
    bank = _bank_pdf(["HDFC Bank", "Letter Date: 01/01/2024", f"This is to confirm that {COMPANY}",
                      "Account No. 50100234567891", f"Downloaded on {date.today():%d/%m/%Y}"])
    result = _submit(bank_doc=bank)
    assert any("recency" in i.lower() for i in result["issues"])


def test_month_first_dates_parsed():
    from datetime import date
    from utils.verifier import extract_dates
    assert extract_dates("Date: December 3, 2026") == [date(2026, 12, 3)]
    assert extract_dates("Dated Dec 3rd 2026") == [date(2026, 12, 3)]


@pytest.mark.parametrize("address,code", [
    ("Kerala Bhavan Road, Pune 411001", "27"),
    ("Tamil Nadu Mercantile Bank Bldg, Andheri, Mumbai 400053", "27"),
    (ADDRESS, "06"),
    ("Connaught Place, New Delhi 110001", "07"),
    ("Banjara Hills, Hyderabad, Andhra Pradesh", "37"),
])
def test_state_uses_last_place_in_address(address, code):
    assert v.detect_state_code_in_text(address) == code


def test_proprietor_from_legal_name_of_business():
    from utils.verifier import _proprietor_name
    assert _proprietor_name("Legal Name of Business: RAHUL SHARMA\nTrade Name: Sharma Stores") == "RAHUL SHARMA"
    assert _proprietor_name("Legal Name: RAHUL SHARMA") == "RAHUL SHARMA"


def test_blank_gstin_and_name_are_not_duplicates():
    import utils.db as db
    db.save_vendor_record("Foo Co", "", "", "Foo", "Review", "N/A", "", [])
    db.save_vendor_record("", "", "", "", "Review", "N/A", "", [])
    assert db.check_duplicate_vendor("", "Totally Different Co") is None
    assert db.check_duplicate_vendor("", "") is None


def test_unknown_officer_action_is_value_error():
    import utils.db as db
    rid = db.save_vendor_record(COMPANY, GSTIN, ADDRESS, COMPANY, "Review", "N/A", "", [])
    with pytest.raises(ValueError):
        db.apply_officer_action(rid, "Anu", "Delete", "some comment")


@pytest.mark.parametrize("raw", ['{"a":1}', '```json\n{"a":1}\n```', 'Here you go:\n```json\n{"a":1}\n```',
                                 'Sure! {"a":1} hope that helps'])
def test_ai_reply_json_extraction(raw):
    from utils.ai_engine import _strip_fences
    assert _strip_fences(raw) == '{"a":1}'


def test_concurrent_init_db_on_fresh_database(tmp_path, monkeypatch):
    """Streamlit Cloud starts several sessions at once after a deploy."""
    import threading
    import utils.db as db
    for trial in range(10):
        monkeypatch.setattr(db, "DB_PATH", str(tmp_path / f"race{trial}.db"))
        errors = []

        def go():
            try:
                db.init_db()
            except Exception as exc:  # noqa: BLE001
                errors.append(repr(exc))
        threads = [threading.Thread(target=go) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert not errors, errors


def test_app_starts_and_renders(tmp_path, monkeypatch):
    """Load app.py like Streamlit does, so syntax or layout errors fail the suite.

    Runs from tmp_path so the project's .streamlit/secrets.toml (which points at
    the real database) is not loaded; the fixture already points DB_PATH at a
    temporary file.
    """
    from streamlit.testing.v1 import AppTest
    app = Path(__file__).resolve().parent.parent / "app.py"
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("SMARTVENDOR_DB", str(tmp_path / "app.db"))
    monkeypatch.setenv("EVIDENCE_DIR", str(tmp_path / "ev"))
    at = AppTest.from_file(str(app), default_timeout=60).run()
    assert not at.exception, [e.value for e in at.exception]
    labels = [t.label for t in at.tabs]
    assert labels == ["Vendor registration", "Compliance dashboard", "Blacklist"]
    assert any("Vendor registration" in m.value for m in at.markdown)


def test_progress_callback_reports_stages_in_order(tmp_path, monkeypatch):
    import utils.storage as storage
    from utils.pipeline import STAGES, process_submission
    monkeypatch.setattr(storage, "EVIDENCE_DIR", tmp_path / "ev")
    up = lambda n: FakeUpload(SAMPLES / n)  # noqa: E731
    seen = []
    result = process_submission(COMPANY, GSTIN, ADDRESS, COMPANY, "Private Limited", "50100234567891",
                                "HDFC0001234", up("sample_business_certificate.pdf"),
                                up("sample_tax_certificate.pdf"), up("sample_bank_proof.pdf"),
                                progress=seen.append)
    assert seen == STAGES + ["done"]
    assert result["status"] == "Approved", result["issues"]

    def broken(stage):
        raise RuntimeError("display failed")
    again = process_submission(COMPANY, GSTIN, ADDRESS, COMPANY, "Private Limited", "50100234567891",
                               "HDFC0001234", up("sample_business_certificate.pdf"),
                               up("sample_tax_certificate.pdf"), up("sample_bank_proof.pdf"), progress=broken)
    assert again["record_id"]  # a failing progress display never breaks a submission
