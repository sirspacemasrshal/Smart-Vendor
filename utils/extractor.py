"""Document ingestion: PDF text, scanned-PDF OCR fallback, image OCR with
OpenCV preprocessing, blur detection, QR decoding and PDF signature check."""
import hashlib
import io
import os
import platform
import shutil

import pymupdf
import pytesseract
from PIL import Image

try:
    import cv2
    import numpy as np
except ImportError:  # OpenCV is optional; OCR still works without it.
    cv2 = None
    np = None

try:
    from pyzbar import pyzbar
except Exception:  # pyzbar needs the zbar shared library; optional.
    pyzbar = None

MAX_FILE_MB = int(os.getenv("MAX_UPLOAD_MB", "10"))
MAX_PAGES = int(os.getenv("MAX_OCR_PAGES", "5"))
MIN_TEXT_CHARS = 30
BLUR_THRESHOLD = 60.0
OCR_LANGS = os.getenv("TESSERACT_LANGS", "eng")


def _configure_tesseract():
    explicit = os.getenv("TESSERACT_CMD")
    if explicit:
        pytesseract.pytesseract.tesseract_cmd = explicit
        return
    if shutil.which("tesseract"):
        return
    if platform.system() == "Windows":
        for candidate in (
            r"C:\Program Files\Tesseract-OCR\tesseract.exe",
            r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe",
        ):
            if os.path.exists(candidate):
                pytesseract.pytesseract.tesseract_cmd = candidate
                return


_configure_tesseract()


class UnreadableDocumentError(Exception):
    """Raised when a document cannot be opened or read at all."""


# ------------------------------------------------------------ helpers -----
def _blur_score(pil_img):
    if cv2 is None:
        return None
    gray = cv2.cvtColor(np.array(pil_img.convert("RGB")), cv2.COLOR_RGB2GRAY)
    return float(cv2.Laplacian(gray, cv2.CV_64F).var())


