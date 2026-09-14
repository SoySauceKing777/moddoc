"""Persistence for unverified discovery hints used to guide scholarly search."""

from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any


PATH = Path(__file__).resolve().parent / "quant_model_sources" / "discovery_leads.json"


def read() -> list[dict[str, Any]]:
    if not PATH.exists():
        return []
    try:
        data = json.loads(PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    return data if isinstance(data, list) else []


def write(leads: list[dict[str, Any]]) -> None:
    PATH.parent.mkdir(parents=True, exist_ok=True)
    PATH.write_text(json.dumps(leads, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def add(model: str, field: str, statement: str, url: str = "", origin: str = "AI Overview", urls=None) -> dict[str, Any]:
    model, field, statement, url = map(lambda x: str(x or "").strip(), (model, field, statement, url))
    if not model or not field or not statement:
        raise ValueError("model, field, and statement are required")
    raw_urls = urls if isinstance(urls, list) else str(urls or "").replace(",", "\n").splitlines()
    cited_urls = list(dict.fromkeys(item.strip() for item in raw_urls if str(item).strip()))
    if url and url not in cited_urls:
        cited_urls.insert(0, url)
    leads = read()
    lead = {
        "id": f"lead-{int(datetime.now(timezone.utc).timestamp() * 1000)}",
        "model": model, "field": field, "statement": statement, "url": url,
        "urls": cited_urls,
        "origin": origin or "manual discovery", "status": "unverified",
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    leads.append(lead)
    write(leads)
    return lead


def matching(model: str, field: str) -> list[dict[str, Any]]:
    key = model.casefold().strip()
    return [lead for lead in read()
            if (str(lead.get("model", "")).casefold().strip() == key
                or key in str(lead.get("model", "")).casefold().strip()
                or str(lead.get("model", "")).casefold().strip() in key)
            and str(lead.get("field", "")).strip() == field]


def update(lead_id: str, **changes: Any) -> None:
    leads = read()
    for lead in leads:
        if lead.get("id") == lead_id:
            lead.update(changes)
            lead["updated_at"] = datetime.now(timezone.utc).isoformat()
    write(leads)
