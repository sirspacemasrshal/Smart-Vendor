import hmac
import json
import os

import pandas as pd
import streamlit as st
from dotenv import load_dotenv

load_dotenv()  # must run before utils read their env settings

from utils import storage  # noqa: E402
from utils.db import (  # noqa: E402
    ACTION_TO_STATUS,
    add_to_blacklist,
    apply_officer_action,
    fetch_all_vendors,
    fetch_audit_logs,
    fetch_blacklist,
    init_db,
    remove_from_blacklist,
)
from utils.gov_verify import provider_mode  # noqa: E402
from utils.pipeline import process_submission  # noqa: E402
from utils.validators import ENTITY_PAN_RULES, normalize_gstin  # noqa: E402

st.set_page_config(page_title="SmartVendor", page_icon="🏢", layout="wide")


@st.cache_resource
def _init_db_once():
    """Create/migrate the database once per server process, not on every rerun."""
    init_db()
    return True


_init_db_once()


def secret(name, default=""):
    """Read a secret from env (.env) first, then Streamlit secrets."""
    value = os.getenv(name)
    if value:
        return value
    try:
        return st.secrets.get(name, default)
    except Exception:
        return default


# ---------------------------------------------------------------- DESIGN --
st.markdown("""
<style>
/* Dark, high-contrast palette. Every background below sets its own text
   colour too, so nothing depends on the visitor's light/dark preference.
   All text/background pairs meet WCAG AA (most AAA). */
.stApp { background-color: #0B1220; color: #F1F5F9; }
.block-container { padding-top: 2rem; padding-bottom: 3rem; max-width: 1150px; }
#MainMenu, footer { visibility: hidden; }
.hero { background: linear-gradient(120deg, #172554, #1E293B); padding: 35px;
        border-radius: 18px; border: 1px solid #334155; margin-bottom: 25px; }
.hero h1 { color: #F8FAFC; font-size: 38px; margin-bottom: 8px; }
.hero p { color: #CBD5E1; font-size: 16px; }
[data-testid="stForm"] { background: #111A2E; color: #F1F5F9; padding: 28px;
                         border-radius: 16px; border: 1px solid #334155; }
h1, h2, h3, h4 { color: #E2E8F0 !important; }
label, .stMarkdown, .stMarkdown p, [data-testid="stWidgetLabel"] p { color: #F1F5F9 !important; }
.stTextInput input, .stTextArea textarea, .stNumberInput input {
    background-color: #0F172A !important; color: #F1F5F9 !important;
    border: 1px solid #475569 !important; border-radius: 9px !important; }
.stTextInput input::placeholder, .stTextArea textarea::placeholder { color: #94A3B8 !important; }
.stTextInput input:focus, .stTextArea textarea:focus { border-color: #60A5FA !important; }
[data-baseweb="select"] > div { background-color: #0F172A !important; color: #F1F5F9 !important;
    border: 1px solid #475569 !important; }
[data-testid="stFileUploader"] { background-color: #1A2338; color: #F1F5F9;
    border: 1px dashed #64748B; border-radius: 12px; padding: 10px; }
[data-testid="stFileUploaderDropzone"] { background-color: #0F172A; color: #F1F5F9; }
[data-testid="stFileUploaderDropzone"] small, [data-testid="stCaptionContainer"] { color: #CBD5E1 !important; }
.stFormSubmitButton button, .stButton button { background-color: #60A5FA; color: #0B1220;
    border-radius: 10px; border: none; padding: 12px 25px; font-weight: bold; }
.stFormSubmitButton button, [data-testid="stFormSubmitButton"] button { width: 100%; }
.stFormSubmitButton button:hover, .stButton button:hover { background-color: #93C5FD; color: #0B1220; }
.stFormSubmitButton button p, .stButton button p { color: #0B1220 !important; }
[data-testid="stSidebar"] { background-color: #111A2E; border-right: 1px solid #334155; }
[data-testid="stSidebar"] * { color: #F1F5F9; }
.stAlert { border-radius: 10px; }
.stAlert p { color: #F1F5F9 !important; }
</style>
""", unsafe_allow_html=True)

# --------------------------------------------------------------- SIDEBAR --
server_key = secret("GEMINI_API_KEY")
allow_ui_key = os.getenv("ALLOW_UI_API_KEY", "true").lower() == "true"

