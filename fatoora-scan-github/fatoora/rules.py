"""Rule-based invoice reader: ZATCA QR + PDF text layer + Tesseract OCR + regular expressions. No AI models.

Priority of sources:
  1. ZATCA QR code      -> seller, VAT number, date, total, VAT (exact, machine-readable)
  2. PDF text layer     -> invoice number, buyer VAT, subtotal ... (exact for digital PDFs)
  3. Tesseract OCR      -> same as 2, for photos/scans (needs Tesseract installed)
Line items: simple 'description qty price' rows are read, and kept only if they add up to the totals.
"""
import io
import re
import shutil
from datetime import date
from typing import Optional

from .qr import ZatcaQR, decode_qr_from_image
from .schemas import Invoice, LineItem, _to_date, _to_number

AR_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩٫٬", "0123456789.,")
NUM = r"([\d,]+\.\d{1,2}|[\d,]{2,})"


# ------------------------------------------------------------------ getting text + images
def pdf_pages(data: bytes, max_pages: int = 3) -> tuple[str, list[bytes]]:
    import pypdfium2 as pdfium

    pdf = pdfium.PdfDocument(data)
    texts, images = [], []
    for i in range(min(len(pdf), max_pages)):
        page = pdf[i]
        texts.append(page.get_textpage().get_text_range())
        buf = io.BytesIO()
        page.render(scale=3).to_pil().save(buf, format="PNG")
        images.append(buf.getvalue())
    return "\n".join(texts), images


def tesseract_available() -> bool:
    try:
        import pytesseract
    except ImportError:
        return False
    if shutil.which("tesseract"):
        return True
    win = r"C:\Program Files\Tesseract-OCR\tesseract.exe"  # default Windows install path
    if shutil.os.path.exists(win):
        pytesseract.pytesseract.tesseract_cmd = win
        return True
    return False


def ocr(img_bytes: bytes) -> str:
    import pytesseract
    from PIL import Image

    img = Image.open(io.BytesIO(img_bytes)).convert("L")
    if img.width < 2000:  # small screenshots OCR much better when upscaled
        f = 2000 / img.width
        img = img.resize((int(img.width * f), int(img.height * f)), Image.LANCZOS)
    langs = "ara+eng" if "ara" in pytesseract.get_languages(config="") else "eng"
    return pytesseract.image_to_string(img, lang=langs, config="--psm 6")


# ------------------------------------------------------------------ regex parsers
def _amount_after(text: str, labels: list[str]) -> Optional[float]:
    """First number on the same line as (or right after) any label."""
    for label in labels:
        for m in re.finditer(label, text, flags=re.IGNORECASE):
            line_end = text.find("\n", m.end())
            window = text[max(0, text.rfind("\n", 0, m.start())): line_end if line_end != -1 else None]
            nums = [n for n in re.findall(NUM, window) if not re.fullmatch(r"1[05]", n.replace(",", ""))]
            if nums:
                return _to_number(nums[-1])
    return None


