"""Push an approved invoice to Odoo as a Vendor Bill (account.move, move_type=in_invoice).

Two transports, same calls:
  json2  - Odoo 19+: POST {url}/json/2/<model>/<method> with 'Authorization: bearer <api key>'
  xmlrpc - Odoo 14-18 (deprecated in 19): /xmlrpc/2/object execute_kw
"""
import base64
import xmlrpc.client
from typing import Any, Optional

import requests

from ..config import settings
from ..schemas import Invoice


class OdooError(RuntimeError):
    pass


class OdooClient:
    def __init__(self, url=None, db=None, api_key=None, protocol=None, user=None, session=None):
        self.url = (url or settings.odoo_url).rstrip("/")
        self.db = db if db is not None else settings.odoo_db
        self.api_key = api_key or settings.odoo_api_key
        self.protocol = protocol or settings.odoo_protocol
        self.user = user or settings.odoo_user
        self.session = session or requests.Session()
        self._uid = None
        if not self.api_key:
            raise OdooError("ODOO_API_KEY is not set (Odoo > Preferences > Account Security > New API Key).")

    # ---- transport
    def call(self, model: str, method: str, ids: Optional[list[int]] = None, **kwargs) -> Any:
        if self.protocol == "xmlrpc":
            return self._call_xmlrpc(model, method, ids, kwargs)
        headers = {"Authorization": f"bearer {self.api_key}", "Content-Type": "application/json; charset=utf-8",
                   "User-Agent": "fatoora-scan"}
        if self.db:
            headers["X-Odoo-Database"] = self.db
        body = dict(kwargs)
        if ids is not None:
            body["ids"] = ids
        resp = self.session.post(f"{self.url}/json/2/{model}/{method}", json=body, headers=headers, timeout=30)
        if resp.status_code >= 400:
            try:
                msg = resp.json().get("message", resp.text)
            except ValueError:
                msg = resp.text
            raise OdooError(f"Odoo {resp.status_code} on {model}.{method}: {msg[:300]}")
        return resp.json()

    def _call_xmlrpc(self, model, method, ids, kwargs):
        if self._uid is None:
            if not (self.db and self.user):
                raise OdooError("xmlrpc needs ODOO_DB and ODOO_USER.")
            common = xmlrpc.client.ServerProxy(f"{self.url}/xmlrpc/2/common")
            self._uid = common.authenticate(self.db, self.user, self.api_key, {})
            if not self._uid:
                raise OdooError("Odoo authentication failed (check ODOO_DB, ODOO_USER, ODOO_API_KEY).")
        obj = xmlrpc.client.ServerProxy(f"{self.url}/xmlrpc/2/object", allow_none=True)
        args = [ids] if ids is not None else []
        try:
            return obj.execute_kw(self.db, self._uid, self.api_key, model, method, args, kwargs)
        except xmlrpc.client.Fault as e:
            raise OdooError(f"Odoo fault on {model}.{method}: {e.faultString[:300]}") from e

    # ---- helpers
    def _create(self, model: str, vals: dict) -> int:
        result = self.call(model, "create", vals_list=[vals])
        return result[0] if isinstance(result, list) else result

    def find_or_create_vendor(self, inv: Invoice) -> int:
        vat = (inv.vendor_vat_number or "").replace(" ", "")
        domain = [["vat", "=", vat]] if vat else [["name", "=ilike", inv.vendor_name]]
        found = self.call("res.partner", "search_read", domain=domain, fields=["id"], limit=1)
        if found:
            return found[0]["id"]
        vals = {"name": inv.vendor_name, "is_company": True, "supplier_rank": 1}
        if vat:
            vals["vat"] = vat
        return self._create("res.partner", vals)

    def purchase_tax_ids(self) -> dict[float, int]:
        """Map VAT percent -> purchase tax id (e.g. 15.0 -> 7). Empty if no taxes are configured."""
        taxes = self.call("account.tax", "search_read",
                          domain=[["type_tax_use", "=", "purchase"], ["amount_type", "=", "percent"]],
                          fields=["id", "amount"])
        out: dict[float, int] = {}
        for t in taxes:
            out.setdefault(float(t["amount"]), t["id"])
        return out

    def bill_exists(self, partner_id: int, ref: str) -> Optional[int]:
        found = self.call("account.move", "search_read",
                          domain=[["move_type", "=", "in_invoice"], ["partner_id", "=", partner_id], ["ref", "=", ref]],
                          fields=["id"], limit=1)
        return found[0]["id"] if found else None

    def bill_url(self, move_id: int) -> str:
        return f"{self.url}/web#id={move_id}&model=account.move&view_type=form"


def push(inv: Invoice, file_bytes: Optional[bytes] = None, file_name: Optional[str] = None,
         client: Optional[OdooClient] = None) -> dict:
    odoo = client or OdooClient()
    partner_id = odoo.find_or_create_vendor(inv)

    existing = odoo.bill_exists(partner_id, inv.invoice_number)
    if existing:
        raise OdooError(f"Vendor bill with reference {inv.invoice_number} already exists in Odoo (id {existing}).")

    taxes = odoo.purchase_tax_ids()
    lines = []
    for l in inv.lines:
        line = {"name": l.description, "quantity": l.quantity,
                "price_unit": round(l.line_total / l.quantity, 4) if l.quantity else l.unit_price}
        tax_id = taxes.get(float(l.vat_rate))
        line["tax_ids"] = [[6, 0, [tax_id]]] if tax_id else [[6, 0, []]]
        lines.append([0, 0, line])

    move_id = odoo._create("account.move", {
        "move_type": "in_invoice",
        "partner_id": partner_id,
        "ref": inv.invoice_number,
        "invoice_date": inv.invoice_date.isoformat(),
        "narration": "Imported by Fatoora Scan" + (f" — {inv.confidence_notes}" if inv.confidence_notes else ""),
        "invoice_line_ids": lines,
    })

    if file_bytes and file_name:  # keep the original scan on the bill
        odoo._create("ir.attachment", {
            "name": file_name, "datas": base64.b64encode(file_bytes).decode(),
            "res_model": "account.move", "res_id": move_id,
        })

    if settings.odoo_post_bills:
        odoo.call("account.move", "action_post", ids=[move_id])

    missing_tax = [l.vat_rate for l in inv.lines if l.vat_rate and float(l.vat_rate) not in taxes]
    note = f"No {missing_tax[0]:g}% purchase tax in Odoo; lines added without tax." if missing_tax else None
    return {"status": "created", "ref": f"Odoo bill #{move_id}", "id": move_id, "url": odoo.bill_url(move_id),
            "note": note}
