"""Streamlit UI:  python -m streamlit run app.py"""
from datetime import date, timedelta
from pathlib import Path

import pandas as pd
import streamlit as st
from pydantic import ValidationError

from fatoora import db
from fatoora.accounting import CATEGORY_LABELS, PAYMENT_LABELS, classify, journal_lines
from fatoora.erp_excel import build_workbook
from fatoora.config import ROOT, settings
from fatoora.connectors import push_to_erp
from fatoora.extract import extract_invoice
from fatoora.schemas import Invoice, LineItem
from fatoora.validate import validate

st.set_page_config(page_title="Fatoora Scan", layout="wide")


@st.cache_resource
def get_conn():
    return db.connect()


conn = get_conn()
ss = st.session_state
for k, v in {"file": None, "invoice": None, "last_result": None}.items():
    ss.setdefault(k, v)

st.title("Fatoora Scan")
st.caption("Any invoice or receipt (restaurant, grocery, fuel…) → validated data → accounting entry → ERP-ready Excel.")
if settings.mock:
    mode = "TEST MODE: returns sample data for any file (set FATOORA_MOCK=0 in .env)"
elif settings.extractor == "hybrid":
    from fatoora.rules import tesseract_available
    ocr_note = "Tesseract OCR" if tesseract_available() else "no Tesseract"
    mode = f"Local hybrid (ZATCA QR + PDF text + {ocr_note} → LM Studio / Ollama fallback)"
elif settings.extractor == "rules":
    from fatoora.rules import tesseract_available
    mode = "Rules, no AI (ZATCA QR + PDF text + " + ("Tesseract OCR)" if tesseract_available()
                                                     else "no OCR: install Tesseract for photos)")
elif settings.extractor == "lmstudio":
    mode = f"LM Studio, local & free ({settings.lmstudio_model or 'loaded model'})"
elif settings.extractor == "ollama":
    mode = f"Ollama, local & free ({settings.ollama_model})"
else:
    mode = f"Claude API ({settings.anthropic_model})"
erp_note = {"none": "ERP Excel export", "mock": "fake ERP (test)", "odoo": f"Odoo ({settings.odoo_url})"}.get(settings.erp, settings.erp)
st.info(f"Reader: **{mode}** · Output: **{erp_note}**")

tab_scan, tab_history = st.tabs(["Scan invoice", "History & export"])

