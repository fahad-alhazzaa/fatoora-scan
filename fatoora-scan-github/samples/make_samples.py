"""Generates the bundled sample invoices + ground_truth.json.  python samples/make_samples.py"""
import json
from pathlib import Path

import sys

import qrcode
from PIL import Image, ImageDraw, ImageFont

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from fatoora.qr import build_tlv  # noqa: E402

HERE = Path(__file__).parent
FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
BOLD = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"

INVOICES = {
    # Correct invoice
    "invoice_1_valid.png": {
        "vendor_name": "Al Noor Office Supplies Co.", "vendor_vat_number": "300123456700003",
        "invoice_number": "INV-2026-0481", "invoice_date": "2026-11-18", "currency": "SAR",
        "buyer_name": "Fahad Trading Est.", "buyer_vat_number": "310987654300003",
        "lines": [
            {"description": "A4 Paper (box of 5 reams)", "quantity": 10, "unit_price": 95.0, "vat_rate": 15, "line_total": 950.0},
            {"description": "HP 305 Ink Cartridge", "quantity": 4, "unit_price": 120.0, "vat_rate": 15, "line_total": 480.0},
            {"description": "Office Chair", "quantity": 2, "unit_price": 650.0, "vat_rate": 15, "line_total": 1300.0},
        ],
        "subtotal": 2730.0, "vat_amount": 409.5, "total": 3139.5, "confidence_notes": None,
    },
    # Total printed wrong (should be 1,322.50)
    "invoice_2_math_error.png": {
        "vendor_name": "Riyadh Tech Solutions", "vendor_vat_number": "302468135790003",
        "invoice_number": "RTS-7731", "invoice_date": "2026-11-22", "currency": "SAR",
        "buyer_name": "Fahad Trading Est.", "buyer_vat_number": "310987654300003",
        "lines": [
            {"description": "Network switch 24-port", "quantity": 1, "unit_price": 850.0, "vat_rate": 15, "line_total": 850.0},
            {"description": "Installation service", "quantity": 1, "unit_price": 300.0, "vat_rate": 15, "line_total": 300.0},
        ],
        "subtotal": 1150.0, "vat_amount": 172.5, "total": 1372.5, "confidence_notes": None,
    },
    # VAT number has 14 digits
    "invoice_3_bad_vat_number.png": {
        "vendor_name": "Desert Rose Catering", "vendor_vat_number": "30055512340003",
        "invoice_number": "DRC-0092", "invoice_date": "2026-11-25", "currency": "SAR",
        "buyer_name": None, "buyer_vat_number": None,
        "lines": [
            {"description": "Lunch buffet (25 persons)", "quantity": 25, "unit_price": 48.0, "vat_rate": 15, "line_total": 1200.0},
        ],
        "subtotal": 1200.0, "vat_amount": 180.0, "total": 1380.0, "confidence_notes": None,
    },
}


def draw_invoice(inv: dict, path: Path) -> None:
    W, H = 1240, 1500
    img = Image.new("RGB", (W, H), "white")
    d = ImageDraw.Draw(img)
    f = lambda s, b=False: ImageFont.truetype(BOLD if b else FONT, s)  # noqa: E731
    ar = {"direction": "rtl", "language": "ar"}

    d.rectangle([0, 0, W, 150], fill=(20, 83, 45))
    d.text((60, 45), "TAX INVOICE", font=f(46, True), fill="white")
    d.text((W - 60, 45), "فاتورة ضريبية", font=f(46, True), fill="white", anchor="ra", **ar)

    y = 200
    d.text((60, y), inv["vendor_name"], font=f(34, True), fill="black")
    d.text((60, y + 50), f"VAT No. / الرقم الضريبي:  {inv['vendor_vat_number']}", font=f(24), fill="black")
    d.text((W - 60, y), f"Invoice No: {inv['invoice_number']}", font=f(26), fill="black", anchor="ra")
    d.text((W - 60, y + 45), f"Date / التاريخ: {inv['invoice_date']}", font=f(26), fill="black", anchor="ra")
    if inv.get("buyer_name"):
        d.text((60, y + 120), f"Bill to / العميل:  {inv['buyer_name']}", font=f(24), fill="black")
        d.text((60, y + 155), f"Buyer VAT:  {inv['buyer_vat_number']}", font=f(24), fill="black")

    y = 440
    cols = [60, 640, 780, 960, 1180]
    d.rectangle([40, y, W - 40, y + 60], fill=(235, 240, 235))
    for x, t, anchor in [(cols[0], "Description / الوصف", "la"), (cols[2], "Qty", "ra"),
                         (cols[3], "Unit price", "ra"), (cols[4], "Total (excl. VAT)", "ra")]:
        d.text((x, y + 15), t, font=f(22, True), fill="black", anchor=anchor)
    y += 80
    for l in inv["lines"]:
        d.text((cols[0], y), l["description"], font=f(24), fill="black")
        d.text((cols[2], y), f"{l['quantity']:g}", font=f(24), fill="black", anchor="ra")
        d.text((cols[3], y), f"{l['unit_price']:,.2f}", font=f(24), fill="black", anchor="ra")
        d.text((cols[4], y), f"{l['line_total']:,.2f}", font=f(24), fill="black", anchor="ra")
        y += 55
    d.line([40, y + 10, W - 40, y + 10], fill="gray", width=2)

    y += 50
    for label, val, bold in [("Subtotal / الإجمالي قبل الضريبة", inv["subtotal"], False),
                             ("VAT 15% / ضريبة القيمة المضافة", inv["vat_amount"], False),
                             ("Total / الإجمالي شامل الضريبة", inv["total"], True)]:
        d.text((700, y), label, font=f(24, bold), fill="black", anchor="ra")
        d.text((cols[4], y), f"SAR {val:,.2f}", font=f(26, bold), fill="black", anchor="ra")
        y += 55

    payload = build_tlv(inv["vendor_name"], inv["vendor_vat_number"], inv["invoice_date"] + "T10:30:00Z",
                        f"{inv['total']:.2f}", f"{inv['vat_amount']:.2f}")
    qr_img = qrcode.make(payload, box_size=6, border=2).convert("RGB").resize((240, 240))
    img.paste(qr_img, (60, H - 320))
    d.text((W - 60, H - 120), "شكراً لتعاملكم معنا — Thank you for your business", font=f(22), fill="gray",
           anchor="ra", **ar)
    img.save(path)


if __name__ == "__main__":
    for name, inv in INVOICES.items():
        draw_invoice(inv, HERE / name)
    (HERE / "ground_truth.json").write_text(json.dumps(INVOICES, indent=2, ensure_ascii=False), encoding="utf-8")
    print("wrote", len(INVOICES), "invoices")
