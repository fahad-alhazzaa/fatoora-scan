"""Read the ZATCA e-invoice QR code (no AI).

The QR holds Base64 of TLV records (Tag, Length, Value):
  1 seller name · 2 seller VAT number · 3 timestamp · 4 total incl. VAT · 5 VAT total
  (Phase 2 adds 6-9: invoice hash, signature, public key, certificate signature)
"""
import base64
from dataclasses import dataclass
from typing import Optional

TAGS = {1: "seller_name", 2: "vat_number", 3: "timestamp", 4: "total", 5: "vat_amount"}


@dataclass
class ZatcaQR:
    seller_name: Optional[str] = None
    vat_number: Optional[str] = None
    timestamp: Optional[str] = None
    total: Optional[float] = None
    vat_amount: Optional[float] = None
    raw: str = ""


def parse_tlv(payload: str) -> ZatcaQR:
    data = base64.b64decode(payload.strip() + "=" * (-len(payload.strip()) % 4))
    qr, i = ZatcaQR(raw=payload), 0
    while i + 2 <= len(data):
        tag, length = data[i], data[i + 1]
        value = data[i + 2: i + 2 + length]
        i += 2 + length
        if tag not in TAGS:
            if tag > 5:
                break  # Phase 2 binary fields; we only need 1-5
            continue
        text = value.decode("utf-8", errors="replace").strip()
        if tag in (4, 5):
            try:
                setattr(qr, TAGS[tag], float(text.replace(",", "")))
            except ValueError:
                pass
        else:
            setattr(qr, TAGS[tag], text)
    # A real ZATCA payload starts with tag 1 and carries at least seller + VAT no + total
    if data[:1] != b"\x01" or not (qr.seller_name and qr.vat_number and qr.total is not None):
        raise ValueError("QR is not a ZATCA TLV payload")
    return qr


def build_tlv(seller: str, vat: str, timestamp: str, total: str, vat_amount: str) -> str:
    """Encode a ZATCA Phase 1 QR payload (used for the sample invoices and tests)."""
    out = b""
    for tag, val in enumerate([seller, vat, timestamp, total, vat_amount], start=1):
        b = val.encode("utf-8")
        out += bytes([tag, len(b)]) + b
    return base64.b64encode(out).decode()


def decode_qr_from_image(img_bytes: bytes) -> Optional[ZatcaQR]:
    """Find and decode a ZATCA QR in an image. Tries several scales because scans vary."""
    import cv2
    import numpy as np

    img = cv2.imdecode(np.frombuffer(img_bytes, np.uint8), cv2.IMREAD_GRAYSCALE)
    if img is None:
        return None
    detector = cv2.QRCodeDetector()
    candidates = [img]
    for scale in (2.0, 0.5, 3.0):
        candidates.append(cv2.resize(img, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC))
    candidates.append(cv2.adaptiveThreshold(img, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY, 31, 10))

    for c in candidates:
        ok, texts, _, _ = detector.detectAndDecodeMulti(c)
        for t in (texts if ok else []):
            if t:
                try:
                    return parse_tlv(t)
                except Exception:
                    continue
    return None