with st.sidebar:
    st.header("⚙️ Configuration")
    if server_key:
        st.success("Gemini API key loaded from server configuration.")
        api_key_input = server_key
    elif allow_ui_key:
        api_key_input = st.text_input(
            "Gemini API Key (dev mode)", type="password",
            help="For local testing only. In production set GEMINI_API_KEY in .env and "
                 "ALLOW_UI_API_KEY=false.")
        st.caption("Leave blank to run rule-based checks only.")
    else:
        api_key_input = ""
        st.info("AI analysis disabled: no server-side GEMINI_API_KEY.")
    st.caption(f"Registry verification mode: **{provider_mode()}**")
    st.caption(f"Encryption at rest: **{'on' if storage.encryption_enabled() else 'off'}**")

# ---------------------------------------------------------------- HEADER --
st.markdown("""
<div class="hero">
    <h1>🏢 SmartVendor</h1>
    <p><b>Intelligent Vendor Onboarding & Verification</b></p>
    <p>Automated document verification, official-registry checks, AI cross-examination,
    and a full compliance audit trail.</p>
</div>
""", unsafe_allow_html=True)

STATUS_BANNERS = {
    "Approved": ("success", "✅ Decision: APPROVED — All checks passed."),
    "Review": ("error", "🚩 Decision: MANUAL REVIEW REQUIRED"),
    "Pending": ("warning", "⏳ Decision: PENDING — Some documents could not be read."),
    "Rejected": ("error", "⛔ Decision: REJECTED — Failed an official-source check."),
}


# ------------------------------------------------------------ AUTH (RBAC) --
def officer_login():
    """Gate the internal tabs. Set COMPLIANCE_PASSWORD in .env to enable."""
    password = secret("COMPLIANCE_PASSWORD")
    if st.session_state.get("officer"):
        c1, c2 = st.columns([4, 1])
        c1.caption(f"Signed in as compliance officer **{st.session_state.officer}**")
        if c2.button("Sign out"):
            st.session_state.pop("officer")
            st.rerun()
        return True
    if not password:
        st.warning("Compliance dashboard is unprotected (COMPLIANCE_PASSWORD not set). "
                   "Fine for local development; set it before deploying.")
        st.session_state.officer = os.getenv("USERNAME") or os.getenv("USER") or "dev-officer"
        return True
    with st.form("login"):
        st.markdown("### 🔐 Compliance Officer Sign-in")
        name = st.text_input("Your name")
        pw = st.text_input("Password", type="password")
        if st.form_submit_button("Sign in"):
            if name.strip() and hmac.compare_digest(pw, password):
                st.session_state.officer = name.strip()
                st.rerun()
            st.error("Invalid name or password.")
    return False


tab_reg, tab_audit, tab_black = st.tabs([
    "📝 Vendor Registration",
    "📊 Compliance Dashboard & Audit Trail",
    "🚫 Blacklist",
])

