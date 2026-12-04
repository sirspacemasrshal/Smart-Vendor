"""SQLite persistence with in-place migration of the original Phase-5 schema.

Set SMARTVENDOR_DB to change the file location. The functions keep the
original names/signatures used by app.py so a later move to PostgreSQL
(SQLAlchemy) only needs this module rewritten.
"""
import json
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime

from utils.validators import normalize_gstin, normalize_name, pan_from_gstin

DB_PATH = os.getenv("SMARTVENDOR_DB", "smartvendor.db")

# Columns added after Phase 5. Existing databases are migrated in place.
_NEW_VENDOR_COLUMNS = {
    "entity_type": "TEXT",
    "pan": "TEXT",
    "account_masked": "TEXT",
    "account_encrypted": "TEXT",
    "ifsc": "TEXT",
    "ai_recommendation": "TEXT",
    "ai_findings": "TEXT",          # JSON list
    "rule_checks": "TEXT",         # JSON list of {Check, Status, Details}
    "evidence": "TEXT",            # JSON {doc label: {sha256, path, filename}}
    "updated_at": "TEXT",
}


def _now():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


@contextmanager
def get_conn():
    conn = sqlite3.connect(DB_PATH, timeout=15)
    conn.row_factory = sqlite3.Row
    # WAL = better concurrent reads. The mode is stored in the file, so it only
    # has to be switched once; a switch that loses a race to another session
    # fails at once with "locked" (no busy wait), and that is safe to skip.
    if conn.execute("PRAGMA journal_mode").fetchone()[0].lower() != "wal":
        try:
            conn.execute("PRAGMA journal_mode=WAL")
        except sqlite3.OperationalError as exc:
            if "locked" not in str(exc).lower():
                raise
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def _add_column(conn, col, ctype):
    try:
        conn.execute(f"ALTER TABLE vendors ADD COLUMN {col} {ctype}")
    except sqlite3.OperationalError as exc:
        # Another session added it first: that is the state we wanted.
        if "duplicate column" not in str(exc).lower():
            raise