# ======================================================================= SCAN
with tab_scan:
    c1, c2 = st.columns([3, 2])
    with c1:
        up = st.file_uploader("Invoice (PDF, PNG, JPG, WEBP)", type=["pdf", "png", "jpg", "jpeg", "webp"])
    with c2:
        samples = sorted(p.name for p in (ROOT / "samples").glob("*.png"))
        sample = st.selectbox("…or try a sample", ["—"] + samples)

    if st.button("Extract", type="primary", disabled=not up and sample == "—"):
        if up:
            name, data = up.name, up.getvalue()
        else:
            name, data = sample, (ROOT / "samples" / sample).read_bytes()
        with st.spinner("Reading invoice…"):
            try:
                ss.invoice = extract_invoice(data, name).model_dump(mode="json")
                ss.file = {"name": name, "data": data}
                ss.last_result = None
            except Exception as e:
                st.error(f"Extraction failed: {e}")

    if ss.invoice and ss.file:
        inv0 = ss.invoice
        left, right = st.columns([2, 3])
        with left:
            if ss.file["name"].lower().endswith(".pdf"):
                st.write(f"📄 {ss.file['name']}")
            else:
                st.image(ss.file["data"], width="stretch")
        with right:
            st.subheader("Review & edit")
            k = ss.file["name"]
            a, b = st.columns(2)
            vendor = a.text_input("Vendor", inv0["vendor_name"], key=f"v_{k}")
            vat_no = b.text_input("Vendor VAT no.", inv0["vendor_vat_number"] or "", key=f"vn_{k}")
            inv_no = a.text_input("Invoice no.", inv0["invoice_number"], key=f"in_{k}")
            inv_date = b.date_input("Invoice date", date.fromisoformat(inv0["invoice_date"]), key=f"d_{k}")
            buyer = a.text_input("Buyer", inv0.get("buyer_name") or "", key=f"b_{k}")
            currency = b.text_input("Currency", inv0["currency"], key=f"c_{k}")

            lines_df = pd.DataFrame(inv0["lines"], columns=list(LineItem.model_fields))
            lines = st.data_editor(lines_df, num_rows="dynamic", width="stretch", key=f"l_{k}")

            x, y, z = st.columns(3)
            subtotal = x.number_input("Subtotal", value=float(inv0["subtotal"]), format="%.2f", key=f"s_{k}")
            vat_amt = y.number_input("VAT", value=float(inv0["vat_amount"]), format="%.2f", key=f"va_{k}")
            total = z.number_input("Total", value=float(inv0["total"]), format="%.2f", key=f"t_{k}")

        try:
            inv = Invoice(
                vendor_name=vendor, vendor_vat_number=vat_no or None, invoice_number=inv_no, invoice_date=inv_date,
                currency=currency or "SAR", buyer_name=buyer or None, buyer_vat_number=inv0.get("buyer_vat_number"),
                lines=[LineItem(**{kk: vv for kk, vv in r.items() if pd.notna(vv)})
                       for r in lines.to_dict("records") if pd.notna(r.get("description"))],
                subtotal=subtotal, vat_amount=vat_amt, total=total, confidence_notes=inv0.get("confidence_notes"),
            )
        except ValidationError as e:
            st.error(f"Fix the highlighted data: {e.errors()[0]['loc']} — {e.errors()[0]['msg']}")
            inv = None

        if inv:
            issues = validate(inv, lambda v, n: db.is_duplicate(conn, v, n))
            errors = [i for i in issues if i.level == "error"]
            st.subheader("Validation")
            if not issues:
                st.success("All checks passed: VAT number format, VAT 15% math, totals, required fields, duplicates.")
            for i in issues:
                (st.error if i.level == "error" else st.warning)(f"**{i.field}**: {i.message}")

            st.subheader("Accounting")
            cats = list(CATEGORY_LABELS)
            p1, p2 = st.columns(2)
            category = p1.selectbox("Expense category", cats, index=cats.index(classify(inv)),
                                    format_func=CATEGORY_LABELS.get, key=f"cat_{k}")
            pays = list(PAYMENT_LABELS)
            payment = p2.selectbox("Paid by", pays, format_func=PAYMENT_LABELS.get, key=f"pay_{k}")
            je = journal_lines(inv, category, payment)
            st.dataframe(pd.DataFrame([{"Account": f"{l['account'].code} {l['account'].name_ar}",
                                        "Debit": l["debit"] or None, "Credit": l["credit"] or None} for l in je]),
                         hide_index=True, width="stretch")

            override = st.checkbox("Approve anyway (I checked the errors)", disabled=not errors, key=f"o_{k}")
            label = "Approve & save" if settings.erp == "none" else f"Approve & send to {settings.erp}"
            if inv.total <= 0:
                st.caption("Can't save an invoice with a zero total.")
            if st.button(label, type="primary", disabled=(bool(errors) and not override) or inv.total <= 0):
                with st.spinner("Sending…"):
                    result = push_to_erp(inv, ss.file["data"], ss.file["name"])
                if result["status"] != "failed":
                    db.save(conn, inv, ss.file["name"], settings.erp, result, category, payment)
                ss.last_result = result
                if result["status"] != "failed":
                    ss.invoice = None
                st.rerun()

    r = ss.last_result
    if r:
        if r["status"] == "created":
            link = f" — [open in ERP]({r['url']})" if r.get("url") else ""
            st.success(f"✅ Saved and created **{r['ref']}**{link}")
            if r.get("note"):
                st.warning(r["note"])
        elif r["status"] == "skipped":
            st.success("✅ Saved. Download the ERP Excel from the History tab.")
        else:
            st.error(f"❌ ERP push failed, nothing was saved: {r['error']}")

# ==================================================================== HISTORY
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def period_bounds(choice: str, today: date) -> tuple:
    first_this = today.replace(day=1)
    if choice == "This month":
        return first_this, today
    if choice == "Last month":
        last_prev = first_this - timedelta(days=1)
        return last_prev.replace(day=1), last_prev
    if choice == "Last 3 months":
        m = (first_this.month - 3 - 1) % 12 + 1
        y = first_this.year - (1 if first_this.month <= 3 else 0)
        return date(y, m, 1), today
    if choice == "This year":
        return date(today.year, 1, 1), today
    return None, None  # All time


