"""Phase 6: source-of-truth verification against official registries.

Each check returns a uniform dict:
    {"check": str, "status": "pass" | "fail" | "warn" | "skipped",
     "details": str, "data": dict}

Provider selection (env VERIFICATION_PROVIDER):
  * "off"    – every external check is skipped (default when nothing is set).
  * "mock"   – answers from samples/mock_registry.json. Use for demos/tests.
  * "gsp"    – calls a GST Suvidha Provider / KYC aggregator over HTTPS using
               GSP_BASE_URL + GSP_API_KEY. Endpoint paths and field names
               follow the GSTN public-search format (lgnm, tradeNam, sts, ...).
               Each aggregator (Sandbox, Setu, Karza, Surepass, Signzy ...)
               differs slightly — adjust the PATHS dict to your provider's docs.

IFSC lookup uses the free public Razorpay IFSC API and works in every mode
except "off" (set IFSC_LOOKUP=off to disable it separately).
"""
import json
import os
import re
from pathlib import Path

import requests

from utils.validators import name_similarity, normalize_name

TIMEOUT = 12
MOCK_FILE = Path(__file__).resolve().parent.parent / "samples" / "mock_registry.json"

PATHS = {
    "gstin": "/gst/compliance/public/gstin/search",
    "mca": "/mca/company/master-data/search",
    "pan": "/kyc/pan/verify",
    "penny_drop": "/bank-account/verify",
}


def provider_mode() -> str:
    return os.getenv("VERIFICATION_PROVIDER", "off").strip().lower()


def _result(check, status, details, data=None):
    return {"check": check, "status": status, "details": details, "data": data or {}}


