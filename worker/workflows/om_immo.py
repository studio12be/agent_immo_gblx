"""OM-IMMO Gembloux watch: hourly detection of new listings for sale.

The workflow fetches every sale category of om-immo.be, keeps the listings
located in the entity of Gembloux, diffs them against the known set stored as
a JSON file via the Mistral Files API, and returns the new ones as the
execution output. Every side effect (HTTP, Files API) lives in an activity;
the diff and filtering are deterministic workflow code.
"""

import json
import re
import unicodedata
from datetime import datetime, timedelta
from typing import Any

import mistralai.workflows as workflows
from pydantic import BaseModel, ConfigDict

with workflows.workflow.unsafe.imports_passed_through():
    import httpx
    from bs4 import BeautifulSoup

BASE_URL = "https://om-immo.be"
SALE_CATEGORIES = (
    "maisons",
    "appartements",
    "immeubles-de-rapport",
    "terrains",
    "commercesbureaux",
    "entrepotsgarages",
)
STATE_FILENAME = "om-immo-gembloux-state.jsonl"
STATE_PURPOSE = "batch"
STATE_CUSTOM_ID = "om-immo-state"
STATE_MODEL = "mistral-small-latest"
GEMBLOUX_POSTAL_CODES = frozenset({"5030", "5031", "5032"})
GEMBLOUX_COMMUNES = frozenset(
    {
        "gembloux",
        "lonzee",
        "beuzet",
        "ernage",
        "sauveniere",
        "grand-leez",
        "bothey",
        "mazy",
        "corroy-le-chateau",
    }
)
OFFER_HREF_RE = re.compile(r"/fr/offre/(\d+)")
POSTAL_RE = re.compile(r"\b(\d{4})\b")
PRICE_RE = re.compile(r"(?:à\s*partir\s*de\s*)?€\s*[\d\s.,]+", re.IGNORECASE)
SOLD_LABELS = frozenset({"vendu", "loué", "loue"})


class WatchInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    force_baseline: bool = False


def _strip_accents(text: str) -> str:
    return "".join(
        ch for ch in unicodedata.normalize("NFKD", text) if not unicodedata.combining(ch)
    )


def _card_text(anchor: Any) -> str:
    node = anchor
    for _ in range(8):
        if node is None:
            break
        node = node.parent
        if node is None:
            break
        text = node.get_text("\n", strip=True)
        if text and POSTAL_RE.search(text) and "€" in text:
            return text
    parent = anchor.parent
    return parent.get_text("\n", strip=True) if parent is not None else ""


def extract_address(card_text: str) -> tuple[str | None, str | None]:
    """Return (address_line, postal_code) from a listing card text.

    When the street sits on its own line just above the postal line, both
    lines are joined; a single line holding street and postal code is kept
    as is.
    """
    lines = card_text.splitlines()
    for index, line in enumerate(lines):
        match = POSTAL_RE.search(line)
        if not match or not re.search(r"[A-Za-zÀ-ÿ]", line):
            continue
        postal = match.group(1)
        if line.lstrip().startswith(postal) and index > 0:
            previous = lines[index - 1].strip()
            if previous and not POSTAL_RE.search(previous):
                return f"{previous} {line.strip()}", postal
        return line.strip(), postal
    return None, None


def is_gembloux(address_line: str | None, postal_code: str | None) -> bool:
    if postal_code in GEMBLOUX_POSTAL_CODES:
        return True
    if not address_line:
        return False
    normalized = _strip_accents(address_line).lower()
    return any(commune in normalized for commune in GEMBLOUX_COMMUNES)


def extract_status(card_text: str) -> str | None:
    normalized = _strip_accents(card_text).lower()
    for label in ("sous offre", "vendu", "loué", "loue"):
        if label in normalized:
            return label
    return None


def extract_price(card_text: str) -> str | None:
    match = PRICE_RE.search(card_text)
    return match.group(0).strip() if match else None


def parse_listings(html: str, category: str) -> list[dict[str, Any]]:
    soup = BeautifulSoup(html, "html.parser")
    seen: set[str] = set()
    listings: list[dict[str, Any]] = []
    for anchor in soup.find_all("a", href=OFFER_HREF_RE):
        offer_id = OFFER_HREF_RE.search(anchor["href"]).group(1)
        if offer_id in seen:
            continue
        seen.add(offer_id)
        card_text = _card_text(anchor)
        address_line, postal_code = extract_address(card_text)
        listings.append(
            {
                "id": offer_id,
                "url": f"{BASE_URL}/fr/offre/{offer_id}",
                "category": category,
                "address": address_line,
                "postal_code": postal_code,
                "price": extract_price(card_text),
                "status": extract_status(card_text),
            }
        )
    return listings


def compute_new(
    known: dict[str, Any],
    current: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], dict[str, Any], int]:
    """Return (new listings excluding sold, updated known map, sold count)."""
    new_listings: list[dict[str, Any]] = []
    skipped_sold = 0
    updated = dict(known)
    for item in current:
        if item["id"] in updated:
            continue
        updated[item["id"]] = item
        if item.get("status") in SOLD_LABELS:
            skipped_sold += 1
            continue
        new_listings.append(item)
    return new_listings, updated, skipped_sold