# ===================================================== TAB 1: REGISTRATION =
with tab_reg:
    col1, col2, col3 = st.columns(3)
    col1.info("📋 Vendor Registration")
    col2.info("📁 Document Submission")
    col3.warning("⏳ Verification Engine Ready")

    st.write("")
    st.markdown("## 📝 Vendor Registration Form")
    st.caption("Please provide accurate information and upload the required documents.")

    with st.form("vendor_form"):
        st.markdown("### 🏢 Company Information")
        c1, c2 = st.columns(2)
        company_name = c1.text_input("Company Name (as on GST certificate)")
        tax_id = c2.text_input("Tax Registration Number (GSTIN)")
        c3, _ = st.columns(2)
        entity_type = c3.selectbox("Entity Type", list(ENTITY_PAN_RULES.keys()))
        company_address = st.text_area("Company Address (include city and state)")

        st.divider()
        st.markdown("### 🏦 Bank Information")
        bank_name = st.text_input("Bank Account Holder Name",
                                  help="For sole proprietorships this may be the proprietor's own name.")
        b1, b2 = st.columns(2)
        account_number = b1.text_input("Bank Account Number", type="password")
        ifsc = b2.text_input("IFSC Code")

        st.divider()
        st.markdown("### 📂 Upload Documents")
        st.caption(f"Accepted formats: PDF, PNG, JPG, JPEG · max {os.getenv('MAX_UPLOAD_MB', '10')} MB each · "
                   "bank proof must be issued within the last 90 days")
        u1, u2 = st.columns(2)
        business_doc = u1.file_uploader("Business Registration Certificate", type=["pdf", "png", "jpg", "jpeg"])
        tax_doc = u1.file_uploader("Tax Registration Document", type=["pdf", "png", "jpg", "jpeg"])
        bank_doc = u2.file_uploader("Bank Proof", type=["pdf", "png", "jpg", "jpeg"])

        st.divider()
        submit = st.form_submit_button("Submit Vendor Registration")

    if submit:
        if not all([company_name.strip(), tax_id.strip(), company_address.strip(), bank_name.strip()]):
            st.error("Please complete all company and bank details.")
        elif not all([business_doc, tax_doc, bank_doc]):
            st.warning("Please upload all three required documents.")
        else:
            with st.spinner("Reading documents, running OCR, checking registries and AI audit..."):
                result = process_submission(
                    company_name, tax_id, company_address, bank_name, entity_type,
                    account_number, ifsc, business_doc, tax_doc, bank_doc, api_key=api_key_input)
            saved_id, status = result["record_id"], result["status"]
            report, issues = result["report"], result["issues"]
            ai_report, docs = result["ai_report"], result["docs"]

            duplicate = result["duplicate"]
            if duplicate:
                label = {"exact_gstin": "Duplicate Vendor Detected",
                         "branch": "Possible New Branch (same PAN, different GSTIN)",
                         "name_only": "Same Company Name, Different PAN"}[duplicate["kind"]]
                st.warning(f"⚠️ {label}: record #{duplicate['id']} '{duplicate['company_name']}' "
                           f"(GSTIN {duplicate['tax_id']}, status {duplicate['status']}).")
            st.success(f"Vendor record saved to database (Record #{saved_id})")
            st.divider()
            st.markdown("### 📊 SmartVendor – Verification Report")
            kind, text = STATUS_BANNERS[status]
            getattr(st, kind)(text)
            if status != report["status"]:
                st.caption(f"Rule engine said **{report['status']}**; escalated to **{status}** "
                           "by duplicate / AI checks.")

            st.dataframe(pd.DataFrame(report["checks"]), width="stretch", hide_index=True)

            if issues:
                st.markdown("#### Flags")
                for issue in issues:
                    st.write(f"- {issue}")

            st.divider()
            st.markdown("### 🤖 AI Compliance & Risk Analysis")
            if ai_report.get("status") == "Skipped":
                st.info(ai_report["executive_summary"])
            elif ai_report.get("status") == "Error":
                st.warning(ai_report["executive_summary"])
            else:
                r_score = ai_report.get("risk_score", "MEDIUM")
                {"LOW": st.success, "MEDIUM": st.warning}.get(r_score, st.error)(
                    f"**Risk Level:** {r_score} · **AI recommendation:** {ai_report.get('recommendation')}")
                st.write("**Executive Summary:**", ai_report.get("executive_summary", ""))
                for finding in ai_report.get("findings", []):
                    st.write(f"- {finding}")
                st.caption("The AI is advisory: it can escalate a case, never approve one that failed a check.")

            st.divider()
            st.markdown("### 🔍 Extracted Document Text")
            for label, d in docs.items():
                with st.expander(f"📄 {label}" + (" — OCR used" if d["ocr_used"] else "")):
                    if d["error"]:
                        st.warning(d["error"])
                    st.caption(f"SHA-256: `{d['sha256']}` · pages read: {d['pages_read']}")
                    st.text(d["text"] or "No readable text found.")