def init_db():
    with get_conn() as conn:
        # Several Streamlit sessions start at once after a deploy. Take the
        # write lock up front so only one of them runs the migration at a time.
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("""
            CREATE TABLE IF NOT EXISTS vendors (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                submission_date TEXT,
                company_name TEXT,
                tax_id TEXT,
                company_address TEXT,
                bank_name TEXT,
                status TEXT,
                risk_score TEXT,
                executive_summary TEXT,
                issues TEXT
            )""")
        existing = {row["name"] for row in conn.execute("PRAGMA table_info(vendors)")}
        for col, ctype in _NEW_VENDOR_COLUMNS.items():
            if col not in existing:
                _add_column(conn, col, ctype)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS audit_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                vendor_id INTEGER NOT NULL REFERENCES vendors(id),
                changed_at TEXT NOT NULL,
                changed_by TEXT NOT NULL,
                action TEXT NOT NULL,
                previous_status TEXT,
                new_status TEXT,
                comment TEXT NOT NULL
            )""")
        conn.execute("""
            CREATE TABLE IF NOT EXISTS blacklisted_vendors (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                gstin TEXT,
                reason TEXT,
                added_by TEXT,
                added_at TEXT
            )""")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_vendors_tax ON vendors(UPPER(tax_id))")
        # Backfill PAN for old rows.
        for row in conn.execute("SELECT id, tax_id FROM vendors WHERE pan IS NULL").fetchall():
            gstin = normalize_gstin(row["tax_id"])
            if len(gstin) == 15:
                conn.execute("UPDATE vendors SET pan=? WHERE id=?", (pan_from_gstin(gstin), row["id"]))


# ------------------------------------------------------------ duplicates --
def check_duplicate_vendor(tax_id, company_name):
    """Return the most relevant existing record with a 'kind' key, or None.

    kind = 'exact_gstin' – same GSTIN (hard duplicate)
           'branch'      – same PAN, different GSTIN (multi-state registration)
           'name_only'   – same normalized name, different PAN
    """
    gstin = normalize_gstin(tax_id)
    pan = pan_from_gstin(gstin) if len(gstin) == 15 else None
    target_name = normalize_name(company_name)
    with get_conn() as conn:
        # A blank GSTIN is "unknown", not a shared identifier: never match on it.
        row = gstin and conn.execute(
            "SELECT * FROM vendors WHERE UPPER(REPLACE(tax_id,' ',''))=? ORDER BY id DESC LIMIT 1",
            (gstin,)).fetchone()
        if row:
            return {**dict(row), "kind": "exact_gstin"}
        if pan:
            row = conn.execute("SELECT * FROM vendors WHERE pan=? ORDER BY id DESC LIMIT 1", (pan,)).fetchone()
            if row:
                return {**dict(row), "kind": "branch"}
        for row in conn.execute("SELECT * FROM vendors ORDER BY id DESC").fetchall() if target_name else []:
            if normalize_name(row["company_name"]) == target_name:
                return {**dict(row), "kind": "name_only"}
    return None


# ----------------------------------------------------------------- CRUD ---
def save_vendor_record(company_name, tax_id, company_address, bank_name, status,
                       risk_score, executive_summary, issues, **extra):
    """Insert a vendor record and return its id.

    extra may include: entity_type, account_masked, account_encrypted, ifsc,
    ai_recommendation, ai_findings (list), rule_checks (list), evidence (dict).
    """
    gstin = normalize_gstin(tax_id)
    row = {
        "submission_date": _now(), "company_name": company_name.strip(), "tax_id": gstin,
        "company_address": company_address, "bank_name": bank_name, "status": status,
        "risk_score": risk_score, "executive_summary": executive_summary,
        "issues": json.dumps(issues or []),
        "pan": pan_from_gstin(gstin) if len(gstin) == 15 else None,
        "updated_at": _now(),
    }
    for key in ("entity_type", "account_masked", "account_encrypted", "ifsc", "ai_recommendation"):
        if key in extra:
            row[key] = extra[key]
    for key in ("ai_findings", "rule_checks", "evidence"):
        if key in extra:
            row[key] = json.dumps(extra[key])
    cols = ", ".join(row)
    marks = ", ".join("?" for _ in row)
    with get_conn() as conn:
        cur = conn.execute(f"INSERT INTO vendors ({cols}) VALUES ({marks})", tuple(row.values()))
        return cur.lastrowid


def update_vendor_evidence(vendor_id, evidence):
    with get_conn() as conn:
        conn.execute("UPDATE vendors SET evidence=? WHERE id=?", (json.dumps(evidence), vendor_id))


def fetch_all_vendors():
    with get_conn() as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM vendors ORDER BY id DESC")]


def fetch_vendor(vendor_id):
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM vendors WHERE id=?", (vendor_id,)).fetchone()
        return dict(row) if row else None


# ------------------------------------------------------ human workflow ---
ACTION_TO_STATUS = {"Approve": "Approved", "Reject": "Rejected",
                    "Request Clarification": "Clarification Requested"}


def apply_officer_action(vendor_id, officer, action, comment):
    if not officer or not officer.strip():
        raise ValueError("Officer name is required.")
    if not comment or len(comment.strip()) < 5:
        raise ValueError("A comment of at least 5 characters is required for every decision.")
    if action not in ACTION_TO_STATUS:
        raise ValueError(f"Unknown action '{action}'. Use one of: {', '.join(ACTION_TO_STATUS)}.")
    new_status = ACTION_TO_STATUS[action]
    with get_conn() as conn:
        row = conn.execute("SELECT status FROM vendors WHERE id=?", (vendor_id,)).fetchone()
        if row is None:
            raise ValueError(f"Vendor #{vendor_id} not found.")
        conn.execute("UPDATE vendors SET status=?, updated_at=? WHERE id=?", (new_status, _now(), vendor_id))
        conn.execute(
            "INSERT INTO audit_logs (vendor_id, changed_at, changed_by, action, previous_status, new_status, comment)"
            " VALUES (?,?,?,?,?,?,?)",
            (vendor_id, _now(), officer.strip(), action, row["status"], new_status, comment.strip()))
    return new_status


def fetch_audit_logs(vendor_id=None):
    with get_conn() as conn:
        if vendor_id is None:
            rows = conn.execute("SELECT * FROM audit_logs ORDER BY id DESC")
        else:
            rows = conn.execute("SELECT * FROM audit_logs WHERE vendor_id=? ORDER BY id DESC", (vendor_id,))
        return [dict(r) for r in rows]


# ------------------------------------------------------------ blacklist ---
def fetch_blacklist():
    with get_conn() as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM blacklisted_vendors ORDER BY id DESC")]


def add_to_blacklist(name, gstin, reason, added_by):
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO blacklisted_vendors (name, gstin, reason, added_by, added_at) VALUES (?,?,?,?,?)",
            (name.strip(), normalize_gstin(gstin) or None, reason, added_by, _now()))


def remove_from_blacklist(entry_id):
    with get_conn() as conn:
        conn.execute("DELETE FROM blacklisted_vendors WHERE id=?", (entry_id,))
