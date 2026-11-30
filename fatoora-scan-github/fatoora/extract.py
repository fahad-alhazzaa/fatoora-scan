"""Invoice image / PDF -> Invoice, using Claude vision + forced tool call for structured output."""
import base64
import json
import mimetypes
from datetime import date
from pathlib import Path
from typing import Optional

from .config import ROOT, settings
from .schemas import Invoice, _to_date

PROMPT = """Extract this invoice into the record_invoice tool.
The invoice may be in Arabic, English or both (Saudi tax invoice / فاتورة ضريبية).
- Copy numbers exactly as printed; do not "fix" totals that look wrong, the system validates them later.
- Amounts are numbers without currency symbols or thousands separators.
- If a field is missing or unreadable, use null (where allowed) and explain in confidence_notes.
"""

IMAGE_TYPES = {"image/png", "image/jpeg", "image/webp", "image/gif"}


def _content_block(data: bytes, filename: str) -> dict:
    media_type = mimetypes.guess_type(filename)[0] or "application/octet-stream"
    if media_type == "image/jpg":
        media_type = "image/jpeg"
    b64 = base64.standard_b64encode(data).decode()
    if media_type == "application/pdf":
        return {"type": "document", "source": {"type": "base64", "media_type": media_type, "data": b64}}
    if media_type in IMAGE_TYPES:
        return {"type": "image", "source": {"type": "base64", "media_type": media_type, "data": b64}}
    raise ValueError(f"Unsupported file type: {media_type}. Use PDF, PNG, JPG or WEBP.")


def extract_invoice(data: bytes, filename: str) -> Invoice:
    if settings.mock:
        return mock_extract(filename)
    if settings.extractor == "hybrid":
        return extract_with_hybrid(data, filename)
    if settings.extractor == "rules":  # no AI: QR + PDF text + OCR + regex
        from .rules import extract_with_rules
        return extract_with_rules(data, filename)
    if settings.extractor == "ollama":
        return extract_with_ollama(data, filename)
    if settings.extractor == "lmstudio":
        return extract_with_lmstudio(data, filename)
    return extract_with_claude(data, filename)


def extract_with_claude(data: bytes, filename: str) -> Invoice:
    import anthropic

    client = anthropic.Anthropic()  # reads ANTHROPIC_API_KEY
    tool = {
        "name": "record_invoice",
        "description": "Record the structured data extracted from one invoice.",
        "input_schema": Invoice.model_json_schema(),
    }
    resp = client.messages.create(
        model=settings.anthropic_model,
        max_tokens=4096,
        tools=[tool],
        tool_choice={"type": "tool", "name": "record_invoice"},
        messages=[{"role": "user", "content": [_content_block(data, filename), {"type": "text", "text": PROMPT}]}],
    )
    tool_use = next(b for b in resp.content if b.type == "tool_use")
    return Invoice.model_validate(tool_use.input)


# ------------------------------------------------------------------ free local model (Ollama)
def _inline_refs(schema: dict) -> dict:
    """Replace $ref/$defs with the actual definitions (simpler for local models' JSON grammars)."""
    defs = schema.get("$defs", {})

    def walk(node):
        if isinstance(node, dict):
            if "$ref" in node:
                return walk(defs[node["$ref"].split("/")[-1]])
            return {k: walk(v) for k, v in node.items() if k != "$defs"}
        if isinstance(node, list):
            return [walk(x) for x in node]
        return node

    return walk(schema)


def _to_images(data: bytes, filename: str, max_pages: int = 3) -> list[bytes]:
    """Ollama vision models take images, so render PDF pages to PNG."""
    if not filename.lower().endswith(".pdf"):
        return [data]
    import io

    import pypdfium2 as pdfium

    pdf = pdfium.PdfDocument(data)
    images = []
    for i in range(min(len(pdf), max_pages)):
        buf = io.BytesIO()
        pdf[i].render(scale=2).to_pil().save(buf, format="PNG")
        images.append(buf.getvalue())
    return images


