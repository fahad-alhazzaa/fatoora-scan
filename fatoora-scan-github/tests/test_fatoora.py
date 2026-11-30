"""Offline tests:  pytest -q"""
import os

os.environ["FATOORA_MOCK"] = "1"
os.environ["ERP"] = "mock"

import pytest  # noqa: E402

from fatoora import db  # noqa: E402
from fatoora.connectors import odoo  # noqa: E402
from fatoora.extract import mock_extract  # noqa: E402
from fatoora.validate import validate  # noqa: E402


def fields(issues, level="error"):
    return {i.field for i in issues if i.level == level}


# --------------------------------------------------------------- validation
def test_valid_invoice_passes():
    assert fields(validate(mock_extract("invoice_1_valid.png"))) == set()


def test_wrong_total_is_caught():
    assert "total" in fields(validate(mock_extract("invoice_2_math_error.png")))


def test_bad_vat_number_is_caught():
    assert "vendor_vat_number" in fields(validate(mock_extract("invoice_3_bad_vat_number.png")))


def test_wrong_vat_amount_is_caught():
    inv = mock_extract("invoice_1_valid.png")
    inv.vat_amount, inv.total = 400.0, 3130.0  # consistent total, wrong VAT
    assert "vat_amount" in fields(validate(inv))


def test_duplicate_detection(tmp_path):
    conn = db.connect(str(tmp_path / "t.db"))
    inv = mock_extract("invoice_1_valid.png")
    check = lambda v, n: db.is_duplicate(conn, v, n)  # noqa: E731
    assert "invoice_number" not in fields(validate(inv, check))
    db.save(conn, inv, "invoice_1_valid.png", "mock", {"status": "created", "ref": "X"})
    assert "invoice_number" in fields(validate(inv, check))
    assert len(db.to_excel(conn)) > 1000


# --------------------------------------------------------------- odoo connector (HTTP faked)
class FakeResp:
    def __init__(self, data, status=200):
        self._data, self.status_code, self.text = data, status, str(data)

    def json(self):
        return self._data


class FakeOdoo:
    """Records JSON-2 calls and answers like a tiny Odoo."""

    def __init__(self, existing_bill=False):
        self.calls, self.existing_bill = [], existing_bill

    def post(self, url, json, headers, timeout):
        model, method = url.split("/json/2/")[1].split("/")
        self.calls.append((model, method, json, headers))
        if (model, method) == ("res.partner", "search_read"):
            return FakeResp([])
        if (model, method) == ("account.move", "search_read"):
            return FakeResp([{"id": 99}] if self.existing_bill else [])
        if (model, method) == ("account.tax", "search_read"):
            return FakeResp([{"id": 7, "amount": 15.0}, {"id": 8, "amount": 0.0}])
        if method == "create":
            return FakeResp([{"res.partner": 11, "account.move": 42, "ir.attachment": 5}[model]])
        return FakeResp(True)


def make_client(fake):
    return odoo.OdooClient(url="http://odoo.test", db="demo", api_key="k", protocol="json2", session=fake)


def test_odoo_push_creates_vendor_bill_with_tax_and_attachment():
    fake = FakeOdoo()
    inv = mock_extract("invoice_1_valid.png")
    out = odoo.push(inv, b"img", "invoice_1_valid.png", client=make_client(fake))

    assert out["status"] == "created" and out["id"] == 42
    assert fake.calls[0][3]["Authorization"] == "bearer k"
    assert fake.calls[0][3]["X-Odoo-Database"] == "demo"

    partner = next(c for c in fake.calls if c[:2] == ("res.partner", "create"))[2]["vals_list"][0]
    assert partner["vat"] == "300123456700003"

    bill = next(c for c in fake.calls if c[:2] == ("account.move", "create"))[2]["vals_list"][0]
    assert bill["move_type"] == "in_invoice" and bill["partner_id"] == 11 and bill["ref"] == "INV-2026-0481"
    assert len(bill["invoice_line_ids"]) == 3
    assert bill["invoice_line_ids"][0][2]["tax_ids"] == [[6, 0, [7]]]

    att = next(c for c in fake.calls if c[:2] == ("ir.attachment", "create"))[2]["vals_list"][0]
    assert att["res_model"] == "account.move" and att["res_id"] == 42