def _preprocess(pil_img):
    """Grayscale, denoise, deskew and Otsu-threshold an image for Tesseract."""
    if cv2 is None:
        return pil_img.convert("L")
    gray = cv2.cvtColor(np.array(pil_img.convert("RGB")), cv2.COLOR_RGB2GRAY)
    h, w = gray.shape
    if max(h, w) < 1500:  # upscale small photos; Tesseract likes ~300 DPI
        scale = 1500 / max(h, w)
        gray = cv2.resize(gray, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
    gray = cv2.fastNlMeansDenoising(gray, h=10)
    # Deskew based on the minimum-area rectangle of dark pixels.
    inverted = cv2.bitwise_not(gray)
    _, bw = cv2.threshold(inverted, 0, 255, cv2.THRESH_BINARY | cv2.THRESH_OTSU)
    coords = np.column_stack(np.where(bw > 0))
    if len(coords) > 50:
        angle = cv2.minAreaRect(coords)[-1]
        angle = -(90 + angle) if angle < -45 else -angle
        if angle > 45:
            angle -= 90
        if 0.5 < abs(angle) < 15:
            hh, ww = gray.shape
            matrix = cv2.getRotationMatrix2D((ww // 2, hh // 2), angle, 1.0)
            gray = cv2.warpAffine(gray, matrix, (ww, hh), flags=cv2.INTER_CUBIC,
                                  borderMode=cv2.BORDER_REPLICATE)
    _, thresh = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY | cv2.THRESH_OTSU)
    return Image.fromarray(thresh)


def _ocr(pil_img):
    try:
        # psm 3 = automatic layout; rotation handled by deskew above.
        return pytesseract.image_to_string(_preprocess(pil_img), lang=OCR_LANGS, config="--psm 3")
    except pytesseract.TesseractNotFoundError as exc:
        raise UnreadableDocumentError(
            "Tesseract OCR is not installed or not on PATH. Install it or set TESSERACT_CMD."
        ) from exc


def _decode_qr(pil_img):
    if pyzbar is None:
        return []
    try:
        return [c.data.decode("utf-8", "ignore") for c in pyzbar.decode(pil_img)]
    except Exception:
        return []


def _signature_info(doc):
    """Report whether the PDF carries digital signature fields.

    Full cryptographic validation needs pyHanko + trust roots; here we flag
    presence so officers know a signed original exists, and pyHanko is used
    when installed.
    """
    info = {"has_signature": False, "valid": None, "detail": "No digital signature found."}
    try:
        for page in doc:
            for widget in page.widgets() or []:
                if widget.field_type == pymupdf.PDF_WIDGET_TYPE_SIGNATURE:
                    info["has_signature"] = True
                    info["detail"] = "Digital signature field present (not cryptographically validated)."
                    break
    except Exception:
        pass
    return info


def _validate_signature_with_pyhanko(file_bytes, info):
    if not info["has_signature"]:
        return info
    try:
        from pyhanko.pdf_utils.reader import PdfFileReader
        from pyhanko.sign.validation import validate_pdf_signature
    except ImportError:
        return info
    try:
        reader = PdfFileReader(io.BytesIO(file_bytes))
        sigs = reader.embedded_signatures
        if sigs:
            status = validate_pdf_signature(sigs[0])
            info["valid"] = bool(status.intact and status.valid)
            info["detail"] = (
                "Signature intact; document not modified after signing."
                if status.intact else "Signature BROKEN — document modified after signing."
            )
    except Exception as exc:
        info["detail"] = f"Signature present but could not be validated: {exc}"
    return info


# ------------------------------------------------------------- public -----
def extract_document(uploaded_file) -> dict:
    """Extract everything useful from an uploaded file.

    Returns a dict:
      text, error, pages_read, truncated, ocr_used, blur_score,
      qr_payloads, signature, sha256, bytes, filename
    """
    result = {
        "text": "", "error": None, "pages_read": 0, "truncated": False,
        "ocr_used": False, "blur_score": None, "qr_payloads": [],
        "signature": {"has_signature": False, "valid": None, "detail": "N/A"},
        "sha256": None, "bytes": b"", "filename": getattr(uploaded_file, "name", "upload"),
    }
    try:
        data = uploaded_file.getvalue() if hasattr(uploaded_file, "getvalue") else uploaded_file.read()
    except Exception as exc:
        result["error"] = f"Could not read upload: {exc}"
        return result

    result["bytes"] = data
    result["sha256"] = hashlib.sha256(data).hexdigest()

    if len(data) > MAX_FILE_MB * 1024 * 1024:
        result["error"] = f"File exceeds the {MAX_FILE_MB} MB limit. Please upload a smaller file."
        return result

    name = result["filename"].lower()
    try:
        if name.endswith(".pdf"):
            _extract_pdf(data, result)
        else:
            _extract_image(data, result)
    except UnreadableDocumentError as exc:
        result["error"] = str(exc)
    except Exception as exc:  # never crash the UI on a bad upload
        result["error"] = f"Unexpected error while reading the document: {exc}"

    result["text"] = (result["text"] or "").strip()
    if not result["error"] and len(result["text"]) < MIN_TEXT_CHARS:
        result["error"] = "Very little readable text found. Please upload a clearer copy."
    return result


def _extract_pdf(data, result):
    try:
        doc = pymupdf.open(stream=data, filetype="pdf")
    except Exception as exc:
        raise UnreadableDocumentError(
            "This PDF is corrupted or not a valid PDF. Please re-upload the file."
        ) from exc

    if doc.needs_pass:
        raise UnreadableDocumentError(
            "This PDF is password-protected. Please remove the password and re-upload."
        )

    result["signature"] = _validate_signature_with_pyhanko(data, _signature_info(doc))
    page_count = doc.page_count
    result["truncated"] = page_count > MAX_PAGES
    texts = []
    for i, page in enumerate(doc):
        if i >= MAX_PAGES:
            break
        page_text = page.get_text()
        need_raster = len(page_text.strip()) < MIN_TEXT_CHARS
        pix = page.get_pixmap(dpi=300 if need_raster else 150)
        img = Image.open(io.BytesIO(pix.tobytes("png")))
        result["qr_payloads"].extend(_decode_qr(img))
        if need_raster:  # scanned / image-only page
            page_text = _ocr(img)
            result["ocr_used"] = True
            if result["blur_score"] is None:
                result["blur_score"] = _blur_score(img)
        texts.append(page_text)
        result["pages_read"] += 1
    doc.close()
    result["text"] = "\n".join(texts)


def _extract_image(data, result):
    try:
        img = Image.open(io.BytesIO(data))
        img.load()
    except Exception as exc:
        raise UnreadableDocumentError("This image is corrupted or in an unsupported format.") from exc

    result["blur_score"] = _blur_score(img)
    if result["blur_score"] is not None and result["blur_score"] < BLUR_THRESHOLD:
        raise UnreadableDocumentError(
            f"Image is too blurry to read reliably (sharpness {result['blur_score']:.0f}). "
            "Please retake the photo in good light, holding the camera steady."
        )
    result["qr_payloads"] = _decode_qr(img)
    result["text"] = _ocr(img)
    result["ocr_used"] = True
    result["pages_read"] = 1


def extract_text_from_file(uploaded_file) -> str:
    """Backwards-compatible helper used by older code: returns text only."""
    return extract_document(uploaded_file)["text"]
