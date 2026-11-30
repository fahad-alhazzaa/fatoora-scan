# Fatoora Scan: Any Invoice → ERP-ready Accounting

Photograph or upload a supplier invoice (Arabic / English). The app **reads the ZATCA QR code, PDF text and OCR with rules, with no AI required**, **validates it against Saudi VAT rules**, you review and edit it, and on approval it is **pushed to Odoo as a Vendor Bill through the API**, with the original scan attached.

```
Invoice (PDF/photo) ─▶ QR + text + OCR ─▶ Validation ─▶ Human review ─▶ Odoo API ─▶ Vendor Bill (draft)
                       (rules; AI        VAT no. format     edit / approve     JSON-2   + attachment
                        optional)        15% VAT math                          (19+) or
                                         totals, duplicates                    XML-RPC
                                                       └──▶ SQLite history ─▶ Excel export
```

**Stack:** Python · OpenCV (QR) · ZATCA TLV decoding · Tesseract OCR · regex rules · optional vision LLMs (LM Studio / Ollama / Claude) · Pydantic · Odoo External API (JSON-2 / XML-RPC) · SQLite · Streamlit · pandas/openpyxl · Docker

## Quick start (no keys, no AI)

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1          # macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
copy .env.example .env              # macOS/Linux: cp
python -m streamlit run app.py
python -m pytest -q                 # 27 offline tests
```
Pick a sample invoice → **Extract**:
- `invoice_1_valid.png` → read from its real ZATCA QR + OCR, passes all checks → Approve → bill (ERP=mock)
- `invoice_2_math_error.png` → blocked: printed subtotal doesn't match the QR total, so VAT ≠ 15%
- `invoice_3_bad_vat_number.png` → blocked: VAT number is not 15 digits
- Extract invoice 1 again after approving it → blocked as a **duplicate**
- `receipt_2018_vat5.png` (needs Tesseract) → Arabic receipt, VAT-inclusive at 5%, items read, invalid VAT number flagged

## Step 1: How invoices are read

### Default: Local hybrid (`EXTRACTOR=hybrid`)
Fatoora Scan runs **deterministic local rules first** (`ZATCA QR + PDF text + Tesseract OCR + regex`). If everything including line items is extracted, it returns immediately with zero AI overhead. If line items or key fields are missing, it automatically falls back to a **local vision model** (**LM Studio** or **Ollama** if running) while keeping **ZATCA QR** values authoritative — and gracefully falls back to rules-only if no local AI server is running.

You can also force rules-only (`EXTRACTOR=rules`) or a specific AI reader:

| Source | What it gives | Works on |
|---|---|---|
| **ZATCA QR code** (Base64 TLV, decoded with OpenCV) | seller name, seller VAT no., date/time, total, VAT | every Saudi e-invoice (Phase 1 & 2) |
| **PDF text layer** (pypdfium2) | invoice no., dates, VAT numbers, subtotal/VAT/total | digital PDFs |
| **Tesseract OCR** (Arabic + English) | same as above | photos and scans |
| **Regex rules** (bilingual labels, Arabic digits) | turn the text into fields | all of the above |

QR values take priority. If the printed total or VAT differs from the QR, it is flagged. Simple item rows (`description qty price`) are read and kept only if they add up to the totals (fixing common OCR slips like `1.0` → `10`). VAT-inclusive receipts and the historic **5% VAT (before July 2020)** are handled.

**Install Tesseract on Windows (for photos and scans):**
1. Download the installer from https://github.com/UB-Mannheim/tesseract/wiki
2. During setup, under *Additional language data*, tick **Arabic**
3. Keep the default path `C:\Program Files\Tesseract-OCR` (detected automatically)

Without Tesseract, QR codes and digital PDFs still work.

### Optional: AI readers (also read line items)
- `EXTRACTOR=lmstudio`: any vision model in LM Studio (Developer → Start Server). Free, local.
- `EXTRACTOR=ollama`: `ollama pull qwen2.5vl:7b`. Free, local.
- `EXTRACTOR=claude`: Claude API (`ANTHROPIC_API_KEY`), paid per use and separate from a claude.ai subscription.

Whichever reader you use, validation + human review catch mistakes before anything reaches the ERP.

## Step 2: ERP Excel export (default, no ERP needed)

Every approved invoice or receipt (restaurant, grocery, fuel, pharmacy…) is:
1. **Classified** into an expense account by keyword rules (مطعم/كافيه → Meals 6110, بقالة/بنده/الدانوب → Groceries 6120, محطة/بنزين → Fuel 6130, …). You can change it in the review screen.
2. Booked as a **double-entry journal entry**:
   ```
   Dr 61xx Expense            (total − VAT)
   Dr 1410 VAT Input          (VAT, only if the seller VAT number is valid)
      Cr 1110 Cash / 1120 Bank / 2110 Payable   (total)
   ```
   No valid seller VAT number → VAT can't be recovered, so the whole amount goes to expense.
3. Exported from the **History** tab:
   - **Filter by upload date** (default: when you scanned it, so an old invoice uploaded today lands in today's export) or **by invoice date**
   - Pick a period: this month, last month, last 3 months, this year, all time, or a custom range
   - **⬇ ERP Excel for this period** downloads only those invoices
   - **🗑 Delete**: tick invoices and delete them, delete everything in the period, or **delete everything** to start fresh (asks for confirmation; can't be undone)

   The workbook:

| Sheet | Use |
|---|---|
| Journal Entries | import as journal entries into any ERP (Odoo, ERPNext, Zoho Books, Qoyod, Daftra…) |
| Vendor Bills | import as purchase bills, one row per line |
| Expenses by Category | spending report |
| VAT Return | monthly purchases and recoverable input VAT for the ZATCA return |
| Chart of Accounts | the account codes used; edit `fatoora/accounting.py` to match your ERP's codes |

## Step 3 (optional): Push directly to Odoo

**Run Odoo locally (free, needs Docker Desktop):**
```powershell
docker compose up -d
```
1. Open http://localhost:8069 and create a database: name `fatoora`, **country Saudi Arabia** (this installs the Saudi chart of accounts with 15% VAT), plus your email and password.
2. Install the **Invoicing** app.
3. Click your avatar → **My Profile / Preferences** → **Account Security** → **New API Key**. Copy the key.
4. In `.env`:
   ```
   ERP=odoo
   ODOO_URL=http://localhost:8069
   ODOO_DB=fatoora
   ODOO_API_KEY=your-key
   ODOO_PROTOCOL=json2
   ```
5. Restart the app, approve an invoice, then click **open in ERP**. The bill appears under *Invoicing → Vendors → Bills*.

**What the connector does** (`fatoora/connectors/odoo.py`):
1. Finds the vendor by VAT number (`res.partner`), or creates it
2. Refuses to create the bill if one with the same reference already exists for that vendor
3. Maps each line's VAT % to the matching **purchase tax** in Odoo
4. Creates `account.move` with `move_type = in_invoice` (Vendor Bill) and its lines
5. Attaches the original invoice file (`ir.attachment`)
6. Leaves it as **Draft** for an accountant (`ODOO_POST_BILLS=1` to confirm automatically)

> Odoo 19 introduced the JSON-2 API (`POST /json/2/<model>/<method>`, `Authorization: bearer <key>`) and deprecated XML-RPC. For Odoo 14–18 set `ODOO_PROTOCOL=xmlrpc` and `ODOO_USER=<login email>`.
> On **Odoo Online (SaaS)**, external API access is only available on Custom plans. A self-hosted Odoo (like the Docker one above) has no restriction.

## Validation rules (`fatoora/validate.py`)
| Check | Level |
|---|---|
| Vendor VAT number: 15 digits, starts and ends with 3 | error |
| Subtotal + VAT = Total (±0.05) | error |
| VAT = Σ line × rate (15% / 0%) | error |
| Σ lines = Subtotal | error |
| Invoice number, vendor and date present; date not in future | error |
| Duplicate (same vendor VAT + invoice number) | error |
| Missing VAT number, unusual rate, non-SAR currency, qty × price ≠ line total, model uncertainty notes | warning |

Errors block approval unless you tick "Approve anyway".

## Project layout
```
fatoora/
  schemas.py          Invoice / LineItem (Pydantic): the extraction contract
  qr.py               ZATCA QR: find with OpenCV, decode Base64 TLV
  rules.py            no-AI reader: QR + PDF text + Tesseract OCR + regex
  extract.py          picks the reader (hybrid / rules / lmstudio / ollama / claude)
  validate.py         Saudi VAT business rules
  db.py               SQLite ledger, duplicate check
  accounting.py       categories, chart of accounts, double-entry journal lines
  erp_excel.py        ERP-import Excel (journal, bills, VAT return, CoA)
  connectors/
    __init__.py       picks mock | odoo | none
    odoo.py           JSON-2 / XML-RPC client + vendor-bill push