def _load_mock():
    try:
        return json.loads(MOCK_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _gsp_get(path, params):
    base = os.getenv("GSP_BASE_URL", "").rstrip("/")
    key = os.getenv("GSP_API_KEY", "")
    if not base or not key:
        raise RuntimeError("GSP_BASE_URL and GSP_API_KEY must be set for provider 'gsp'.")
    resp = requests.get(
        base + path, params=params, timeout=TIMEOUT,
        headers={"Authorization": key, "x-api-key": key, "Accept": "application/json"},
    )
    resp.raise_for_status()
    payload = resp.json()
    return payload.get("data", payload)


def _gsp_post(path, body):
    base = os.getenv("GSP_BASE_URL", "").rstrip("/")
    key = os.getenv("GSP_API_KEY", "")
    if not base or not key:
        raise RuntimeError("GSP_BASE_URL and GSP_API_KEY must be set for provider 'gsp'.")
    resp = requests.post(
        base + path, json=body, timeout=TIMEOUT,
        headers={"Authorization": key, "x-api-key": key, "Accept": "application/json"},
    )
    resp.raise_for_status()
    payload = resp.json()
    return payload.get("data", payload)


# --------------------------------------------------------------- GSTIN -----
def verify_gstin_live(gstin, company_name, company_address):
    check = "GST Portal (live GSTIN lookup)"
    mode = provider_mode()
    if mode == "off":
        return _result(check, "skipped", "Live verification disabled (VERIFICATION_PROVIDER=off).")
    try:
        if mode == "mock":
            record = _load_mock().get("gstin", {}).get(gstin)
            if record is None:
                return _result(check, "fail", "GSTIN not found in the registry.")
        else:
            record = _gsp_get(PATHS["gstin"], {"gstin": gstin})
    except Exception as exc:
        return _result(check, "warn", f"Registry unreachable, verify manually: {exc}")

    status = str(record.get("sts", "")).strip()
    legal = record.get("lgnm", "")
    trade = record.get("tradeNam", "")
    best = max(name_similarity(company_name, legal), name_similarity(company_name, trade))
    data = {"status": status, "legal_name": legal, "trade_name": trade,
            "registered_on": record.get("rgdt"), "constitution": record.get("ctb"),
            "address": _flatten_address(record.get("pradr")), "name_match": round(best, 1)}

    if status.lower() != "active":
        return _result(check, "fail", f"GSTIN status is '{status or 'unknown'}', not Active.", data)
    if best < 85:
        return _result(check, "fail",
                       f"GSTIN is registered to '{legal}' (match {best:.0f}%), not '{company_name}'.", data)
    return _result(check, "pass", f"Active; registered to '{legal}' (match {best:.0f}%).", data)


def _flatten_address(pradr):
    if not pradr:
        return ""
    if isinstance(pradr, str):
        return pradr
    addr = pradr.get("addr", pradr)
    if isinstance(addr, dict):
        return ", ".join(str(v) for v in addr.values() if v)
    return str(addr)


# ----------------------------------------------------------------- MCA -----
def verify_mca(cin, company_name):
    check = "MCA / RoC company master data"
    if not cin:
        return _result(check, "skipped", "No CIN found on the Business Registration Certificate.")
    mode = provider_mode()
    if mode == "off":
        return _result(check, "skipped", f"CIN {cin} found; live MCA lookup disabled.")
    try:
        if mode == "mock":
            record = _load_mock().get("mca", {}).get(cin)
            if record is None:
                return _result(check, "fail", f"CIN {cin} not found at MCA.")
        else:
            record = _gsp_get(PATHS["mca"], {"cin": cin})
    except Exception as exc:
        return _result(check, "warn", f"MCA lookup failed, verify manually: {exc}")

    status = str(record.get("company_status", "")).strip()
    name = record.get("company_name", "")
    sim = name_similarity(company_name, name)
    data = {"cin": cin, "status": status, "name": name,
            "incorporated_on": record.get("date_of_incorporation"),
            "directors": record.get("directors", [])}
    disqualified = [d.get("name") for d in data["directors"] if d.get("disqualified")]
    if status.lower() != "active":
        return _result(check, "fail", f"Company status at MCA is '{status}'.", data)
    if sim < 85:
        return _result(check, "fail", f"CIN belongs to '{name}' (match {sim:.0f}%).", data)
    if disqualified:
        return _result(check, "warn", f"Disqualified director(s): {', '.join(disqualified)}.", data)
    return _result(check, "pass", f"Active company '{name}'.", data)


# ----------------------------------------------------------------- PAN -----
def verify_pan_live(pan, company_name):
    check = "PAN verification (Income Tax)"
    mode = provider_mode()
    if mode == "off":
        return _result(check, "skipped", "Live PAN verification disabled.")
    try:
        if mode == "mock":
            record = _load_mock().get("pan", {}).get(pan)
            if record is None:
                return _result(check, "warn", f"PAN {pan} not in mock registry.")
        else:
            record = _gsp_post(PATHS["pan"], {"pan": pan})
    except Exception as exc:
        return _result(check, "warn", f"PAN lookup failed, verify manually: {exc}")
    name = record.get("name", "")
    valid = str(record.get("status", "valid")).lower() in ("valid", "active", "e")
    sim = name_similarity(company_name, name)
    if not valid:
        return _result(check, "fail", f"PAN {pan} is not valid.", record)
    if sim < 85:
        return _result(check, "fail", f"PAN holder is '{name}' (match {sim:.0f}%).", record)
    return _result(check, "pass", f"PAN valid; holder '{name}'.", record)


# ------------------------------------------------------- IFSC & penny ----
def lookup_ifsc(ifsc):
    check = "IFSC code lookup"
    if not ifsc:
        return _result(check, "skipped", "No IFSC provided.")
    if provider_mode() == "off" or os.getenv("IFSC_LOOKUP", "on").lower() == "off":
        return _result(check, "skipped", "IFSC live lookup disabled.")
    if provider_mode() == "mock":
        rec = _load_mock().get("ifsc", {}).get(ifsc)
        if rec:
            return _result(check, "pass", f"{rec['BANK']}, {rec['BRANCH']}", rec)
        return _result(check, "fail", f"IFSC {ifsc} not found.")
    try:
        resp = requests.get(f"https://ifsc.razorpay.com/{ifsc}", timeout=TIMEOUT)
        if resp.status_code == 404:
            return _result(check, "fail", f"IFSC {ifsc} does not exist.")
        resp.raise_for_status()
        rec = resp.json()
        return _result(check, "pass", f"{rec.get('BANK')}, {rec.get('BRANCH')}", rec)
    except Exception as exc:
        return _result(check, "warn", f"IFSC lookup failed: {exc}")


def penny_drop(account_number, ifsc, expected_names):
    """Ask the bank for the real account-holder name and fuzzy-match it."""
    check = "Bank account holder (penny drop)"
    if not account_number or not ifsc:
        return _result(check, "skipped", "Account number / IFSC not provided.")
    mode = provider_mode()
    if mode == "off":
        return _result(check, "skipped", "Penny-drop verification disabled.")
    try:
        if mode == "mock":
            rec = _load_mock().get("bank_accounts", {}).get(f"{account_number}|{ifsc}")
            if rec is None:
                return _result(check, "fail", "Bank could not find this account.")
        else:
            rec = _gsp_post(PATHS["penny_drop"], {"account_number": account_number, "ifsc": ifsc})
    except Exception as exc:
        return _result(check, "warn", f"Penny drop failed, verify manually: {exc}")

    holder = rec.get("account_holder_name") or rec.get("name_at_bank") or ""
    scores = [name_similarity(holder, n) for n in expected_names if n]
    best = max(scores) if scores else 0
    data = {"account_holder_name": holder, "name_match": round(best, 1)}
    if not rec.get("account_exists", True):
        return _result(check, "fail", "Account does not exist or is closed.", data)
    if best < 85:
        return _result(check, "fail", f"Bank says the holder is '{holder}' (match {best:.0f}%).", data)
    return _result(check, "pass", f"Bank confirms holder '{holder}' (match {best:.0f}%).", data)


# ------------------------------------------------------------ Watchlist ----
def screen_watchlist(company_name, blacklist_rows, gstin=None):
    """Screen against the internal blacklist (rows: dicts with name, gstin, reason).

    An entry matches on GSTIN, on PAN (same legal entity, any state branch) or on
    name, so a blacklisted vendor cannot get through just by renaming itself.
    """
    check = "Watchlist / blacklist screening"
    target = normalize_name(company_name)
    gstin = re.sub(r"\s+", "", gstin or "").upper()
    pan = gstin[2:12] if len(gstin) == 15 else None
    for row in blacklist_rows:
        listed = re.sub(r"\s+", "", row.get("gstin") or "").upper()
        if gstin and listed and listed == gstin:
            return _result(check, "fail",
                           f"GSTIN {gstin} is blacklisted (listed as '{row['name']}'): {row.get('reason', '')}",
                           row)
        if pan and len(listed) == 15 and listed[2:12] == pan:
            return _result(check, "fail",
                           f"PAN {pan} belongs to blacklisted entity '{row['name']}' "
                           f"(GSTIN {listed}): {row.get('reason', '')}", row)
    for row in blacklist_rows:
        sim = name_similarity(target, row["name"])
        if sim >= 90:
            return _result(check, "fail",
                           f"Matches blacklisted entity '{row['name']}' ({sim:.0f}%): {row.get('reason', '')}",
                           row)
    return _result(check, "pass", "No match on the internal blacklist.")