def extract_with_ollama(data: bytes, filename: str) -> Invoice:
    import requests

    schema = _inline_refs(Invoice.model_json_schema())
    prompt = (PROMPT.replace("into the record_invoice tool", "and reply ONLY with JSON matching this schema")
              + "\nUse ISO dates (YYYY-MM-DD). The seller is the company that issued the invoice (المورد), "
                "not the customer (العميل).\n\nSchema:\n" + json.dumps(schema, ensure_ascii=False))
    body = {
        "model": settings.ollama_model,
        "messages": [{"role": "user", "content": prompt,
                      "images": [base64.b64encode(img).decode() for img in _to_images(data, filename)]}],
        "format": schema,  # Ollama structured outputs: the reply is forced to match the schema
        "stream": False,
        "options": {"temperature": 0},
    }
    try:
        resp = requests.post(f"{settings.ollama_url}/api/chat", json=body, timeout=600)
    except requests.ConnectionError:
        raise RuntimeError("Can't reach Ollama. Is it installed and running? (https://ollama.com/download)")
    if resp.status_code == 404:
        raise RuntimeError(f"Model '{settings.ollama_model}' not found. Run: ollama pull {settings.ollama_model}")
    resp.raise_for_status()
    return Invoice.model_validate_json(resp.json()["message"]["content"])


# ------------------------------------------------------------------ free local model (LM Studio)
def _local_prompt(schema: dict) -> str:
    return (PROMPT.replace("into the record_invoice tool", "and reply ONLY with JSON matching this schema")
            + "\nUse ISO dates (YYYY-MM-DD). The seller is the company that issued the invoice (المورد), "
              "not the customer (العميل).\n\nSchema:\n" + json.dumps(schema, ensure_ascii=False))