app.py                Streamlit UI (scan, review, approve, history)
samples/              3 bilingual sample invoices with real ZATCA QR codes + ground truth
docker-compose.yml    local Odoo 19 + Postgres
tests/                offline tests (validation, duplicates, Odoo payloads with a fake server)
```

## Roadmap
- [ ] **Accuracy evaluation**: run real extraction on 20+ invoices vs `ground_truth.json`, report field-level accuracy
- [ ] Line-item extraction with table detection (img2table / Camelot)
- [ ] Batch upload (a whole folder of invoices)
- [ ] ERPNext connector (`POST /api/resource/Purchase Invoice`)
- [ ] Email inbox ingestion (forward invoices to an address)
- [ ] Deploy (Docker image + Streamlit Cloud / Render)

## CV line
**Fatoora Scan, Invoice Intelligence** - (OpenCV, Tesseract OCR, ZATCA QR/TLV, Pydantic, Odoo API, SQLite, Streamlit): Reads Saudi invoices from photos and PDFs by decoding the ZATCA QR code and OCR, extracts vendor, VAT number and totals (SAR), validates them against ZATCA VAT rules, auto-classifies expenses, generates balanced double-entry journal entries and an ERP-import workbook with a monthly VAT-return summary, with optional push to Odoo via its JSON-2 API.
