"""Business rules: Saudi VAT number format, VAT math, required fields, duplicates."""
import re
from dataclasses import dataclass
from datetime import date
from typing import Callable, Literal, Optional

from .config import settings
from .schemas import Invoice


@dataclass
class Issue:
    level: Literal["error", "warning"]
    field: str
    message: str


VAT_NUMBER_RE = re.compile(r"^3\d{13}3$")  # ZATCA: 15 digits, starts and ends with 3


def vat_rate_for(d: date) -> float:
    """Saudi standard VAT: 5% from 2018-01-01, 15% from 2020-07-01."""
    return 5.0 if d < date(2020, 7, 1) else settings.vat_rate


def _close(a: float, b: float, tol: Optional[float] = None) -> bool:
    return abs(round(a - b, 4)) <= (settings.tolerance if tol is None else tol)


def validate(inv: Invoice, is_duplicate: Optional[Callable[[Optional[str], str], bool]] = None) -> list[Issue]:
    issues: list[Issue] = []
    err = lambda f, m: issues.append(Issue("error", f, m))  # noqa: E731
    warn = lambda f, m: issues.append(Issue("warning", f, m))  # noqa: E731

    # Required fields
    if not inv.vendor_name.strip():
        err("vendor_name", "Vendor name is missing.")
    if not inv.invoice_number.strip():
        err("invoice_number", "Invoice number is missing.")
    if inv.invoice_date > date.today():
        err("invoice_date", f"Invoice date {inv.invoice_date} is in the future.")

    if inv.total <= 0:
        err("total", "Total is zero or missing. Enter the invoice total before saving.")

    # VAT registration number
    vat_no = (inv.vendor_vat_number or "").replace(" ", "")
    if not vat_no:
        warn("vendor_vat_number", "No vendor VAT number. Input VAT may not be reclaimable without it.")
    elif not VAT_NUMBER_RE.match(vat_no):
        err("vendor_vat_number", f"'{vat_no}' is not a valid Saudi VAT number (15 digits, starts and ends with 3).")

    # Math
    if not _close(inv.subtotal + inv.vat_amount, inv.total):
        err("total", f"Subtotal {inv.subtotal:,.2f} + VAT {inv.vat_amount:,.2f} = "
                     f"{inv.subtotal + inv.vat_amount:,.2f}, but total says {inv.total:,.2f}.")
    rate = vat_rate_for(inv.invoice_date)
    expected_vat = sum(l.line_total * l.vat_rate / 100 for l in inv.lines) if inv.lines else inv.subtotal * rate / 100
    if not _close(inv.vat_amount, expected_vat, max(settings.tolerance, 0.01 * len(inv.lines or [1]))):
        err("vat_amount", f"VAT should be {expected_vat:,.2f} at the stated rates, but invoice says {inv.vat_amount:,.2f}.")
    if inv.lines:
        lines_sum = sum(l.line_total for l in inv.lines)
        if not _close(lines_sum, inv.subtotal):
            err("subtotal", f"Lines add up to {lines_sum:,.2f}, but subtotal says {inv.subtotal:,.2f}.")
        for i, l in enumerate(inv.lines, 1):
            if not _close(l.quantity * l.unit_price, l.line_total):
                warn(f"lines[{i}]", f"Line {i}: {l.quantity:g} × {l.unit_price:,.2f} ≠ {l.line_total:,.2f} (discount?).")
            if l.vat_rate not in (0, rate):
                warn(f"lines[{i}]", f"Line {i}: unusual VAT rate {l.vat_rate:g}%.")
    else:
        warn("lines", "No line items extracted.")

    if inv.currency.upper() != "SAR":
        warn("currency", f"Currency is {inv.currency}, not SAR.")
    if inv.confidence_notes:
        warn("confidence_notes", f"Reader note: {inv.confidence_notes}")

    if is_duplicate and inv.invoice_number and is_duplicate(vat_no or None, inv.invoice_number.strip()):
        err("invoice_number", f"Duplicate: invoice {inv.invoice_number} from this vendor was already processed.")

    return issues
