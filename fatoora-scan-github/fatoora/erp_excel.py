"""Excel workbook in ERP-import format.

Sheets:
  1. Journal Entries   double-entry lines (Date, Entry No, Account Code/Name, Debit, Credit...) — import into any ERP
  2. Vendor Bills      one row per bill line (Odoo / ERPNext / Zoho style purchase-bill import)
  3. Expenses by Category
  4. VAT Return        purchases & recoverable input VAT per month (for the ZATCA VAT return)
  5. Chart of Accounts accounts used, so the ERP can map them
"""
from collections import defaultdict
from io import BytesIO

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from .accounting import ACCOUNTS, CATEGORIES, CATEGORY_LABELS, GENERAL, expense_account, journal_lines, vat_reclaimable
from .schemas import Invoice

HEAD_FILL = PatternFill("solid", fgColor="14532D")
HEAD_FONT = Font(bold=True, color="FFFFFF")
TOTAL_FONT = Font(bold=True)
THIN = Border(top=Side(style="thin", color="999999"))
MONEY = '#,##0.00'


def _sheet(wb: Workbook, title: str, headers: list[str], rows: list[list], money_cols: set[int],
           total_cols: set[int] = frozenset(), first: bool = False):
    ws = wb.active if first else wb.create_sheet()
    ws.title = title
    ws.append(headers)
    for c in range(1, len(headers) + 1):
        cell = ws.cell(row=1, column=c)
        cell.fill, cell.font, cell.alignment = HEAD_FILL, HEAD_FONT, Alignment(horizontal="center", vertical="center")
    for r in rows:
        ws.append(r)
    if total_cols and rows:
        n = len(rows) + 1
        ws.append([])
        total_row = ws.max_row + 1
        ws.cell(row=total_row, column=1, value="TOTAL / الإجمالي").font = TOTAL_FONT
        for c in total_cols:  # plain numbers, so totals show even in Excel's Protected View
            value = round(sum(float(r[c - 1] or 0) for r in rows if len(r) >= c and isinstance(r[c - 1], (int, float))), 2)
            cell = ws.cell(row=total_row, column=c, value=value)
            cell.font, cell.border = TOTAL_FONT, THIN
    for c in money_cols:
        for row in ws.iter_rows(min_row=2, min_col=c, max_col=c):
            row[0].number_format = MONEY
    for c in range(1, len(headers) + 1):
        width = max(len(str(ws.cell(row=r, column=c).value or "")) for r in range(1, min(ws.max_row, 200) + 1))
        ws.column_dimensions[get_column_letter(c)].width = min(max(12, width + 2), 48)
    ws.freeze_panes = "A2"
    return ws