def test_odoo_refuses_duplicate_bill():
    with pytest.raises(odoo.OdooError, match="already exists"):
        odoo.push(mock_extract("invoice_1_valid.png"), client=make_client(FakeOdoo(existing_bill=True)))


# --------------------------------------------------------------- ollama extractor (HTTP faked)
def test_ollama_extractor_sends_image_and_schema(monkeypatch):
    import json as _json
    from fatoora import extract
    from fatoora.schemas import Invoice

    sent = {}
    reply = {"vendor_name": "Al waseet IT Services", "vendor_vat_number": "300 7152 7370 0003",
             "invoice_number": "32993", "invoice_date": "2022/12/25", "currency": "SAR",
             "lines": [{"description": "Laptop", "quantity": "1", "unit_price": "1,000.00",
                        "vat_rate": 15, "line_total": "1,000.00"}],
             "subtotal": "1,000.00", "vat_amount": "150", "total": "SAR 1,150.00"}

    class R:
        status_code = 200
        def raise_for_status(self): pass
        def json(self): return {"message": {"content": _json.dumps(reply)}}

    def fake_post(url, json, timeout):
        sent.update(url=url, body=json)
        return R()

    monkeypatch.setattr("requests.post", fake_post)
    inv = extract.extract_with_ollama(b"\x89PNGfake", "x.png")
    assert isinstance(inv, Invoice)
    assert inv.vendor_vat_number == "300715273700003"
    assert str(inv.invoice_date) == "2022-12-25" and inv.total == 1150.0
    assert sent["url"].endswith("/api/chat") and sent["body"]["messages"][0]["images"]
    assert "$ref" not in _json.dumps(sent["body"]["format"])


def test_pdf_is_rendered_to_images():
    import io
    from PIL import Image
    from fatoora.extract import _to_images
    buf = io.BytesIO()
    Image.new("RGB", (200, 300), "white").save(buf, format="PDF")
    imgs = _to_images(buf.getvalue(), "a.pdf")
    assert len(imgs) == 1 and imgs[0][:4] == b"\x89PNG"


def test_lmstudio_extractor_uses_loaded_model_and_image(monkeypatch):
    import json as _json
    from fatoora import extract

    reply = {"vendor_name": "Al waseet", "vendor_vat_number": "300715273700003", "invoice_number": "32993",
             "invoice_date": "25/12/2022", "lines": [], "subtotal": 100, "vat_amount": 15, "total": 115}
    sent = {}

    class R:
        def __init__(self, d): self.d, self.status_code, self.text = d, 200, ""
        def json(self): return self.d

    monkeypatch.setattr("requests.get", lambda url, timeout: R({"data": [{"id": "gemma-4-12b"}]}))
    def fake_post(url, timeout, json):
        sent.update(url=url, body=json)
        return R({"choices": [{"message": {"content": "```json\n" + _json.dumps(reply) + "\n```"}}]})
    monkeypatch.setattr("requests.post", fake_post)

    inv = extract.extract_with_lmstudio(b"\xff\xd8\xff fake jpeg", "a.jpg")
    assert inv.invoice_number == "32993" and str(inv.invoice_date) == "2022-12-25"
    assert sent["url"].endswith("/chat/completions") and sent["body"]["model"] == "gemma-4-12b"
    img = sent["body"]["messages"][0]["content"][1]["image_url"]["url"]
    assert img.startswith("data:image/jpeg;base64,")
    assert sent["body"]["response_format"]["type"] == "json_schema"


