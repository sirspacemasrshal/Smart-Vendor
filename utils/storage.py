"""Evidence storage and field encryption.

Original uploads are kept (content-addressed by SHA-256) so auditors can see
exactly what the vendor submitted. Local folder by default; swap
save_evidence() for an S3 / GCS / Azure Blob upload in production.

If SMARTVENDOR_FERNET_KEY is set, files and bank account numbers are
encrypted at rest. Generate a key with:
    python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
"""
import os
from pathlib import Path

EVIDENCE_DIR = Path(os.getenv("EVIDENCE_DIR", "evidence"))


def _fernet():
    key = os.getenv("SMARTVENDOR_FERNET_KEY")
    if not key:
        return None
    from cryptography.fernet import Fernet
    return Fernet(key.encode())


def encryption_enabled():
    return _fernet() is not None


def encrypt_text(value):
    f = _fernet()
    return f.encrypt(value.encode()).decode() if (f and value) else None


def decrypt_text(token):
    f = _fernet()
    return f.decrypt(token.encode()).decode() if (f and token) else None


def save_evidence(vendor_id, label, filename, data, sha256):
    folder = EVIDENCE_DIR / str(vendor_id)
    folder.mkdir(parents=True, exist_ok=True)
    ext = Path(filename).suffix.lower() or ".bin"
    f = _fernet()
    path = folder / f"{sha256}{ext}{'.enc' if f else ''}"
    path.write_bytes(f.encrypt(data) if f else data)
    return {"label": label, "filename": filename, "sha256": sha256,
            "path": str(path), "encrypted": bool(f)}


def load_evidence(meta):
    path = Path(meta["path"])
    if not path.exists():
        return None
    data = path.read_bytes()
    if meta.get("encrypted"):
        f = _fernet()
        if f is None:
            return None
        data = f.decrypt(data)
    return data
