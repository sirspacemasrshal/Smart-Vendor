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

st.set_page_config(page_title="SmartVendor", page_icon=":material/verified_user:", layout="wide")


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
/* Professional dark theme. Fonts (Inter / JetBrains Mono) come from
   .streamlit/config.toml. Every background sets its own text colour, and all
   text/background pairs meet WCAG AA (most AAA). */
.stApp { background-color: #0B1220; color: #F1F5F9; }
.block-container { padding-top: 1.5rem; padding-bottom: 3rem; max-width: 1180px; }
#MainMenu, footer { visibility: hidden; }

/* ---- header */
.sv-header { display: flex; justify-content: space-between; align-items: center; gap: 16px;
  flex-wrap: wrap; padding: 18px 22px; margin-bottom: 18px; background: #111A2E;
  border: 1px solid #24314D; border-radius: 12px; }
.sv-brand { display: flex; align-items: center; gap: 14px; }
.sv-logo { width: 40px; height: 40px; border-radius: 10px; background: #60A5FA; color: #0B1220;
  display: grid; place-items: center; font-weight: 700; font-size: 15px; letter-spacing: .5px; }
.sv-name { color: #F8FAFC; font-size: 20px; font-weight: 700; letter-spacing: -.2px; line-height: 1.2; }
.sv-tag { color: #CBD5E1; font-size: 13.5px; }
.sv-pills { display: flex; gap: 8px; flex-wrap: wrap; }
.sv-pill { font-size: 12.5px; font-weight: 500; color: #CBD5E1; padding: 5px 11px; border-radius: 999px;
  border: 1px solid #334155; background: #0F172A; }
.sv-pill.on { color: #4ADE80; border-color: #166534; }

/* ---- headings and text */
h1, h2, h3, h4 { color: #F1F5F9 !important; letter-spacing: -.2px; }
h2 { font-weight: 700 !important; }
h3 { font-weight: 600 !important; font-size: 1.2rem !important; }
label, .stMarkdown, .stMarkdown p, [data-testid="stWidgetLabel"] p { color: #F1F5F9 !important; }
[data-testid="stCaptionContainer"], [data-testid="stCaptionContainer"] p { color: #CBD5E1 !important; }

/* ---- step bar */
.sv-steps { display: grid; grid-template-columns: repeat(4, 1fr); gap: 10px; margin: 6px 0 18px; }
.sv-step { display: flex; align-items: center; gap: 10px; padding: 10px 14px; background: #111A2E;
  border: 1px solid #24314D; border-radius: 10px; color: #E2E8F0; font-size: 14px; font-weight: 500; }
.sv-step span { width: 24px; height: 24px; border-radius: 50%; display: grid; place-items: center;
  background: #0F172A; border: 1px solid #60A5FA; color: #60A5FA; font-size: 12.5px; font-weight: 600; }
@media (max-width: 760px) { .sv-steps { grid-template-columns: repeat(2, 1fr); } }

/* ---- form and sections */
[data-testid="stForm"] { background: #111A2E; color: #F1F5F9; padding: 26px 28px;
  border-radius: 12px; border: 1px solid #24314D; }
.sv-section { display: flex; align-items: center; gap: 10px; margin: 4px 0 6px;
  color: #F1F5F9; font-size: 16px; font-weight: 600; }
.sv-num { font-family: "JetBrains Mono", monospace; font-size: 12.5px; color: #60A5FA;
  border: 1px solid #1E3A5F; background: #0F172A; padding: 2px 7px; border-radius: 6px; }
.sv-section-note { color: #CBD5E1; font-size: 13.5px; margin: -2px 0 8px; }
.stTextInput input, .stTextArea textarea, .stNumberInput input {
  background-color: #0F172A !important; color: #F1F5F9 !important; border-radius: 8px !important; }
.stTextInput input::placeholder, .stTextArea textarea::placeholder { color: #94A3B8 !important; }
[data-baseweb="select"] > div { background-color: #0F172A !important; color: #F1F5F9 !important; }
[data-testid="stFileUploader"] { background-color: #0F172A; color: #F1F5F9; border: 1px dashed #475569;
  border-radius: 10px; padding: 10px; }
[data-testid="stFileUploaderDropzone"] { background-color: #0F172A; color: #F1F5F9; }
[data-testid="stFileUploaderDropzone"] small { color: #CBD5E1 !important; }

/* ---- buttons */
.stFormSubmitButton button, .stButton button, .stDownloadButton button {
  background-color: #60A5FA; color: #0B1220; border-radius: 8px; border: none;
  padding: 10px 22px; font-weight: 600; }
.stFormSubmitButton button, [data-testid="stFormSubmitButton"] button { width: 100%; }
.stFormSubmitButton button:hover, .stButton button:hover, .stDownloadButton button:hover {
  background-color: #93C5FD; color: #0B1220; }
.stFormSubmitButton button p, .stButton button p, .stDownloadButton button p { color: #0B1220 !important; }

/* ---- decision card */
.sv-result { display: flex; justify-content: space-between; align-items: center; gap: 16px;
  padding: 18px 22px; margin: 8px 0 14px; border-radius: 12px; background: #111A2E;
  border: 1px solid #24314D; border-left-width: 5px; }
.sv-result-label { color: #CBD5E1; font-size: 12.5px; text-transform: uppercase; letter-spacing: 1px; }
.sv-result-value { font-size: 24px; font-weight: 700; }
.sv-result-note { color: #E2E8F0; font-size: 14px; text-align: right; }
.sv-approved { border-left-color: #4ADE80; } .sv-approved .sv-result-value { color: #4ADE80; }
.sv-review   { border-left-color: #FBBF24; } .sv-review .sv-result-value   { color: #FBBF24; }
.sv-pending  { border-left-color: #60A5FA; } .sv-pending .sv-result-value  { color: #60A5FA; }
.sv-rejected { border-left-color: #F87171; } .sv-rejected .sv-result-value { color: #F87171; }
.sv-mono { font-family: "JetBrains Mono", monospace; color: #CBD5E1; font-size: 12.5px; }

/* ---- tabs, metrics, sidebar, alerts */
.stTabs [data-baseweb="tab-list"] { gap: 24px; border-bottom: 1px solid #24314D; }
.stTabs [data-baseweb="tab"] { font-weight: 500; }
[data-testid="stMetric"] { background: #111A2E; border: 1px solid #24314D; border-radius: 10px;
  padding: 12px 14px; }
[data-testid="stMetricLabel"] p { color: #CBD5E1 !important; font-size: 13px !important; }
[data-testid="stSidebar"] { background-color: #111A2E; border-right: 1px solid #24314D; }
[data-testid="stSidebar"] p, [data-testid="stSidebar"] h2 { color: #F1F5F9; }
.stAlert { border-radius: 10px; }
.stAlert p { color: #F1F5F9 !important; }
</style>
""", unsafe_allow_html=True)

# --------------------------------------------------------------- SIDEBAR --
server_key = secret("GEMINI_API_KEY")
allow_ui_key = os.getenv("ALLOW_UI_API_KEY", "true").lower() == "true"

with st.sidebar:
    st.header("Configuration")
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
_ai_on = bool(api_key_input)
_enc_on = storage.encryption_enabled()
st.markdown(f"""
<div class="sv-header">
  <div class="sv-brand">
    <div class="sv-logo">SV</div>
    <div>
      <div class="sv-name">SmartVendor</div>
      <div class="sv-tag">Vendor onboarding and compliance verification</div>
    </div>
  </div>
  <div class="sv-pills">
    <span class="sv-pill">Registry: {provider_mode()}</span>
    <span class="sv-pill {'on' if _ai_on else ''}">AI audit: {'on' if _ai_on else 'off'}</span>
    <span class="sv-pill {'on' if _enc_on else ''}">Encryption: {'on' if _enc_on else 'off'}</span>
  </div>
</div>
""", unsafe_allow_html=True)


def section(num, title, note=""):
    """Numbered section label used inside forms (static text only, never user input)."""
    note_html = f'<div class="sv-section-note">{note}</div>' if note else ""
    st.markdown(f'<div class="sv-section"><span class="sv-num">{num}</span>{title}</div>{note_html}',
                unsafe_allow_html=True)


def decision_card(status, record_id):
    """Coloured decision summary. Only fixed status words and an integer go into the HTML."""
    notes = {"Approved": "All checks passed.",
             "Review": "Manual review required before onboarding.",
             "Pending": "One or more documents could not be read.",
             "Rejected": "Failed an official-source check."}
    st.markdown(f"""
<div class="sv-result sv-{status.lower()}">
  <div><div class="sv-result-label">Decision</div><div class="sv-result-value">{status}</div></div>
  <div class="sv-result-note">{notes.get(status, "")}<br><span class="sv-mono">Record #{int(record_id)}</span></div>
</div>""", unsafe_allow_html=True)


_STATUS_COLOURS = {"Pass": "#4ADE80", "Fail": "#F87171", "Warning": "#FBBF24", "Skipped": "#94A3B8"}


def checks_table(checks):
    """Checks as a table with the Status column colour-coded."""
    df = pd.DataFrame(checks)
    if "Status" in df.columns:
        styled = df.style.map(lambda v: f"color: {_STATUS_COLOURS.get(str(v), '#F1F5F9')}; font-weight: 600",
                              subset=["Status"])
        st.dataframe(styled, width="stretch", hide_index=True)
    else:
        st.dataframe(df, width="stretch", hide_index=True)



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
        st.markdown("### Compliance officer sign-in")
        name = st.text_input("Your name")
        pw = st.text_input("Password", type="password")
        if st.form_submit_button("Sign in"):
            if name.strip() and hmac.compare_digest(pw, password):
                st.session_state.officer = name.strip()
                st.rerun()
            st.error("Invalid name or password.")
    return False


tab_reg, tab_audit, tab_black = st.tabs([
    "Vendor registration",
    "Compliance dashboard",
    "Blacklist",
])

# ===================================================== TAB 1: REGISTRATION =
with tab_reg:
    st.markdown("## Vendor registration")
    st.caption("Enter the details exactly as they appear on the vendor's official documents.")
    st.markdown("""
<div class="sv-steps">
  <div class="sv-step"><span>1</span>Company details</div>
  <div class="sv-step"><span>2</span>Bank details</div>
  <div class="sv-step"><span>3</span>Documents</div>
  <div class="sv-step"><span>4</span>Automated verification</div>
</div>""", unsafe_allow_html=True)

    with st.form("vendor_form"):
        section("01", "Company information")
        c1, c2 = st.columns(2)
        company_name = c1.text_input("Company Name (as on GST certificate)")
        tax_id = c2.text_input("Tax Registration Number (GSTIN)")
        c3, _ = st.columns(2)
        entity_type = c3.selectbox("Entity Type", list(ENTITY_PAN_RULES.keys()))
        company_address = st.text_area("Company Address (include city and state)")

        st.divider()
        section("02", "Bank information")
        bank_name = st.text_input("Bank Account Holder Name",
                                  help="For sole proprietorships this may be the proprietor's own name.")
        b1, b2 = st.columns(2)
        account_number = b1.text_input("Bank Account Number", type="password")
        ifsc = b2.text_input("IFSC Code")

        st.divider()
        section("03", "Documents",
                f"PDF, PNG or JPG · up to {os.getenv('MAX_UPLOAD_MB', '10')} MB each · "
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
                st.warning(f"{label}: record #{duplicate['id']} '{duplicate['company_name']}' "
                           f"(GSTIN {duplicate['tax_id']}, status {duplicate['status']}).")
            st.divider()
            st.markdown("### Verification report")
            decision_card(status, saved_id)
            if status != report["status"]:
                st.caption(f"Rule engine said **{report['status']}**; escalated to **{status}** "
                           "by duplicate / AI checks.")

            checks_table(report["checks"])

            if issues:
                st.markdown("#### Flags raised")
                for issue in issues:
                    st.write(f"- {issue}")

            st.divider()
            st.markdown("### AI compliance and risk analysis")
            if ai_report.get("status") == "Skipped":
                st.info(ai_report["executive_summary"])
            elif ai_report.get("status") == "Error":
                st.warning(ai_report["executive_summary"])
            else:
                r_score = ai_report.get("risk_score", "MEDIUM")
                {"LOW": st.success, "MEDIUM": st.warning}.get(r_score, st.error)(
                    f"**Risk level:** {r_score} · **AI recommendation:** {str(ai_report.get('recommendation')).title()}")
                st.write("**Summary:**", ai_report.get("executive_summary", ""))
                for finding in ai_report.get("findings", []):
                    st.write(f"- {finding}")
                st.caption("The AI is advisory: it can escalate a case, never approve one that failed a check.")

            st.divider()
            st.markdown("### Extracted document text")
            for label, d in docs.items():
                with st.expander(f"{label}" + (" — OCR used" if d["ocr_used"] else "")):
                    if d["error"]:
                        st.warning(d["error"])
                    st.caption(f"SHA-256: `{d['sha256']}` · pages read: {d['pages_read']}")
                    st.text(d["text"] or "No readable text found.")

# ================================================= TAB 2: AUDIT DASHBOARD =
with tab_audit:
    st.markdown("## Compliance dashboard")
    st.caption("Every onboarding application, its verification result and the officer audit trail.")

    if officer_login():
        records = fetch_all_vendors()
        if not records:
            st.info("No vendor applications found in the database yet.")
        else:
            df = pd.DataFrame(records)
            statuses = ["Approved", "Review", "Pending", "Rejected", "Clarification Requested"]
            cols = st.columns(6)
            cols[0].metric("Total", len(df))
            for col, s, label in zip(cols[1:], statuses,
                                     ["Approved", "In review", "Pending", "Rejected", "Clarification"]):
                col.metric(label, int((df["status"] == s).sum()))

            st.divider()
            f1, f2 = st.columns([1, 2])
            status_filter = f1.selectbox("Filter by status", ["All"] + statuses)
            search = f2.text_input("Search company name or GSTIN")
            filtered = df if status_filter == "All" else df[df["status"] == status_filter]
            if search.strip():
                q = search.strip().lower()
                filtered = filtered[filtered["company_name"].str.lower().str.contains(q, regex=False)
                                    | filtered["tax_id"].str.lower().str.contains(q, regex=False)]

            show_cols = [c for c in ["id", "submission_date", "company_name", "tax_id", "entity_type",
                                     "status", "risk_score", "updated_at"] if c in filtered.columns]
            st.dataframe(filtered[show_cols], width="stretch", hide_index=True)
            st.download_button("Export filtered records (CSV)",
                               filtered.drop(columns=["account_encrypted"], errors="ignore")
                               .to_csv(index=False).encode(), "smartvendor_records.csv", "text/csv")

            st.divider()
            st.markdown("### Record details")
            vendor_ids = filtered["id"].tolist()
            if vendor_ids:
                selected_id = st.selectbox("Record ID", vendor_ids)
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
                    with st.expander("Rule and registry checks", expanded=False):
                        checks_table(checks)
                issues = load_json("issues") or []
                if issues:
                    st.markdown("**Recorded flags**")
                    for flag in issues:
                        st.write(f"- {flag}")
                else:
                    st.success("No compliance flags recorded.")
                findings = load_json("ai_findings") or []
                if findings:
                    st.markdown("**AI observations**")
                    for f in findings:
                        st.write(f"- {f}")

                evidence = load_json("evidence") or {}
                if evidence:
                    st.markdown("**Evidence (original uploads)**")
                    for label, meta in evidence.items():
                        data = storage.load_evidence(meta)
                        e1, e2 = st.columns([3, 1])
                        e1.caption(f"{label} — `{meta['filename']}` · SHA-256 `{meta['sha256'][:16]}…`")
                        if data is not None:
                            e2.download_button("Download", data, meta["filename"],
                                               key=f"ev-{selected_id}-{label}")
                        else:
                            e2.caption("File unavailable")

                st.markdown("#### Officer decision")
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
                st.markdown("#### Audit log")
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
    st.markdown("## Internal blacklist")
    st.caption("Vendors matching an entry here by GSTIN, PAN or name (90% similarity or more) are rejected automatically.")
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