# --------------------------------------------------------------- rule-based reader (no AI)
def test_zatca_tlv_roundtrip():
    from fatoora.qr import build_tlv, parse_tlv
    qr = parse_tlv(build_tlv("مؤسسة الوسيط", "300715273700003", "2022-12-25T09:19:44Z", "1150.00", "150.00"))
    assert qr.seller_name == "مؤسسة الوسيط" and qr.vat_number == "300715273700003"
    assert qr.total == 1150.0 and qr.vat_amount == 150.0 and qr.timestamp.startswith("2022-12-25")


def test_parse_text_bilingual():
    from fatoora.rules import parse_text
    text = ("مؤسسة خدمات الوسيط Al waseet IT Services EST\nTax ID: 300715273700003 300715273700003\n"
            "Invoice No 32993 رقم الفاتورة | Supply date 2022/12/30\nInvoice Date 2022/12/25\n"
            "Customer VAT ٣١٠٩٨٧٦٥٤٣٠٠٠٠٣\nSubtotal 1,000.00\nVAT 15% 150.00\nTotal incl. VAT 1,150.00")
    f = parse_text(text)
    assert f["vendor_vat_number"] == "300715273700003" and f["buyer_vat_number"] == "310987654300003"
    assert f["invoice_number"] == "32993" and str(f["invoice_date"]) == "2022-12-25"
    assert (f["subtotal"], f["vat_amount"], f["total"]) == (1000.0, 150.0, 1150.0)
    assert "الوسيط" in f["vendor_name"]


@pytest.mark.parametrize("name,expected_error", [
    ("invoice_1_valid.png", None), ("invoice_2_math_error.png", "vat_amount"),
    ("invoice_3_bad_vat_number.png", "vendor_vat_number")])
def test_rules_reader_on_samples(name, expected_error):
    import json as _json
    from pathlib import Path
    from fatoora.rules import extract_with_rules, tesseract_available
    if not tesseract_available():
        pytest.skip("Tesseract not installed")
    root = Path(__file__).resolve().parent.parent / "samples"
    truth = _json.loads((root / "ground_truth.json").read_text(encoding="utf-8"))[name]
    inv = extract_with_rules((root / name).read_bytes(), name)
    assert inv.vendor_name == truth["vendor_name"]
    assert inv.vendor_vat_number == truth["vendor_vat_number"]
    assert inv.invoice_number == truth["invoice_number"]
    assert str(inv.invoice_date) == truth["invoice_date"]
    assert (inv.vat_amount, inv.total) == (truth["vat_amount"], truth["total"])
    if expected_error == "vat_amount":  # printed subtotal disagrees with the QR -> flagged
        assert "Printed subtotal" in inv.confidence_notes
    errors = fields(validate(inv))
    assert errors == (set() if expected_error is None else {expected_error})


def test_receipt_text_vat_inclusive_5_percent():
    from fatoora.rules import parse_text, reconcile_lines
    text = ("فاتورة\nرهم الفاتورة: #0100\nتاريخ: 01/01/2018 الوقت: 14:30:28\nالرقم الضريبي: 123456789900003\n"
            "منتج 1 1.0 63.0\nمنتج 2 1.0 105.0\nمنتج 3 10 89.25\nالمجموع (ريال) 257.25\n"
            "يشمل ضريبة القيمة المضافة )5%( 12.25")
    f = parse_text(text)
    assert f["invoice_number"] == "0100" and str(f["invoice_date"]) == "2018-01-01"
    assert f["vendor_vat_number"] == "123456789900003"
    assert f["total"] == 257.25 and f["vat_amount"] == 12.25 and f["vat_rate"] == 5 and f["vat_inclusive"]
    lines = reconcile_lines(f["lines"], None, f["total"], 5)
    assert [l["line_total"] for l in lines] == [60.0, 100.0, 85.0]   # '10' recovered as 1.0


def test_vat_rate_history():
    from datetime import date
    from fatoora.validate import vat_rate_for
    assert vat_rate_for(date(2019, 5, 1)) == 5 and vat_rate_for(date(2020, 7, 1)) == 15


