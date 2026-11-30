"""Settings from environment variables / .env"""
import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()
ROOT = Path(__file__).resolve().parent.parent


def _env(name: str, default: str = "") -> str:
    return os.getenv(name, default).strip()


def _flag(name: str, default: str = "0") -> bool:
    return _env(name, default).lower() in {"1", "true", "yes", "on"}


@dataclass
class Settings:
    # Test mode: canned data for any file (used by the automated tests).
    mock: bool = field(default_factory=lambda: _flag("FATOORA_MOCK", "0"))

    # Who reads the invoice: hybrid (local rules + local AI fallback) | rules | lmstudio | ollama | claude
    extractor: str = field(default_factory=lambda: _env("EXTRACTOR", "hybrid").lower())
    anthropic_model: str = field(default_factory=lambda: _env("ANTHROPIC_MODEL", "claude-sonnet-5-5"))
    ollama_url: str = field(default_factory=lambda: _env("OLLAMA_URL", "http://localhost:11434").rstrip("/"))
    ollama_model: str = field(default_factory=lambda: _env("OLLAMA_MODEL", "qwen2.5vl:7b"))
    # LM Studio (or any OpenAI-compatible local server: llama.cpp, vLLM, Jan...)
    lmstudio_url: str = field(default_factory=lambda: _env("LMSTUDIO_URL", "http://localhost:1234/v1").rstrip("/"))
    lmstudio_model: str = field(default_factory=lambda: _env("LMSTUDIO_MODEL"))  # empty = first loaded model

    # Where approved invoices go besides the local ledger + ERP Excel: none | odoo | mock
    erp: str = field(default_factory=lambda: _env("ERP", "none").lower())

    # Odoo
    odoo_url: str = field(default_factory=lambda: _env("ODOO_URL", "http://localhost:8069").rstrip("/"))
    odoo_db: str = field(default_factory=lambda: _env("ODOO_DB"))
    odoo_api_key: str = field(default_factory=lambda: _env("ODOO_API_KEY"))
    odoo_protocol: str = field(default_factory=lambda: _env("ODOO_PROTOCOL", "json2").lower())  # json2 (Odoo 19+) | xmlrpc (Odoo 14-18)
    odoo_user: str = field(default_factory=lambda: _env("ODOO_USER"))  # login email, needed for xmlrpc only
    odoo_post_bills: bool = field(default_factory=lambda: _flag("ODOO_POST_BILLS", "0"))  # 0 = leave as Draft for an accountant

    # Validation
    vat_rate: float = field(default_factory=lambda: float(_env("VAT_RATE", "15")))
    tolerance: float = field(default_factory=lambda: float(_env("AMOUNT_TOLERANCE", "0.05")))

    db_path: str = field(default_factory=lambda: _env("DB_PATH", str(ROOT / "fatoora.db")))


settings = Settings()