def build_workbook(records: list[tuple[int, Invoice, str, str]]) -> bytes:
    """records: (id, invoice, category, payment)."""
    wb = Workbook()

    # 1. Journal entries
    je_rows = []
    for n, (rid, inv, cat, pay) in enumerate(records, start=1):
        entry = f"JE-{inv.invoice_date:%Y%m}-{rid:04d}"
        for l in journal_lines(inv, cat, pay):
            acc = l["account"]
            je_rows.append([inv.invoice_date.isoformat(), entry, acc.code, acc.name_en, acc.name_ar,
                            l["memo"], inv.vendor_name, inv.vendor_vat_number or "", inv.invoice_number,
                            l["debit"] or None, l["credit"] or None])
    _sheet(wb, "Journal Entries",
           ["Date", "Entry No", "Account Code", "Account Name", "اسم الحساب", "Description", "Partner (Vendor)",
            "Vendor VAT No", "Reference", "Debit", "Credit"],
           je_rows, money_cols={10, 11}, total_cols={10, 11}, first=True)

    # 2. Vendor bills (one row per line; header-only receipts get a single summary line)
    bill_rows = []
    for rid, inv, cat, pay in records:
        acc = expense_account(cat)
        recoverable = vat_reclaimable(inv)
        items = inv.lines or []
        if not items:
            bill_rows.append([inv.vendor_name, inv.vendor_vat_number or "", inv.invoice_number,
                              inv.invoice_date.isoformat(), inv.currency, CATEGORY_LABELS.get(cat, cat),
                              acc.code, f"{CATEGORY_LABELS.get(cat, cat)} — {inv.vendor_name}", 1,
                              round(inv.total - inv.vat_amount, 2), f"VAT {_rate(inv)}%" if inv.vat_amount else "No VAT",
                              round(inv.total - inv.vat_amount, 2), inv.vat_amount, inv.total,
                              "Yes" if recoverable else "No", pay])
        for l in items:
            vat = round(l.line_total * l.vat_rate / 100, 2)
            bill_rows.append([inv.vendor_name, inv.vendor_vat_number or "", inv.invoice_number,
                              inv.invoice_date.isoformat(), inv.currency, CATEGORY_LABELS.get(cat, cat), acc.code,
                              l.description, l.quantity, l.unit_price, f"VAT {l.vat_rate:g}%" if l.vat_rate else "No VAT",
                              l.line_total, vat, round(l.line_total + vat, 2), "Yes" if recoverable else "No", pay])
    _sheet(wb, "Vendor Bills",
           ["Vendor", "Vendor VAT No", "Bill Reference", "Bill Date", "Currency", "Category", "Expense Account",
            "Label", "Quantity", "Unit Price", "Tax", "Subtotal", "VAT", "Total", "VAT Recoverable", "Payment"],
           bill_rows, money_cols={10, 12, 13, 14}, total_cols={12, 13, 14})

    # 3. By category
    by_cat = defaultdict(lambda: [0, 0.0, 0.0, 0.0])
    for _, inv, cat, _ in records:
        a = by_cat[cat]
        a[0] += 1
        a[1] += inv.total - inv.vat_amount
        a[2] += inv.vat_amount
        a[3] += inv.total
    cat_rows = [[CATEGORY_LABELS.get(k, k), expense_account(k).code, v[0], round(v[1], 2), round(v[2], 2), round(v[3], 2)]
                for k, v in sorted(by_cat.items(), key=lambda kv: -kv[1][3])]
    _sheet(wb, "Expenses by Category", ["Category", "Account", "Invoices", "Before VAT", "VAT", "Total"],
           cat_rows, money_cols={4, 5, 6}, total_cols={3, 4, 5, 6})

    # 4. VAT return support (monthly)
    by_month = defaultdict(lambda: [0, 0.0, 0.0, 0.0])
    for _, inv, _, _ in records:
        a = by_month[f"{inv.invoice_date:%Y-%m}"]
        a[0] += 1
        if vat_reclaimable(inv):
            a[1] += inv.total - inv.vat_amount
            a[2] += inv.vat_amount
        else:
            a[3] += inv.vat_amount
    vat_rows = [[m, v[0], round(v[1], 2), round(v[2], 2), round(v[3], 2)] for m, v in sorted(by_month.items())]
    _sheet(wb, "VAT Return",
           ["Month", "Invoices", "Purchases with valid VAT no.", "Recoverable input VAT", "VAT NOT recoverable (no/invalid VAT no.)"],
           vat_rows, money_cols={3, 4, 5}, total_cols={2, 3, 4, 5})

    # 5. Chart of accounts
    accs = [*ACCOUNTS.values(), *(a for a, _ in CATEGORIES.values()), GENERAL]
    types = {"1": "Asset", "2": "Liability", "6": "Expense"}
    _sheet(wb, "Chart of Accounts", ["Code", "Name", "الاسم", "Type"],
           [[a.code, a.name_en, a.name_ar, types.get(a.code[0], "")] for a in accs], money_cols=set())

    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _rate(inv: Invoice) -> str:
    base = inv.total - inv.vat_amount
    return f"{round(inv.vat_amount / base * 100):g}" if base else "15"
