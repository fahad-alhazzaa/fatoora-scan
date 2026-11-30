"""Expense categories, chart of accounts, and double-entry journal lines (no AI: keyword rules)."""
import re
from dataclasses import dataclass

from .schemas import Invoice
from .validate import VAT_NUMBER_RE


@dataclass(frozen=True)
class Account:
    code: str
    name_en: str
    name_ar: str


# A small, standard chart of accounts. Change the codes to match your ERP.
ACCOUNTS = {
    "cash": Account("1110", "Cash on Hand", "النقدية بالصندوق"),
    "bank": Account("1120", "Bank / Card", "البنك / البطاقة"),
    "input_vat": Account("1410", "VAT Input (Recoverable)", "ضريبة القيمة المضافة - مدخلات"),
    "payable": Account("2110", "Accounts Payable", "الموردون (ذمم دائنة)"),
}

# category key -> (expense account, keywords). First match wins; order matters.
CATEGORIES: dict[str, tuple[Account, list[str]]] = {
    "meals": (Account("6110", "Meals & Entertainment", "مصروفات ضيافة ومطاعم"),
              ["مطعم", "مطاعم", "كافيه", "كوفي", "قهوة", "مقهى", "شاورما", "برجر", "بيتزا", "مشويات", "مندي", "حلويات",
               "مخبز", "restaurant", "cafe", "café", "coffee", "burger", "pizza", "kitchen", "grill", "bakery",
               "starbucks", "mcdonald", "kfc", "albaik", "البيك", "هرفي", "herfy", "kudu", "كودو", "dunkin", "barns", "بارنز"]),
    "groceries": (Account("6120", "Groceries & Consumables", "مستلزمات تموينية وبقالة"),
                  ["بقالة", "تموينات", "سوبرماركت", "سوبر ماركت", "هايبر", "ماركت", "خضار", "grocery", "supermarket",
                   "hypermarket", "market", "panda", "بنده", "danube", "الدانوب", "othaim", "العثيم", "tamimi", "التميمي",
                   "carrefour", "كارفور", "lulu", "لولو", "farm", "المزرعة", "nesto", "نستو"]),
    "fuel": (Account("6130", "Fuel & Vehicles", "وقود ومصروفات سيارات"),
             ["محطة", "بنزين", "وقود", "ديزل", "petrol", "fuel", "gas station", "sasco", "ساسكو", "aldrees", "الدريس",
              "naft", "نفط", "petromin", "بترومين", "غسيل سيارات", "car wash"]),
    "office": (Account("6140", "Office Supplies & Stationery", "أدوات مكتبية وقرطاسية"),
               ["مكتبة", "قرطاسية", "أدوات مكتبية", "طابعة", "حبر", "ورق", "stationery", "office", "jarir", "جرير",
                "paper", "ink", "printer", "toner"]),
    "medical": (Account("6150", "Medical & Pharmacy", "مصروفات طبية وصيدلية"),
                ["صيدلية", "صيدليات", "مستشفى", "عيادة", "pharmacy", "clinic", "hospital", "nahdi", "النهدي",
                 "aldawaa", "الدواء", "whites"]),
    "telecom": (Account("6160", "Telecom & Internet", "اتصالات وإنترنت"),
                ["اتصالات", "إنترنت", "انترنت", "جوال", "stc", "mobily", "موبايلي", "zain", "زين", "internet", "telecom"]),
    "travel": (Account("6170", "Travel & Accommodation", "سفر وإقامة"),
               ["فندق", "شقق", "طيران", "تذكرة", "hotel", "airline", "flight", "booking", "saudia", "السعودية للطيران",
                "flynas", "طيران ناس", "flyadeal"]),
    "transport": (Account("6180", "Local Transport", "مواصلات"),
                  ["uber", "أوبر", "careem", "كريم", "taxi", "تاكسي", "jeeny", "جيني", "bolt", "parking", "مواقف"]),
    "maintenance": (Account("6190", "Repairs & Maintenance", "صيانة وإصلاحات"),
                    ["صيانة", "سباكة", "كهرباء", "تكييف", "maintenance", "repair", "plumbing", "ac service"]),
}
GENERAL = Account("6900", "General Expenses", "مصروفات عامة")
CATEGORY_LABELS = {k: f"{acc.name_ar} — {acc.name_en}" for k, (acc, _) in CATEGORIES.items()} | {
    "general": f"{GENERAL.name_ar} — {GENERAL.name_en}"}

PAYMENT_LABELS = {"bank": "بطاقة / بنك — Card/Bank", "cash": "نقداً — Cash", "payable": "آجل (على الحساب) — On credit"}


def expense_account(category: str) -> Account:
    return CATEGORIES[category][0] if category in CATEGORIES else GENERAL


def classify(inv: Invoice, extra_text: str = "") -> str:
    """Suggest a category from the vendor name, item descriptions and any extra text."""
    hay = " ".join([inv.vendor_name, extra_text] + [l.description for l in inv.lines]).lower()
    for key, (_, words) in CATEGORIES.items():
        if any(re.search(r"(?<!\w)" + re.escape(w.lower()), hay) for w in words):
            return key
    return "general"


def vat_reclaimable(inv: Invoice) -> bool:
    """Input VAT can only be recovered with a valid seller VAT number."""
    return bool(inv.vendor_vat_number and VAT_NUMBER_RE.match(inv.vendor_vat_number))


def journal_lines(inv: Invoice, category: str, payment: str) -> list[dict]:
    """Double entry for one purchase:
         Dr Expense            (subtotal, or total if VAT is not recoverable)
         Dr VAT Input          (VAT, only if recoverable)
            Cr Cash/Bank/AP    (total)
    """
    exp = expense_account(category)
    credit = ACCOUNTS.get(payment, ACCOUNTS["bank"])
    memo = f"{inv.vendor_name} — {inv.invoice_number or 'no ref'}"
    recoverable = vat_reclaimable(inv) and inv.vat_amount > 0
    # expense = total - VAT keeps the entry balanced even if the printed subtotal was wrong
    expense = inv.total - inv.vat_amount if recoverable else inv.total
    lines = [{"account": exp, "debit": round(expense, 2), "credit": 0.0, "memo": memo}]
    if recoverable:
        lines.append({"account": ACCOUNTS["input_vat"], "debit": round(inv.vat_amount, 2), "credit": 0.0, "memo": memo})
    lines.append({"account": credit, "debit": 0.0, "credit": round(inv.total, 2), "memo": memo})
    return lines