# --------------------------------------------------------------- accounting + ERP Excel
def _inv(**kw):
    from fatoora.schemas import Invoice
    base = dict(vendor_name="مطعم البيك", vendor_vat_number="300123456700003", invoice_number="R-1",
                invoice_date="2026-11-20", subtotal=100, vat_amount=15, total=115)
    return Invoice(**{**base, **kw})


def test_classify_categories():
    from fatoora.accounting import classify
    assert classify(_inv()) == "meals"
    assert classify(_inv(vendor_name="Panda Retail Co. هايبر بنده")) == "groceries"
    assert classify(_inv(vendor_name="محطة الدريس")) == "fuel"
    assert classify(_inv(vendor_name="ABC Trading")) == "general"


def test_journal_entry_balances_and_vat_recovery():
    from fatoora.accounting import journal_lines
    je = journal_lines(_inv(), "meals", "bank")
    assert [(l["account"].code, l["debit"], l["credit"]) for l in je] == [("6110", 100, 0), ("1410", 15, 0), ("1120", 0, 115)]
    # invalid VAT number -> VAT is not recoverable, whole amount is expense
    je = journal_lines(_inv(vendor_vat_number="123456789900003"), "groceries", "cash")
    assert [(l["account"].code, l["debit"], l["credit"]) for l in je] == [("6120", 115, 0), ("1110", 0, 115)]


def test_erp_workbook(tmp_path):
    from io import BytesIO
    from openpyxl import load_workbook
    from fatoora.erp_excel import build_workbook
    conn = db.connect(str(tmp_path / "e.db"))
    db.save(conn, _inv(), "a.png", "none", {"status": "skipped"}, "meals", "bank")
    db.save(conn, _inv(vendor_name="بقالة", invoice_number="B-2", vendor_vat_number=None), "b.png", "none",
            {"status": "skipped"}, "groceries", "cash")
    wb = load_workbook(BytesIO(build_workbook(db.rows(conn))))
    assert wb.sheetnames == ["Journal Entries", "Vendor Bills", "Expenses by Category", "VAT Return", "Chart of Accounts"]
    je = [r for r in wb["Journal Entries"].iter_rows(min_row=2, values_only=True) if r[0] and r[0] != "TOTAL / الإجمالي"]
    assert round(sum(r[9] or 0 for r in je), 2) == round(sum(r[10] or 0 for r in je), 2) == 230
    vat = list(wb["VAT Return"].iter_rows(min_row=2, max_row=2, values_only=True))[0]
    assert vat[3] == 15 and vat[4] == 15   # one recoverable, one not


def test_zero_total_is_an_error():
    assert "total" in fields(validate(_inv(subtotal=0, vat_amount=0, total=0)))


def test_excel_totals_are_numbers(tmp_path):
    from io import BytesIO
    from openpyxl import load_workbook
    from fatoora.erp_excel import build_workbook
    conn = db.connect(str(tmp_path / "x.db"))
    db.save(conn, _inv(), "a.png", "none", {"status": "skipped"}, "meals", "bank")
    ws = load_workbook(BytesIO(build_workbook(db.rows(conn))))["Journal Entries"]
    total_row = [r for r in ws.iter_rows(values_only=True) if r[0] == "TOTAL / الإجمالي"][0]
    assert total_row[9] == 115 and total_row[10] == 115


def test_period_filter_and_delete(tmp_path):
    from datetime import date
    conn = db.connect(str(tmp_path / "p.db"))
    for n, d in [("A", "2026-09-10"), ("B", "2026-10-05"), ("C", "2026-11-20")]:
        db.save(conn, _inv(invoice_number=n, invoice_date=d), f"{n}.png", "none", {"status": "skipped"})
    # pretend A and B were uploaded long ago; C (an OLD invoice date? no: Nov) uploaded today
    conn.execute("UPDATE invoices SET created_at='2026-09-11T10:00:00' WHERE invoice_number='A'")
    conn.execute("UPDATE invoices SET created_at='2026-12-01T09:00:00' WHERE invoice_number='B'")  # old invoice, uploaded today
    conn.execute("UPDATE invoices SET created_at='2026-12-01T09:05:00' WHERE invoice_number='C'")
    conn.commit()
    today = date(2026, 12, 1)
    assert sorted(db.all_invoices(conn, today, today)["invoice_number"]) == ["B", "C"]          # by upload date
    assert len(db.rows(conn, date(2026, 10, 1), date(2026, 11, 30), by="invoice")) == 2       # by invoice date
    assert list(db.all_invoices(conn, date(2026, 11, 1), None, by="invoice")["invoice_number"]) == ["C"]
    ids = db.all_invoices(conn, None, date(2026, 9, 30))["id"].tolist()
    assert db.delete(conn, ids) == 1
    assert db.date_bounds(conn) == (today, today)
    assert db.date_bounds(conn, "invoice") == (date(2026, 10, 5), date(2026, 11, 20))


