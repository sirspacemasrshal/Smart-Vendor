"""Quick check that Tesseract is installed and reachable (works on Windows/macOS/Linux)."""
import utils.extractor  # noqa: F401  (auto-detects the Tesseract path, honours TESSERACT_CMD)
import pytesseract

print("Tesseract Version:", pytesseract.get_tesseract_version())
print("OCR is ready!")
