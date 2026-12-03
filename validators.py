"""Deterministic validators: GSTIN checksum, state codes, PAN, IFSC, name matching.

Everything here is pure Python (no network) so it is cheap to run before any
paid API call and easy to unit-test.
"""
import re

from rapidfuzz import fuzz

# ---------------------------------------------------------------- GSTIN ----
GSTIN_REGEX = re.compile(r"^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]$")
_GST_CHARSET = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"

GST_STATE_CODES = {
    "01": "Jammu and Kashmir", "02": "Himachal Pradesh", "03": "Punjab",
    "04": "Chandigarh", "05": "Uttarakhand", "06": "Haryana", "07": "Delhi",
    "08": "Rajasthan", "09": "Uttar Pradesh", "10": "Bihar", "11": "Sikkim",
    "12": "Arunachal Pradesh", "13": "Nagaland", "14": "Manipur",
    "15": "Mizoram", "16": "Tripura", "17": "Meghalaya", "18": "Assam",
    "19": "West Bengal", "20": "Jharkhand", "21": "Odisha",
    "22": "Chhattisgarh", "23": "Madhya Pradesh", "24": "Gujarat",
    "25": "Daman and Diu", "26": "Dadra and Nagar Haveli and Daman and Diu",
    "27": "Maharashtra", "28": "Andhra Pradesh (Old)", "29": "Karnataka",
    "30": "Goa", "31": "Lakshadweep", "32": "Kerala", "33": "Tamil Nadu",
    "34": "Puducherry", "35": "Andaman and Nicobar Islands", "36": "Telangana",
    "37": "Andhra Pradesh", "38": "Ladakh", "97": "Other Territory",
    "99": "Centre Jurisdiction",
}

# Extra spellings / cities that commonly appear in addresses.
_STATE_ALIASES = {
    "new delhi": "07", "delhi": "07", "gurugram": "06", "gurgaon": "06",
    "faridabad": "06", "noida": "09", "ghaziabad": "09", "mumbai": "27",
    "pune": "27", "bengaluru": "29", "bangalore": "29", "chennai": "33",
    "coimbatore": "33", "hyderabad": "36", "kolkata": "19", "orissa": "21",
    "pondicherry": "34", "j&k": "01",
}

PAN_ENTITY_TYPES = {
    "C": "Company", "P": "Individual / Proprietor", "F": "Firm / LLP",
    "H": "Hindu Undivided Family", "A": "Association of Persons",
    "T": "Trust", "B": "Body of Individuals", "L": "Local Authority",
    "J": "Artificial Juridical Person", "G": "Government",
}

# Which PAN 4th characters are acceptable for each declared entity type.
ENTITY_PAN_RULES = {
    "Private Limited": {"C"},
    "Public Limited": {"C"},
    "LLP": {"F"},
    "Partnership": {"F"},
    "Sole Proprietorship": {"P"},
    "Trust / Society": {"T", "A", "B"},
    "Other": set(PAN_ENTITY_TYPES),
}


def normalize_gstin(value: str) -> str:
    return re.sub(r"\s+", "", (value or "")).upper()


def gstin_format_ok(gstin: str) -> bool:
    return bool(GSTIN_REGEX.match(normalize_gstin(gstin)))


def gstin_check_digit(first14: str) -> str:
    """Official GSTN mod-36 check character for the first 14 characters."""
    total = 0
    for i, ch in enumerate(first14.upper()):
        value = _GST_CHARSET.index(ch)
        product = value * (2 if i % 2 else 1)
        total += product // 36 + product % 36
    return _GST_CHARSET[(36 - total % 36) % 36]


def gstin_checksum_ok(gstin: str) -> bool:
    gstin = normalize_gstin(gstin)
    if not gstin_format_ok(gstin):
        return False
    return gstin_check_digit(gstin[:14]) == gstin[14]


def gstin_state(gstin: str):
    code = normalize_gstin(gstin)[:2]
    return code, GST_STATE_CODES.get(code)


def pan_from_gstin(gstin: str) -> str:
    return normalize_gstin(gstin)[2:12]


def pan_entity_type(pan: str):
    if len(pan) < 4:
        return None, None
    return pan[3], PAN_ENTITY_TYPES.get(pan[3])