def _mime(img: bytes) -> str:
    if img[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if img[:4] == b"RIFF" and img[8:12] == b"WEBP":
        return "image/webp"
    return "image/png"


def extract_with_lmstudio(data: bytes, filename: str) -> Invoice:
    """LM Studio's local server speaks the OpenAI Chat Completions API (default http://localhost:1234/v1)."""
    import requests

    base = settings.lmstudio_url
    try:
        model = settings.lmstudio_model
        if not model:  # use whatever model is loaded
            models = requests.get(f"{base}/models", timeout=10).json().get("data", [])
            if not models:
                raise RuntimeError("LM Studio has no model loaded. Load a vision model first.")
            model = models[0]["id"]

        schema = _inline_refs(Invoice.model_json_schema())
        content = [{"type": "text", "text": _local_prompt(schema)}]
        for img in _to_images(data, filename):
            url = f"data:{_mime(img)};base64,{base64.b64encode(img).decode()}"
            content.append({"type": "image_url", "image_url": {"url": url}})

        resp = requests.post(f"{base}/chat/completions", timeout=600, json={
            "model": model,
            "messages": [{"role": "user", "content": content}],
            "response_format": {"type": "json_schema", "json_schema": {"name": "invoice", "schema": schema}},
            "temperature": 0,
        })
    except requests.ConnectionError:
        raise RuntimeError("Can't reach LM Studio. Open LM Studio → Developer → Start Server (port 1234).")
    if resp.status_code >= 400:
        raise RuntimeError(f"LM Studio error {resp.status_code}: {resp.text[:300]}")
    text = resp.json()["choices"][0]["message"]["content"]
    text = text.strip().removeprefix("```json").removeprefix("```").removesuffix("```").strip()
    return Invoice.model_validate_json(text)


# ------------------------------------------------------------------ local hybrid (rules + local AI)
def _needs_local_ai(inv: Invoice) -> bool:
    """Return True when deterministic rules left gaps that a local vision model can fill."""
    notes = inv.confidence_notes or ""
    return (
        not inv.lines
        or not inv.invoice_number
        or inv.total <= 0
        or inv.vendor_name == "UNKNOWN - please fill"
        or not inv.vendor_vat_number
        or "Invoice date not found" in notes
    )


def _try_local_ai(data: bytes, filename: str) -> tuple[Optional[Invoice], Optional[str]]:
    """Try locally running vision servers (LM Studio, then Ollama). Returns (None, None) if unavailable."""
    import requests

    # 1. LM Studio (OpenAI-compatible local server)
    try:
        models = requests.get(f"{settings.lmstudio_url}/models", timeout=2).json().get("data", [])
        if settings.lmstudio_model or models:
            return extract_with_lmstudio(data, filename), "LM Studio"
    except (requests.RequestException, RuntimeError, ValueError):
        pass

    # 2. Ollama
    try:
        resp = requests.get(f"{settings.ollama_url}/api/tags", timeout=2)
        if resp.status_code == 200:
            return extract_with_ollama(data, filename), "Ollama"
    except (requests.RequestException, RuntimeError, ValueError):
        pass

    return None, None


def _merge_rules_and_ai(rules_inv: Invoice, ai_inv: Invoice, qr, provider: str) -> Invoice:
    """Merge deterministic rules/QR output with local AI output; ZATCA QR stays authoritative."""
    if qr:
        qr_date = _to_date(qr.timestamp[:10]) if qr.timestamp else None
        inv_date = qr_date if isinstance(qr_date, date) else ai_inv.invoice_date
        total = qr.total if qr.total is not None else (ai_inv.total or rules_inv.total)
        vat_amount = qr.vat_amount if qr.vat_amount is not None else (ai_inv.vat_amount or rules_inv.vat_amount)
        subtotal = (
            round(qr.total - qr.vat_amount, 2)
            if qr.total is not None and qr.vat_amount is not None
            else (ai_inv.subtotal or rules_inv.subtotal)
        )
        vendor_name = qr.seller_name or ai_inv.vendor_name or rules_inv.vendor_name
        vendor_vat = qr.vat_number or ai_inv.vendor_vat_number or rules_inv.vendor_vat_number
    else:
        inv_date = (
            ai_inv.invoice_date
            if "Invoice date not found" in (rules_inv.confidence_notes or "")
            else rules_inv.invoice_date
        )
        total = ai_inv.total if ai_inv.total > 0 else rules_inv.total
        vat_amount = ai_inv.vat_amount if ai_inv.total > 0 else rules_inv.vat_amount
        subtotal = ai_inv.subtotal if ai_inv.total > 0 else rules_inv.subtotal
        vendor_name = (
            ai_inv.vendor_name
            if ai_inv.vendor_name and not ai_inv.vendor_name.startswith("UNKNOWN")
            else rules_inv.vendor_name
        )
        vendor_vat = ai_inv.vendor_vat_number or rules_inv.vendor_vat_number

    notes = [f"Hybrid ({'ZATCA QR + ' if qr else ''}rules + {provider})."]
    if rules_inv.confidence_notes:
        for flag in ("differs from printed", "Printed subtotal"):
            if flag in rules_inv.confidence_notes:
                notes.append(rules_inv.confidence_notes)
                break
    if ai_inv.confidence_notes:
        notes.append(ai_inv.confidence_notes)

    return Invoice(
        vendor_name=vendor_name,
        vendor_vat_number=vendor_vat,
        invoice_number=rules_inv.invoice_number or ai_inv.invoice_number,
        invoice_date=inv_date,
        currency=ai_inv.currency or rules_inv.currency,
        buyer_name=ai_inv.buyer_name or rules_inv.buyer_name,
        buyer_vat_number=rules_inv.buyer_vat_number or ai_inv.buyer_vat_number,
        lines=rules_inv.lines or ai_inv.lines,
        subtotal=subtotal,
        vat_amount=vat_amount,
        total=total,
        confidence_notes=" ".join(notes),
    )


def extract_with_hybrid(data: bytes, filename: str) -> Invoice:
    """Local hybrid: run ZATCA QR + PDF text + OCR rules first; use local AI only to fill gaps."""
    from .rules import _extract_with_rules_and_qr

    rules_inv, qr = _extract_with_rules_and_qr(data, filename)
    if not _needs_local_ai(rules_inv):
        return rules_inv

    ai_inv, provider = _try_local_ai(data, filename)
    if ai_inv is None or provider is None:
        note = "Local AI (LM Studio / Ollama) not reachable; used rules-only extraction."
        existing = rules_inv.confidence_notes
        return rules_inv.model_copy(update={"confidence_notes": f"{existing} {note}".strip() if existing else note})

    return _merge_rules_and_ai(rules_inv, ai_inv, qr, provider)


# ------------------------------------------------------------------ demo mode
SAMPLES = ROOT / "samples"


def mock_extract(filename: str) -> Invoice:
    """Return the ground truth for a bundled sample (or sample 1 for any other file)."""
    truth = SAMPLES / "ground_truth.json"
    data = json.loads(truth.read_text(encoding="utf-8"))
    key = Path(filename).name
    return Invoice.model_validate(data.get(key, data["invoice_1_valid.png"]))