# ================================================= TAB 2: AUDIT DASHBOARD =
with tab_audit:
    st.markdown("## 📊 Vendor Compliance & Audit Records")
    st.caption("Complete database history of all submitted onboarding applications.")

    if officer_login():
        records = fetch_all_vendors()
        if not records:
            st.info("No vendor applications found in the database yet.")
        else:
            df = pd.DataFrame(records)
            statuses = ["Approved", "Review", "Pending", "Rejected", "Clarification Requested"]
            cols = st.columns(6)
            cols[0].metric("Total Applications", len(df))
            for col, s, label in zip(cols[1:], statuses,
                                     ["Approved", "Review Required", "Pending", "Rejected", "Clarification"]):
                col.metric(label, int((df["status"] == s).sum()))

            st.divider()
            f1, f2 = st.columns([1, 2])
            status_filter = f1.selectbox("Filter by Status", ["All"] + statuses)
            search = f2.text_input("Search company name or GSTIN")
            filtered = df if status_filter == "All" else df[df["status"] == status_filter]
            if search.strip():
                q = search.strip().lower()
                filtered = filtered[filtered["company_name"].str.lower().str.contains(q, regex=False)
                                    | filtered["tax_id"].str.lower().str.contains(q, regex=False)]

            show_cols = [c for c in ["id", "submission_date", "company_name", "tax_id", "entity_type",
                                     "status", "risk_score", "updated_at"] if c in filtered.columns]
            st.dataframe(filtered[show_cols], width="stretch", hide_index=True)
            st.download_button("⬇️ Export filtered records (CSV)",
                               filtered.drop(columns=["account_encrypted"], errors="ignore")
                               .to_csv(index=False).encode(), "smartvendor_records.csv", "text/csv")

            st.divider()
            st.markdown("### 🔎 Audit Detail Inspector")
            vendor_ids = filtered["id"].tolist()
            if vendor_ids:
                selected_id = st.selectbox("Select Vendor ID to Inspect", vendor_ids)
                row = df[df["id"] == selected_id].iloc[0]

                def val(key, default="—"):
                    v = row.get(key)
                    return default if v is None or (isinstance(v, float) and pd.isna(v)) else v

                i1, i2 = st.columns(2)
                i1.write(f"**Company:** {row['company_name']}")
                i1.write(f"**GSTIN:** {row['tax_id']}  ·  **PAN:** {val('pan')}")
                i1.write(f"**Entity type:** {val('entity_type')}")
                i1.write(f"**Address:** {row['company_address']}")
                i2.write(f"**Submitted:** {row['submission_date']}  ·  **Updated:** {val('updated_at')}")
                i2.write(f"**Status:** {row['status']}  ·  **Risk:** {row['risk_score']}")
                i2.write(f"**Bank holder:** {row['bank_name']}")
                i2.write(f"**Account:** {val('account_masked')}  ·  **IFSC:** {val('ifsc')}")
                st.write(f"**AI summary:** {row['executive_summary']}")

                def load_json(key):
                    raw = val(key, None)
                    try:
                        return json.loads(raw) if raw else None
                    except (TypeError, ValueError):
                        return None

                checks = load_json("rule_checks")
                if checks:
                    with st.expander("Rule & registry checks", expanded=False):
                        st.dataframe(pd.DataFrame(checks), width="stretch", hide_index=True)
                issues = load_json("issues") or []
                if issues:
                    st.markdown("**Recorded Flags:**")
                    for flag in issues:
                        st.write(f"- {flag}")
                else:
                    st.success("No compliance flags recorded.")
                findings = load_json("ai_findings") or []
                if findings:
                    st.markdown("**AI Observations:**")
                    for f in findings:
                        st.write(f"- {f}")

                evidence = load_json("evidence") or {}
                if evidence:
                    st.markdown("**Evidence (original uploads):**")
                    for label, meta in evidence.items():
                        data = storage.load_evidence(meta)
                        e1, e2 = st.columns([3, 1])
                        e1.caption(f"{label} — `{meta['filename']}` · SHA-256 `{meta['sha256'][:16]}…`")
                        if data is not None:
                            e2.download_button("Download", data, meta["filename"],
                                               key=f"ev-{selected_id}-{label}")
                        else:
                            e2.caption("File unavailable")

                st.markdown("#### 🧑‍⚖️ Officer Decision")
                with st.form(f"decision-{selected_id}"):
                    action = st.radio("Action", list(ACTION_TO_STATUS.keys()), horizontal=True)
                    comment = st.text_area("Comment (required — recorded in the audit log)")
                    if st.form_submit_button("Record decision"):
                        try:
                            new = apply_officer_action(int(selected_id), st.session_state.officer, action, comment)
                            st.success(f"Status changed to {new}.")
                            st.rerun()
                        except ValueError as exc:
                            st.error(str(exc))

                logs = fetch_audit_logs(int(selected_id))
                st.markdown("#### 📜 Audit Log")
                if logs:
                    st.dataframe(pd.DataFrame(logs)[["changed_at", "changed_by", "action",
                                                     "previous_status", "new_status", "comment"]],
                                 width="stretch", hide_index=True)
                else:
                    st.caption("No officer actions yet.")
            else:
                st.info("No records match this filter.")

# ======================================================= TAB 3: BLACKLIST =
with tab_black:
    st.markdown("## 🚫 Internal Blacklist")
    st.caption("Vendors whose names match an entry here (≥90% similarity) are automatically rejected.")
    if st.session_state.get("officer"):
        with st.form("blacklist_add", clear_on_submit=True):
            n1, n2 = st.columns(2)
            bl_name = n1.text_input("Company / person name")
            bl_gstin = n2.text_input("GSTIN (optional)")
            bl_reason = st.text_input("Reason")
            if st.form_submit_button("Add to blacklist"):
                if bl_name.strip() and bl_reason.strip():
                    add_to_blacklist(bl_name, normalize_gstin(bl_gstin), bl_reason, st.session_state.officer)
                    st.success("Added.")
                else:
                    st.error("Name and reason are required.")
        entries = fetch_blacklist()
        if entries:
            st.dataframe(pd.DataFrame(entries), width="stretch", hide_index=True)
            remove_id = st.selectbox("Remove entry", [e["id"] for e in entries])
            if st.button("Remove selected entry"):
                remove_from_blacklist(remove_id)
                st.rerun()
        else:
            st.info("Blacklist is empty.")
    else:
        st.info("Sign in on the Compliance Dashboard tab to manage the blacklist.")