def encode_state_file(state: dict[str, Any]) -> bytes:
    """Encode the state as a valid batch JSONL line (storage only, never run)."""
    line = {
        "custom_id": STATE_CUSTOM_ID,
        "body": {
            "model": STATE_MODEL,
            "max_tokens": 1,
            "messages": [{"role": "user", "content": json.dumps(state, ensure_ascii=False)}],
        },
    }
    return (json.dumps(line, ensure_ascii=False) + "\n").encode("utf-8")


def decode_state_file(content: str) -> dict[str, Any]:
    line = json.loads(content.strip().splitlines()[0])
    if line.get("custom_id") != STATE_CUSTOM_ID:
        raise ValueError(f"unexpected custom_id: {line.get('custom_id')}")
    return json.loads(line["body"]["messages"][0]["content"])


def _bearer_token() -> str:
    import os
    from pathlib import Path

    token_path = os.environ.get("MISTRAL_SA_TOKEN_PATH")
    if token_path and Path(token_path).exists():
        return Path(token_path).read_text().strip()
    return os.environ.get("MISTRAL_API_KEY", "")


def _api_base() -> str:
    import os

    return os.environ.get("SERVER_URL", "https://api.mistral.ai").rstrip("/")


def _api_headers() -> dict[str, str]:
    return {"Authorization": f"Bearer {_bearer_token()}"}


def _require_ok(response: httpx.Response, context: str) -> None:
    if response.is_error:
        raise RuntimeError(
            f"{context} failed with HTTP {response.status_code}: {response.text[:500]}"
        )


def _list_state_files(client: httpx.Client) -> list[dict[str, Any]]:
    response = client.get(
        f"{_api_base()}/v1/files", params={"purpose": STATE_PURPOSE}, headers=_api_headers()
    )
    _require_ok(response, "list files")
    return [f for f in response.json().get("data", []) if f.get("filename") == STATE_FILENAME]


@workflows.activity(start_to_close_timeout=timedelta(minutes=5))
async def fetch_listings() -> dict[str, Any]:
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
        )
    }
    listings: list[dict[str, Any]] = []
    page_counts: dict[str, int] = {}
    async with httpx.AsyncClient(headers=headers, timeout=30, follow_redirects=True) as client:
        for category in SALE_CATEGORIES:
            response = await client.get(f"{BASE_URL}/fr/ventes/{category}")
            response.raise_for_status()
            page_listings = parse_listings(response.text, category)
            page_counts[category] = len(page_listings)
            listings.extend(page_listings)
    return {
        "fetched_at": datetime.now().isoformat(),
        "page_counts": page_counts,
        "listings": listings,
    }


@workflows.activity(start_to_close_timeout=timedelta(minutes=2))
async def load_state() -> dict[str, Any] | None:
    with httpx.Client(timeout=30) as client:
        matching = _list_state_files(client)
        if not matching:
            return None
        matching.sort(key=lambda f: f.get("created_at", ""), reverse=True)
        response = client.get(
            f"{_api_base()}/v1/files/{matching[0]['id']}/content", headers=_api_headers()
        )
        _require_ok(response, "download state")
        return decode_state_file(response.text)


@workflows.activity(start_to_close_timeout=timedelta(minutes=2))
async def save_state(state: dict[str, Any]) -> dict[str, Any]:
    payload = encode_state_file(state)
    with httpx.Client(timeout=30) as client:
        previous = _list_state_files(client)
        response = client.post(
            f"{_api_base()}/v1/files",
            headers=_api_headers(),
            data={"purpose": STATE_PURPOSE},
            files={"file": (STATE_FILENAME, payload, "application/jsonl")},
        )
        _require_ok(response, "upload state")
        file_id = response.json()["id"]
        for old in previous:
            if old["id"] == file_id:
                continue
            try:
                client.request(
                    "DELETE", f"{_api_base()}/v1/files/{old['id']}", headers=_api_headers()
                )
            except httpx.HTTPError:
                pass
    return {"state_file_id": file_id, "replaced_files": len(previous)}


@workflows.workflow.define(name="om-immo-gembloux-watch")
class OmImmoGemblouxWatch:
    @workflows.workflow.entrypoint
    async def run(self, input: WatchInput | None = None) -> dict[str, Any]:
        params = input or WatchInput()
        fetched = await fetch_listings()
        gembloux = [
            item
            for item in fetched["listings"]
            if is_gembloux(item.get("address"), item.get("postal_code"))
        ]

        state = None if params.force_baseline else await load_state()
        known: dict[str, Any] = (state or {}).get("known", {})
        new_listings, updated_known, skipped_sold = compute_new(known, gembloux)

        new_state = {
            "version": 1,
            "updated_at": fetched["fetched_at"],
            "known": updated_known,
        }
        saved = await save_state(new_state)

        return {
            "baseline": state is None or params.force_baseline,
            "fetched_at": fetched["fetched_at"],
            "page_counts": fetched["page_counts"],
            "gembloux_total": len(gembloux),
            "known_total": len(updated_known),
            "new_count": len(new_listings),
            "skipped_sold": skipped_sold,
            "new_listings": new_listings,
            "state_file_id": saved["state_file_id"],
        }