def test_delete_all(tmp_path):
    conn = db.connect(str(tmp_path / "w.db"))
    for n in "ABC":
        db.save(conn, _inv(invoice_number=n), f"{n}.png", "none", {"status": "skipped"})
    assert db.count(conn) == 3 and db.delete_all(conn) == 3 and db.count(conn) == 0


# --------------------------------------------------------------- local hybrid extractor
def test_hybrid_skips_ai_when_rules_complete(monkeypatch):
    from fatoora import extract, rules
    from fatoora.schemas import LineItem

    complete = _inv(lines=[LineItem(description="Meal", quantity=1, unit_price=100, vat_rate=15, line_total=100)])
    monkeypatch.setattr(rules, "_extract_with_rules_and_qr", lambda data, fn: (complete, None))
    monkeypatch.setattr(extract, "_try_local_ai", lambda data, fn: (_ for _ in ()).throw(AssertionError("should not call AI")))

    out = extract.extract_with_hybrid(b"png", "a.png")
    assert out == complete


def test_hybrid_merges_qr_and_local_ai_lines(monkeypatch):
    from fatoora import extract, rules
    from fatoora.qr import ZatcaQR
    from fatoora.schemas import LineItem

    qr = ZatcaQR(seller_name="QR Vendor", vat_number="300123456700003", timestamp="2026-11-20T10:00:00Z",
                 total=115.0, vat_amount=15.0)
    rules_inv = _inv(vendor_name="QR Vendor", invoice_number="", lines=[], subtotal=100.0, vat_amount=15.0, total=115.0)
    ai_inv = _inv(
        vendor_name="Wrong OCR Vendor",
        vendor_vat_number="399999999999993",
        invoice_number="INV-99",
        lines=[LineItem(description="Item A", quantity=1, unit_price=100, vat_rate=15, line_total=100)],
        subtotal=200.0,
        vat_amount=30.0,
        total=230.0,
    )
    monkeypatch.setattr(rules, "_extract_with_rules_and_qr", lambda data, fn: (rules_inv, qr))
    monkeypatch.setattr(extract, "_try_local_ai", lambda data, fn: (ai_inv, "LM Studio"))

    out = extract.extract_with_hybrid(b"png", "a.png")
    assert out.vendor_name == "QR Vendor"
    assert out.vendor_vat_number == "300123456700003"
    assert out.total == 115.0 and out.vat_amount == 15.0 and out.subtotal == 100.0
    assert out.invoice_number == "INV-99"
    assert len(out.lines) == 1 and out.lines[0].description == "Item A"
    assert "Hybrid (ZATCA QR + rules + LM Studio)" in out.confidence_notes


def test_hybrid_falls_back_gracefully_when_local_ai_unreachable(monkeypatch):
    from fatoora import extract, rules

    incomplete = _inv(lines=[])
    monkeypatch.setattr(rules, "_extract_with_rules_and_qr", lambda data, fn: (incomplete, None))
    monkeypatch.setattr(extract, "_try_local_ai", lambda data, fn: (None, None))

    out = extract.extract_with_hybrid(b"png", "a.png")
    assert out.vendor_name == incomplete.vendor_name
    assert "Local AI (LM Studio / Ollama) not reachable" in out.confidence_notes
