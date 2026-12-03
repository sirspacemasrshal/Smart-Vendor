# SmartVendor — v2 (Phases 6–8 implemented)

Vendor onboarding with OCR, deterministic compliance rules, official-registry
verification, an AI risk auditor and a human-in-the-loop audit trail.

## Quick start (Windows / PowerShell)

```powershell
cd SmartVendor
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
copy .env.example .env          # then edit .env
python test_ocr.py              # confirms Tesseract is found
python samples\make_samples.py  # creates test PDFs (re-run every ~90 days)
python -m pytest -q             # 52 tests
python -m streamlit run app.py
```

On macOS or Linux, use `source .venv/bin/activate` and `cp .env.example .env`.
With Docker, run `docker build -t smartvendor . && docker run -p 8501:8501 --env-file .env smartvendor`.

Your existing `smartvendor.db` is upgraded in place the first time the app starts. New columns
and tables are added, and the old records are kept.

## What changed vs. v1

| Area | Implemented |
|---|---|
| **Phase 6 – registries** (`utils/gov_verify.py`) | Live GSTIN lookup (must be Active and the legal name must match), MCA/CIN check including disqualified directors, PAN verification, IFSC lookup (free Razorpay API), penny-drop holder-name match, and internal blacklist screening. Provider is chosen by `VERIFICATION_PROVIDER` = `off` / `mock` / `gsp`. |
| **Phase 7A – documents** (`utils/extractor.py`) | Scanned PDFs fall back to 300-DPI OCR. OpenCV preprocessing (denoise, deskew, Otsu). Blur detection. Password-protected or corrupt files show a friendly error. 10 MB / 5-page caps. QR decoding and PDF signature check. Files OCR can't read are sent to Gemini directly. |
| **Phase 7B – business logic** (`utils/validators.py`, `utils/verifier.py`) | GSTIN mod-36 checksum, GSTIN state code vs. address, PAN 4th character vs. declared entity type, fuzzy name matching (Pvt./Ltd. normalization), sole-proprietor rule, 90-day bank-proof recency, account-number and IFSC checks. Duplicates are classed as exact GSTIN, branch (same PAN) or name-only. |
| **Phase 7C – AI** (`utils/ai_engine.py`, `utils/decision.py`) | Pydantic `response_schema`, `<document_content>` isolation, prompt-injection flag, 503/429 jittered backoff. **The AI can only escalate a case, never approve it.** |
| **Phase 8 – workflow** | Officer Approve / Reject / Request Clarification with a mandatory comment, `audit_logs` table, password-gated dashboard, blacklist tab, evidence files kept with SHA-256 (optionally encrypted), account numbers masked or encrypted, CSV export, server-side API key, Dockerfile, pytest suite. |

Statuses: `Approved`, `Review`, `Pending`, `Rejected`, `Clarification Requested`.

## Important finding in the v1 test data
The sample GSTIN `07AABCU9603R1ZM` **fails the official checksum** (the check digit should be `P`).
Its state code is also Delhi (07) while the address is in Haryana (06). The new samples use `06AABCU9603R1ZR`,
which is valid. v1 Test Case 1 will now correctly go to Review.

## Going live with a real GST/KYC provider
1. Sign up with a provider (Sandbox.co.in, Setu, Karza/Perfios, Surepass, Signzy, Gridlines...).
2. Set `VERIFICATION_PROVIDER=gsp`, `GSP_BASE_URL` and `GSP_API_KEY`.
3. Check the `PATHS` dict and the auth headers in `utils/gov_verify.py` against your provider's docs.
   Every aggregator differs slightly, so this adapter is a starting point and has not been tested against a live provider.

## Not yet done (next steps)
- PostgreSQL + SQLAlchemy/Alembic. Only `utils/db.py` needs replacing.
- S3/GCS evidence storage. Only `utils/storage.save_evidence/load_evidence` need replacing.
- A FastAPI + Celery worker. `utils/pipeline.process_submission` is already UI-independent.
- SSO for officers, a separate public vendor portal, and RBI/SEBI/OFAC watchlist feeds.

Remember that Streamlit doesn't reload `utils/` on browser refresh. Restart the server after you edit those files.
