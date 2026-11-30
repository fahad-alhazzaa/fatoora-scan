"""The invoice data contract. Claude must fill this exact shape (via tool calling)."""
import re
from datetime import date, datetime
from typing import Optional

from pydantic import BaseModel, Field, field_validator


def _to_number(v):
    """Accept '1,300.00', 'SAR 95', '٩٥' etc. from less strict models."""
    if isinstance(v, str):
        v = v.translate(str.maketrans("٠١٢٣٤٥٦٧٨٩٫", "0123456789."))
        v = re.sub(r"[^\d.\-]", "", v.replace(",", ""))
        return float(v) if v not in ("", ".", "-") else 0.0
    return v


def _to_date(v):
    """Accept 2022-12-25, 2022/12/25, 25/12/2022, 25-12-2022."""
    if isinstance(v, str):
        s = v.strip().translate(str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789"))
        for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%d/%m/%Y", "%d-%m-%Y", "%Y.%m.%d", "%d.%m.%Y"):
            try:
                return datetime.strptime(s[:10], fmt).date()
            except ValueError:
                pass
    return v


class LineItem(BaseModel):
    description: str = Field(description="Item description as printed (keep Arabic if printed in Arabic)")
    quantity: float = Field(1, description="Quantity")
    unit_price: float = Field(description="Unit price excluding VAT")
    vat_rate: float = Field(15, description="VAT percent for this line, e.g. 15 or 0")
    line_total: float = Field(description="Line total excluding VAT = quantity x unit_price (after any line discount)")

    _nums = field_validator("quantity", "unit_price", "vat_rate", "line_total", mode="before")(_to_number)


class Invoice(BaseModel):
    vendor_name: str = Field(description="Seller / supplier name as printed")
    vendor_vat_number: Optional[str] = Field(None, description="Seller VAT registration number (الرقم الضريبي), digits only")
    invoice_number: str = Field(description="Invoice number (رقم الفاتورة)")
    invoice_date: date = Field(description="Issue date, ISO format. Convert Hijri dates to Gregorian if needed")
    currency: str = Field("SAR", description="ISO currency code")
    buyer_name: Optional[str] = Field(None, description="Buyer name if printed")
    buyer_vat_number: Optional[str] = Field(None, description="Buyer VAT number if printed")
    lines: list[LineItem] = Field(default_factory=list)
    subtotal: float = Field(description="Total excluding VAT (الإجمالي غير شامل الضريبة)")
    vat_amount: float = Field(description="Total VAT amount (ضريبة القيمة المضافة)")
    total: float = Field(description="Total including VAT (الإجمالي شامل الضريبة)")
    confidence_notes: Optional[str] = Field(
        None, description="Anything unreadable, ambiguous or guessed. Null if everything was clear"
    )

    _nums = field_validator("subtotal", "vat_amount", "total", mode="before")(_to_number)
    _date = field_validator("invoice_date", mode="before")(_to_date)

    @field_validator("vendor_vat_number", "buyer_vat_number", mode="before")
    @classmethod
    def _digits(cls, v):
        if isinstance(v, str):
            v = re.sub(r"\D", "", v.translate(str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789")))
            return v or None
        return v
