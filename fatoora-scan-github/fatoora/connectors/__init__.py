"""Pick the ERP connector from settings.ERP."""
import itertools
from typing import Optional

from ..config import settings
from ..schemas import Invoice

_mock_ids = itertools.count(1)


def push_to_erp(inv: Invoice, file_bytes: Optional[bytes] = None, file_name: Optional[str] = None) -> dict:
    """Always returns a dict with status: created | failed | skipped. Never raises."""
    erp = settings.erp
    if erp == "none":
        return {"status": "skipped"}
    if erp == "mock":
        n = next(_mock_ids)
        return {"status": "created", "ref": f"BILL/{inv.invoice_date.year}/{n:04d} (mock)", "url": None}
    if erp == "odoo":
        from . import odoo
        try:
            return odoo.push(inv, file_bytes, file_name)
        except Exception as e:  # report, don't crash the UI
            return {"status": "failed", "error": str(e)}
    return {"status": "failed", "error": f"Unknown ERP '{erp}'. Use mock, odoo or none."}