def detect_state_code_in_text(text: str):
    """Return the GST state code for the state/city named in an address, or None."""
    lowered = (text or "").lower()
    names = {v.lower(): k for k, v in GST_STATE_CODES.items() if k not in ("97", "99", "28")}
    names.update(_STATE_ALIASES)
    # Indian addresses end with "..., City, State PIN", so the match that ends
    # LAST is the real location; earlier hits are usually building or bank
    # names ("Kerala Bhavan", "Tamil Nadu Mercantile Bank"). Ties go to the
    # longer name so "andhra pradesh" beats a shorter overlapping match.
    best = None
    for name, code in names.items():
        for m in re.finditer(r"\b" + re.escape(name) + r"\b", lowered):
            key = (m.end(), len(name))
            if best is None or key > best[0]:
                best = (key, code)
    return best[1] if best else None


# ------------------------------------------------------------ IFSC / CIN ----
IFSC_REGEX = re.compile(r"^[A-Z]{4}0[A-Z0-9]{6}$")
CIN_REGEX = re.compile(r"\b[LU][0-9]{5}[A-Z]{2}[0-9]{4}(?:PTC|PLC|NPL|OPC|FTC|GOI|SGC|ULL|ULT|GAP|FLC|GAT)[0-9]{6}\b")
LLPIN_REGEX = re.compile(r"\b[A-Z]{3}-[0-9]{4}\b")


def ifsc_format_ok(ifsc: str) -> bool:
    return bool(IFSC_REGEX.match((ifsc or "").strip().upper()))


def extract_cin(text: str):
    m = CIN_REGEX.search((text or "").upper())
    return m.group(0) if m else None


def normalize_account(acct: str) -> str:
    """Drop spaces and hyphens people type for readability ("5010 0234-5678")."""
    return re.sub(r"[\s\-]", "", acct or "")


def account_number_ok(acct: str) -> bool:
    return bool(re.fullmatch(r"[0-9]{9,18}", normalize_account(acct)))


def mask_account(acct: str) -> str:
    acct = normalize_account(acct)
    if len(acct) <= 4:
        return acct
    return "X" * (len(acct) - 4) + acct[-4:]


# ---------------------------------------------------------- Name matching --
_SUFFIXES = [
    (r"\bpvt\b\.?", "private"), (r"\bpvt\.", "private"),
    (r"\bltd\b\.?", "limited"), (r"\bltd\.", "limited"),
    (r"\bco\b\.?", "company"), (r"\bcorp\b\.?", "corporation"),
    (r"\binc\b\.?", "incorporated"), (r"&", " and "),
    (r"\bm/s\b\.?", ""),
]


def normalize_name(name: str) -> str:
    s = (name or "").lower()
    for pattern, repl in _SUFFIXES:
        s = re.sub(pattern, repl, s)
    s = re.sub(r"[^a-z0-9 ]", " ", s)
    return re.sub(r"\s+", " ", s).strip()


# Generic legal-form words that carry no identity ("XYZ Traders Private Limited").
_LEGAL_WORDS = {"private", "limited", "llp", "opc", "company", "corporation", "incorporated"}


def core_name(name: str) -> str:
    """Normalized name without legal-form words: the distinctive part."""
    return " ".join(w for w in normalize_name(name).split() if w not in _LEGAL_WORDS)


def name_similarity(a: str, b: str) -> float:
    full = fuzz.token_sort_ratio(normalize_name(a), normalize_name(b))
    ca, cb = core_name(a), core_name(b)
    if not ca or not cb:
        return full
    # Shared suffixes ("Traders Private Limited") inflate the full-name score,
    # so also score the distinctive part and keep the stricter of the two.
    return min(full, fuzz.token_sort_ratio(ca, cb))


def name_in_text(name: str, text: str, threshold: float = 85.0):
    """Fuzzy-search a name inside OCR text. Returns (found, best_score)."""
    target = normalize_name(name)
    haystack = normalize_name(text)
    if not target or not haystack or not core_name(name):
        # A name made only of legal words ("Private Limited") identifies nobody.
        return False, 0.0
    if re.search(r"\b" + re.escape(target) + r"\b", haystack):
        return True, 100.0
    score = fuzz.partial_token_sort_ratio(target, haystack)
    # Short names ("Apex") fuzzy-match inside unrelated words ("Apexon"), so
    # they only count as found via the whole-word match above.
    if len(target) < 8:
        return False, score
    return score >= threshold, float(score)