def parse_text(text: str) -> dict:
    t = text.translate(AR_DIGITS)
    out: dict = {}

    vat_numbers = []
    # numbers printed next to a VAT label, even if invalid (validation will flag them)
    for m in re.finditer(r"(?:الرقم\s*الضريبي|رقم\s*ضريبي|الرقم\s*الضريبى|vat\s*(?:no|number|reg)|tax\s*id|trn)\D{0,12}((?:\d ?){15})(?!\d)", t, re.I):
        vat_numbers.append(m.group(1).replace(" ", ""))
    # 15 digits starting/ending with 3; allow single spaces inside ("300 7152 7370 0003")
    vat_numbers += [m.replace(" ", "") for m in re.findall(r"(?<![\d ])3(?: ?\d){13} ?3(?!\d)|(?<!\d)3\d{13}3(?!\d)", t)]
    vat_numbers = list(dict.fromkeys(vat_numbers))
    if vat_numbers:
        out["vendor_vat_number"] = vat_numbers[0]
        if len(vat_numbers) > 1:
            out["buyer_vat_number"] = vat_numbers[1]

    m = re.search(r"(?:invoice\s*(?:no|number|#)\.?|ر.م\s*الفاتورة|فاتورة\s*رقم)\s*[:#]*\s*#?\s*([A-Z0-9][A-Z0-9\-/]{1,30})", t, re.I)
    if not m:  # Arabic label printed after the value (RTL)
        m = re.search(r"#?([A-Z0-9][A-Z0-9\-/]{1,30})\s*:?\s*ر.م\s*الفاتورة", t, re.I) \
            or re.search(r"(?:اغلاق|إغلاق)\s*الفاتورة\s*#?(\d{1,20})", t)
    if m:
        out["invoice_number"] = m.group(1).strip()

    date_re = r"(\d{4}[/\-.]\d{1,2}[/\-.]\d{1,2}|\d{1,2}[/\-.]\d{1,2}[/\-.]\d{4})"
    m = None
    for label in (r"invoice\s*date", r"تاريخ\s*الفاتورة", r"issue\s*date", r"(?<!supply\s)\bdate\b", r"التاريخ", r"(?<!ال)تاريخ(?!\s*التوريد)"):
        m = re.search(label + r"\D{0,15}" + date_re, t, re.I) or re.search(date_re + r"\s*:?\s*" + label, t, re.I)
        if m:
            break
    m = m or re.search(date_re, t)
    if m:
        d = _to_date(m.group(1))
        if isinstance(d, date):
            out["invoice_date"] = d

    out["total"] = _amount_after(t, [r"grand\s*total", r"total\s*\(?incl", r"شامل\s*الضريبة", r"الإجمالي\s*شامل",
                                      r"total\s*amount", r"net\s*total", r"المبلغ\s*الإجمالي", r"الإجمالي\s*النهائي",
                                      r"^\s*total\b", r"(?:المجموع|الإجمالي|الاجمالي)(?!\s*(?:الفرعي|قبل|غير))"])
    out["vat_amount"] = _amount_after(t, [r"vat\s*(?:amount|total)", r"total\s*vat", r"ضريبة\s*القيمة\s*المضافة",
                                           r"\bvat\b\s*\d{0,2}\s*%"])
    out["subtotal"] = _amount_after(t, [r"sub\s*-?\s*total", r"قبل\s*الضريبة", r"المجموع\s*الفرعي", r"غير\s*شامل",
                                         r"total\s*\(?excl", r"taxable\s*amount"])
    m = re.search(r"(?:ضريبة|vat)[^\n%]{0,30}?(\d{1,2})\s*%|(\d{1,2})\s*%[^\n]{0,10}(?:ضريبة|vat)", t, re.I)
    if m:
        out["vat_rate"] = float(m.group(1) or m.group(2))
    out["vat_inclusive"] = bool(re.search(r"يشمل\s*(?:ال)?ضريبة|شامل\s*(?:ال)?ضريبة|incl(?:uding|\.)?\s*vat|vat\s*incl", t, re.I))
    out["lines"] = parse_lines(t)
    # Seller name: usually in the header, the first line that looks like a company name
    company = re.compile(r"(مؤسسة|شركة|مصنع|مكتب|\bco\b\.?|company|\best\b|establishment|llc|ltd|trading|services)", re.I)
    head = [re.sub(r"[\u200e\u200f|]", "", l).strip() for l in t.splitlines() if l.strip()][:6]
    for line in head:
        if company.search(line) and not re.search(r"invoice|فاتورة|tax|ضريب", line, re.I):
            out["vendor_name"] = re.sub(r"\s{2,}", " ", line)[:80]
            break
    return {k: v for k, v in out.items() if v is not None}


LINE_RE = re.compile(r"^\s*(?P<desc>\S.*?\S)\s+(?P<qty>\d+(?:\.\d+)?)\s+(?P<price>[\d,]+(?:\.\d{1,2})?)\s*$")
HEADER_WORDS = re.compile(r"المجموع|الإجمالي|الاجمالي|ضريبة|total|vat|subtotal|الكمية|السعر|qty|price|تاريخ|date", re.I)


def parse_lines(text: str) -> list[dict]:
    """Rows that look like 'description  qty  price'. Kept only if they add up (checked in reconcile_lines)."""
    rows = []
    for raw in text.splitlines():
        line = re.sub(r"[\u200e\u200f]", "", raw)
        m = LINE_RE.match(line)
        if m and not HEADER_WORDS.search(m.group("desc")):
            rows.append({"description": m.group("desc"), "qty_raw": m.group("qty"),
                         "price": _to_number(m.group("price"))})
    return rows


def reconcile_lines(rows: list[dict], subtotal: Optional[float], total: Optional[float], rate: float) -> list[dict]:
    """Pick quantities that make the lines add up to the subtotal or total.
    OCR often drops decimal points ('1.0' -> '10'), so '10' may also mean 1.0."""
    import itertools

    if not rows or len(rows) > 15:
        return []
    options = []
    for r in rows:
        q = float(r["qty_raw"])
        alts = [q]
        if "." not in r["qty_raw"] and r["qty_raw"].endswith("0") and q >= 10:
            alts.append(q / 10)
        options.append(alts)
    for qtys in itertools.product(*options):
        amounts = [q * r["price"] for q, r in zip(qtys, rows)]
        s = round(sum(amounts), 2)
        for target, incl in ((subtotal, False), (total, True)):
            if target is not None and abs(s - target) <= 0.05:
                div = (1 + rate / 100) if incl else 1
                return [{"description": r["description"], "quantity": q,
                         "unit_price": round(r["price"] / div, 2), "vat_rate": rate,
                         "line_total": round(q * r["price"] / div, 2)} for q, r in zip(qtys, rows)]
    return []


