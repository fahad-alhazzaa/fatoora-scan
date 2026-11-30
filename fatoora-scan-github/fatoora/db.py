"""Local SQLite store of processed invoices + Excel export."""
import json
import sqlite3
from datetime import date, datetime
from io import BytesIO
from typing import Optional

import pandas as pd

from .config import settings
from .schemas import Invoice

SCHEMA = """
CREATE TABLE IF NOT EXISTS invoices (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    vendor_name TEXT, vendor_vat_number TEXT, invoice_number TEXT, invoice_date TEXT,
    currency TEXT, subtotal REAL, vat_amount REAL, total REAL,
    file_name TEXT, data_json TEXT,
    erp TEXT, erp_status TEXT, erp_ref TEXT, erp_url TEXT, erp_error TEXT,
    created_at TEXT, category TEXT, payment TEXT
)"""
NEW_COLUMNS = {"category": "TEXT", "payment": "TEXT"}  # added after v1; migrated automatically


def connect(path: Optional[str] = None) -> sqlite3.Connection:
    conn = sqlite3.connect(path or settings.db_path, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute(SCHEMA)
    existing = {r["name"] for r in conn.execute("PRAGMA table_info(invoices)")}
    for col, typ in NEW_COLUMNS.items():
        if col not in existing:
            conn.execute(f"ALTER TABLE invoices ADD COLUMN {col} {typ}")
    conn.commit()
    return conn


def is_duplicate(conn: sqlite3.Connection, vat: Optional[str], invoice_number: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM invoices WHERE invoice_number = ? AND IFNULL(vendor_vat_number,'') = IFNULL(?, '')",
        (invoice_number, vat),
    ).fetchone()
    return row is not None


def save(conn: sqlite3.Connection, inv: Invoice, file_name: str, erp: str, result: dict,
         category: str = "general", payment: str = "bank") -> int:
    cur = conn.execute(
        """INSERT INTO invoices (vendor_name, vendor_vat_number, invoice_number, invoice_date, currency,
           subtotal, vat_amount, total, file_name, data_json, erp, erp_status, erp_ref, erp_url, erp_error, created_at,
           category, payment)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (inv.vendor_name, (inv.vendor_vat_number or "").replace(" ", "") or None, inv.invoice_number.strip(),
         inv.invoice_date.isoformat(), inv.currency, inv.subtotal, inv.vat_amount, inv.total, file_name,
         inv.model_dump_json(), erp, result.get("status"), result.get("ref"), result.get("url"), result.get("error"),
         datetime.now().isoformat(timespec="seconds"), category, payment),
    )
    conn.commit()
    return cur.lastrowid


DATE_FIELDS = {"uploaded": "created_at", "invoice": "invoice_date"}  # created_at = when it was uploaded & saved


def _range(start: Optional[date], end: Optional[date], by: str = "uploaded") -> tuple[str, list]:
    col = DATE_FIELDS[by]
    clauses, params = [], []
    if start:
        clauses.append(f"substr({col}, 1, 10) >= ?")
        params.append(start.isoformat())
    if end:
        clauses.append(f"substr({col}, 1, 10) <= ?")
        params.append(end.isoformat())
    return (" WHERE " + " AND ".join(clauses)) if clauses else "", params


def all_invoices(conn: sqlite3.Connection, start: Optional[date] = None, end: Optional[date] = None,
                 by: str = "uploaded") -> pd.DataFrame:
    where, params = _range(start, end, by)
    return pd.read_sql_query(
        "SELECT id, substr(created_at, 1, 16) AS uploaded_at, invoice_date, vendor_name, vendor_vat_number, invoice_number, IFNULL(category,'general') AS category, "
        "subtotal, vat_amount, total, currency, IFNULL(payment,'bank') AS payment, erp, erp_status, erp_ref, erp_url, "
        f"created_at FROM invoices{where} ORDER BY {DATE_FIELDS[by]} DESC, id DESC",
        conn, params=params,
    )


def delete(conn: sqlite3.Connection, ids: list[int]) -> int:
    if not ids:
        return 0
    cur = conn.execute(f"DELETE FROM invoices WHERE id IN ({','.join('?' * len(ids))})", [int(i) for i in ids])
    conn.commit()
    return cur.rowcount


def count(conn: sqlite3.Connection) -> int:
    return conn.execute("SELECT COUNT(*) FROM invoices").fetchone()[0]


def delete_all(conn: sqlite3.Connection) -> int:
    """Wipe the whole local ledger (start fresh)."""
    n = count(conn)
    conn.execute("DELETE FROM invoices")
    conn.commit()
    return n


def date_bounds(conn: sqlite3.Connection, by: str = "uploaded") -> tuple[Optional[date], Optional[date]]:
    col = DATE_FIELDS[by]
    lo, hi = conn.execute(f"SELECT MIN(substr({col},1,10)), MAX(substr({col},1,10)) FROM invoices").fetchone()
    return (date.fromisoformat(lo) if lo else None, date.fromisoformat(hi) if hi else None)


def rows(conn: sqlite3.Connection, start: Optional[date] = None, end: Optional[date] = None,
         ids: Optional[list[int]] = None, by: str = "uploaded") -> list[tuple[int, Invoice, str, str]]:
    """(id, invoice, category, payment) for saved invoices in the date range (or the given ids), oldest first."""
    where, params = _range(start, end, by)
    if ids is not None:
        ids = [int(i) for i in ids] or [-1]
        where += (" AND " if where else " WHERE ") + f"id IN ({','.join('?' * len(ids))})"
        params += ids
    out = []
    for r in conn.execute("SELECT id, data_json, IFNULL(category,'general') c, IFNULL(payment,'bank') p "
                          f"FROM invoices{where} ORDER BY invoice_date, id", params):
        out.append((r["id"], Invoice.model_validate_json(r["data_json"]), r["c"], r["p"]))
    return out


def to_excel(conn: sqlite3.Connection, start: Optional[date] = None, end: Optional[date] = None,
             by: str = "uploaded") -> bytes:
    """Two sheets: one row per invoice, and one row per line item."""
    headers = all_invoices(conn, start, end, by)
    where, params = _range(start, end, by)
    lines = []
    for row in conn.execute(f"SELECT id, invoice_number, vendor_name, data_json FROM invoices{where}", params):
        for l in json.loads(row["data_json"]).get("lines", []):
            lines.append({"invoice_id": row["id"], "invoice_number": row["invoice_number"],
                          "vendor_name": row["vendor_name"], **l})
    buf = BytesIO()
    with pd.ExcelWriter(buf, engine="openpyxl") as xw:
        headers.to_excel(xw, sheet_name="Invoices", index=False)
        pd.DataFrame(lines).to_excel(xw, sheet_name="Line items", index=False)
    return buf.getvalue()