with tab_history:
    by_label = st.radio("Filter by", ["Upload date", "Invoice date"], horizontal=True,
                        help="Upload date = when you scanned and saved it. An old invoice uploaded today counts as today.")
    by = "uploaded" if by_label == "Upload date" else "invoice"
    lo, hi = db.date_bounds(conn, by)
    if lo is None:
        st.write("No invoices yet.")
    else:
        # ---------------------------------------------------------- period
        st.markdown(f"**Period** (by {by_label.lower()})")
        c1, c2 = st.columns([1, 2])
        choice = c1.selectbox("Show", ["This month", "Last month", "Last 3 months", "This year", "All time", "Custom"],
                              index=4, label_visibility="collapsed")
        if choice == "Custom":
            picked = c2.date_input("From – to", value=(lo, hi), label_visibility="collapsed")
            start, end = (picked if isinstance(picked, tuple) and len(picked) == 2 else (picked[0], picked[0]) if picked else (lo, hi))
        else:
            start, end = period_bounds(choice, date.today())
            c2.caption(f"{start} → {end}" if start else f"All invoices ({lo} → {hi})")

        df = db.all_invoices(conn, start, end, by)
        if df.empty:
            st.info("No invoices in this period.")
        else:
            m1, m2, m3 = st.columns(3)
            m1.metric("Invoices", len(df))
            m2.metric("Total spend (SAR)", f"{df['total'].sum():,.2f}")
            m3.metric("Input VAT (SAR)", f"{df['vat_amount'].sum():,.2f}")

            tag = f"{by}_{start or lo}_{end or hi}"
            st.download_button("⬇ ERP Excel for this period", build_workbook(db.rows(conn, start, end, by=by)),
                               file_name=f"fatoora_erp_{tag.split('_', 1)[1]}.xlsx", type="primary", mime=XLSX)

            cat_df = df.assign(category=df["category"].map(CATEGORY_LABELS).fillna(df["category"]))
            a, b = st.columns(2)
            a.markdown("**By category**")
            a.dataframe(cat_df.groupby("category")[["subtotal", "vat_amount", "total"]].sum()
                        .sort_values("total", ascending=False), width="stretch")
            b.markdown("**By vendor**")
            b.dataframe(df.groupby("vendor_name")[["subtotal", "vat_amount", "total"]].sum()
                        .sort_values("total", ascending=False), width="stretch")

            # ---------------------------------------------------------- invoices + delete
            st.markdown("**Invoices** (tick ☐ to select for deletion)")
            table = df.drop(columns=["erp", "erp_status", "erp_ref", "erp_url", "currency", "created_at"]).copy()
            table.insert(0, "select", False)
            table["category"] = table["category"].map(CATEGORY_LABELS).fillna(table["category"])
            edited = st.data_editor(table, hide_index=True, width="stretch", key=f"hist_{tag}",
                                    disabled=[c for c in table.columns if c != "select"],
                                    column_config={"select": st.column_config.CheckboxColumn("☐", width="small")})
            selected = edited.loc[edited["select"], "id"].tolist()

            with st.expander("🗑 Delete invoices"):
                st.write(f"Selected: **{len(selected)}** · In this period: **{len(df)}**")
                sure = st.checkbox("I understand deleted invoices can't be recovered", key=f"sure_{tag}")
                x, y, z = st.columns(3)
                if x.button(f"Delete selected ({len(selected)})", disabled=not (sure and selected)):
                    n = db.delete(conn, selected)
                    st.toast(f"Deleted {n} invoice(s)")
                    st.rerun()
                if y.button(f"Delete all {len(df)} in this period", disabled=not sure):
                    n = db.delete(conn, df["id"].tolist())
                    st.toast(f"Deleted {n} invoice(s)")
                    st.rerun()
                total_all = db.count(conn)
                if z.button(f"Delete EVERYTHING ({total_all})", disabled=not sure, type="primary"):
                    n = db.delete_all(conn)
                    st.toast(f"Deleted all {n} invoice(s)")
                    st.rerun()