# ------------------------------------------------------------------ main entry
def _extract_with_rules_and_qr(data: bytes, filename: str) -> tuple[Invoice, Optional[ZatcaQR]]:
    notes: list[str] = []
    is_pdf = filename.lower().endswith(".pdf")
    text, images = (pdf_pages(data) if is_pdf else ("", [data]))

    # 1. QR
    qr: Optional[ZatcaQR] = None
    for img in images:
        qr = decode_qr_from_image(img)
        if qr:
            break
    if not qr:
        notes.append("No ZATCA QR code found or readable.")

    # 2/3. text
    if not text.strip():
        if tesseract_available():
            text = "\n".join(ocr(img) for img in images)
        else:
            notes.append("Tesseract OCR is not installed, so only the QR code was read (see README).")
    found = parse_text(text) if text.strip() else {}

    # merge: QR wins for the fields it carries
    vendor_name = (qr.seller_name if qr else None) or found.get("vendor_name")
    if not vendor_name:
        vendor_name = "UNKNOWN - please fill"
    elif not qr:
        notes.append("Vendor name guessed from the header text; please check it.")
    vendor_vat = (qr.vat_number if qr else None) or found.get("vendor_vat_number")
    if qr and found.get("vendor_vat_number") == qr.vat_number and found.get("buyer_vat_number"):
        buyer_vat = found["buyer_vat_number"]
    else:
        buyer_vat = next((v for v in [found.get("buyer_vat_number"), found.get("vendor_vat_number")]
                          if v and v != vendor_vat), None)

    inv_date = None
    if qr and qr.timestamp:
        inv_date = _to_date(qr.timestamp[:10])
    if not isinstance(inv_date, date):
        inv_date = found.get("invoice_date")
    if not isinstance(inv_date, date):
        inv_date = date.today()
        notes.append("Invoice date not found; set to today, please correct.")

    total = qr.total if qr and qr.total is not None else found.get("total")
    vat = qr.vat_amount if qr and qr.vat_amount is not None else found.get("vat_amount")
    subtotal = found.get("subtotal")

    # cross-check printed text against QR (a mismatch is a red flag)
    if qr and qr.total is not None and found.get("total") is not None and abs(qr.total - found["total"]) > 0.05:
        notes.append(f"QR total {qr.total:,.2f} differs from printed total {found['total']:,.2f}.")
    if qr and qr.vat_amount is not None and found.get("vat_amount") is not None and abs(qr.vat_amount - found["vat_amount"]) > 0.05:
        notes.append(f"QR VAT {qr.vat_amount:,.2f} differs from printed VAT {found['vat_amount']:,.2f}.")

    if qr and qr.total is not None and qr.vat_amount is not None:
        # The QR's total and VAT belong together; never mix them with a subtotal read from the text
        qr_subtotal = round(qr.total - qr.vat_amount, 2)
        if subtotal is not None and abs(subtotal - qr_subtotal) > 0.05:
            notes.append(f"Printed subtotal {subtotal:,.2f} ignored; using QR total − VAT = {qr_subtotal:,.2f}.")
        subtotal = qr_subtotal
    if subtotal is None and total is not None and vat is not None:
        subtotal = round(total - vat, 2)

    from .validate import vat_rate_for
    rate = found.get("vat_rate") or vat_rate_for(inv_date)
    lines = [LineItem(**l) for l in reconcile_lines(found.get("lines", []), subtotal, total, rate)]
    if found.get("lines") and not lines:
        notes.append("Found item rows but they don't add up to the totals, so they were skipped.")
    if total is None:
        notes.append("Total not found, please fill.")
    if not found.get("invoice_number"):
        notes.append("Invoice number not found, please fill.")
    if not lines:
        notes.append("Line items not read; add them in the table if you need them.")

    return Invoice(
        vendor_name=vendor_name,
        vendor_vat_number=vendor_vat,
        invoice_number=found.get("invoice_number", ""),
        invoice_date=inv_date,
        currency="SAR",
        buyer_vat_number=buyer_vat,
        lines=lines,
        subtotal=subtotal or 0.0,
        vat_amount=vat or 0.0,
        total=total or 0.0,
        confidence_notes=" ".join(notes) or None,
    ), qr


def extract_with_rules(data: bytes, filename: str) -> Invoice:
    """Extract an Invoice using deterministic rules (ZATCA QR + PDF text + Tesseract OCR)."""
    inv, _ = _extract_with_rules_and_qr(data, filename)
    return inv
