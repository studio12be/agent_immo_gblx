"""OM-IMMO Gembloux watch: hourly detection of new listings for sale.

The workflow fetches every sale category of om-immo.be, keeps the listings
located in the entity of Gembloux, diffs them against the known set stored as
the input of its hourly schedule via the Workflows API, and returns the new ones as the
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

WORKFLOW_NAME = "om-immo-gembloux-watch"
STUDIO_URL = "https://console.mistral.ai/build/workflows/deployments/om-immo-gembloux-watch"
BASE_URL = "https://om-immo.be"
IV_BASE_URL = "https://immovillages.com"
IV_PAGE_DATA_URL = f"{IV_BASE_URL}/page-data/fr/sale/page-data.json"
IV_TYPE_LABELS = {
    "house": "maison",
    "apartment": "appartement",
    "land": "terrain",
    "commercial": "commerce",
    "office": "bureau",
    "parking": "parking",
}
IV_ACTIVE_STATUSES = frozenset({"available", "option", "under_contract"})
IV_STATUS_LABELS = {
    "available": None,
    "option": "sous option",
    "under_contract": "sous compromis",
}
SALE_CATEGORIES = (
    "maisons",
    "appartements",
    "immeubles-de-rapport",
    "terrains",
    "commercesbureaux",
    "entrepotsgarages",
)
STATE_KEY = "watch_state"
WATCHED_POSTAL_CODES = frozenset(
    {"5030", "5031", "5032", "5033", "1450", "1451", "1452"}
)
WATCHED_COMMUNES = frozenset(
    {
        "gembloux",
        "lonzee",
        "beuzet",
        "ernage",
        "sauveniere",
        "grand leez",
        "bothey",
        "mazy",
        "corroy le chateau",
        "grand manil",
        "isnes les dames",
        "walhain saint paul",
        "tongrinne",
        "thorembais saint trond",
        "onoz",
    }
)

OFFER_HREF_RE = re.compile(r"/fr/offre/(\d+)")
SLUG_POSTAL_RE = re.compile(r"-(\d{4})-([a-z0-9-]+)")
POSTAL_RE = re.compile(r"\b(\d{4})\b")
PRICE_RE = re.compile(r"(?:à\s*partir\s*de\s*)?€\s*[\d\s.,]+", re.IGNORECASE)
SOLD_LABELS = frozenset({"vendu", "loué", "loue"})


class WatchInput(BaseModel):
    # The schedule passes its whole input (including the watch_state payload)
    # as the run input: ignore unknown keys instead of rejecting them.
    model_config = ConfigDict(extra="ignore")

    force_baseline: bool = False
    test_notification: bool = False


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

    The site renders the street, the postal code and the commune as separate
    elements; it also merges them on one line in some themes, so both shapes
    are handled.
    """
    lines = [line.strip() for line in card_text.splitlines() if line.strip()]
    for index, line in enumerate(lines):
        match = POSTAL_RE.search(line)
        if not match:
            continue
        postal = match.group(1)
        remainder = line.replace(match.group(0), "", 1).strip(" ,;-")
        if remainder and re.search(r"[A-Za-zÀ-ÿ]", remainder):
            return line, postal
        parts = []
        if index > 0 and re.search(r"[A-Za-zÀ-ÿ]", lines[index - 1]) and not POSTAL_RE.search(lines[index - 1]):
            parts.append(lines[index - 1])
        parts.append(line)
        if (
            index + 1 < len(lines)
            and re.search(r"[A-Za-zÀ-ÿ]", lines[index + 1])
            and not POSTAL_RE.search(lines[index + 1])
        ):
            parts.append(lines[index + 1])
        return " ".join(parts), postal
    return None, None


def is_watched_zone(address_line: str | None, postal_code: str | None) -> bool:
    if postal_code in WATCHED_POSTAL_CODES:
        return True
    if not address_line:
        return False
    normalized = " ".join(
        _strip_accents(address_line).lower().replace("-", " ").replace("'", " ").split()
    )
    return any(
        normalized == commune or normalized.endswith(f" {commune}")
        for commune in WATCHED_COMMUNES
    )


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
        slug_match = SLUG_POSTAL_RE.search(anchor["href"])
        if slug_match:
            postal_code = slug_match.group(1)
            if address_line is None:
                address_line = f"{postal_code} {slug_match.group(2).replace('-', ' ')}"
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


def build_slack_message(
    new_listings: list[dict[str, Any]],
    gembloux_total: int,
    known_total: int,
    skipped_sold: int,
    page_errors: dict[str, str],
) -> str:
    summary = (
        f"Biens actuels dans la zone : {gembloux_total} · "
        f"Connus : {known_total} · Vendus ignorés : {skipped_sold}"
    )
    if page_errors:
        summary += f"\n:warning: Pages en échec ce tour : {', '.join(sorted(page_errors))}"
    link = f"<{STUDIO_URL}|Voir le détail dans Studio>"
    if not new_listings:
        return (
            ":white_check_mark: *Veille OM-IMMO Gembloux* — exécution terminée, "
            f"rien de nouveau.\n{summary}\n{link}"
        )
    lines = [f":house_buildings: *{len(new_listings)} nouveau(x) bien(s) à vendre à Gembloux et alentours (8 km) :*"]
    for item in new_listings[:20]:
        parts = [item.get("address") or "Adresse inconnue"]
        if item.get("price"):
            parts.append(item["price"])
        if item.get("status"):
            parts.append(f"({item['status']})")
        lines.append(f"- {', '.join(parts)} — {item['url']}")
    if len(new_listings) > 20:
        lines.append(f"- … et {len(new_listings) - 20} autres")
    lines.append("")
    lines.append(f"{summary}\n{link}")
    return "\n".join(lines)


@workflows.activity(start_to_close_timeout=timedelta(minutes=1))
async def send_slack_notification(message: str) -> dict[str, Any]:
    import os

    webhook_url = os.environ.get("SLACK_WEBHOOK_URL", "").strip()
    if not webhook_url:
        return {"sent": False, "reason": "SLACK_WEBHOOK_URL not configured"}
    with httpx.Client(timeout=15) as client:
        response = client.post(webhook_url, json={"text": message})
        _require_ok(response, "slack notification")
    return {"sent": True}


def parse_immovillages(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """Parse the Immo Villages page-data JSON into listing dicts."""
    edges = ((payload.get("result") or {}).get("data") or {}).get("allProperty") or {}
    nodes = [edge.get("node") or {} for edge in (edges.get("edges") or [])]
    listings: list[dict[str, Any]] = []
    for node in nodes:
        attrs = node.get("attributes") or {}
        status = attrs.get("status")
        if status not in IV_ACTIVE_STATUSES:
            continue
        prop_id = node.get("id")
        if not prop_id:
            continue
        loc = attrs.get("location") or {}
        city = str(loc.get("city") or "").strip().title()
        postal = str(loc.get("postal_code") or "").strip()
        type_label = IV_TYPE_LABELS.get(node.get("type"), str(node.get("type") or "bien"))
        price_attr = (attrs.get("price") or {}).get("published_price") or {}
        amount = price_attr.get("amount")
        price = f"€ {amount:,.0f}".replace(",", ".") if isinstance(amount, (int, float)) else None
        listings.append(
            {
                "id": f"iv:{prop_id}",
                "url": f"{IV_BASE_URL}/fr/sale/{prop_id}/",
                "category": f"immovillages/{type_label}",
                "address": f"{type_label.capitalize()} à {city}" if city else f"{type_label.capitalize()} (adresse indisponible)",
                "postal_code": postal,
                "price": price,
                "status": IV_STATUS_LABELS.get(status),
            }
        )
    return listings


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
    page_errors: dict[str, str] = {}
    async with httpx.AsyncClient(headers=headers, timeout=30, follow_redirects=True) as client:
        for category in SALE_CATEGORIES:
            try:
                response = await client.get(f"{BASE_URL}/fr/ventes/{category}")
                response.raise_for_status()
            except httpx.HTTPError as error:
                page_errors[category] = str(error)[:200]
                continue
            page_listings = parse_listings(response.text, category)
            page_counts[category] = len(page_listings)
            listings.extend(page_listings)
        try:
            response = await client.get(IV_PAGE_DATA_URL)
            response.raise_for_status()
            iv_listings = parse_immovillages(response.json())
            page_counts["immovillages"] = len(iv_listings)
            listings.extend(iv_listings)
        except (httpx.HTTPError, ValueError) as error:
            page_errors["immovillages"] = str(error)[:200]
    if not listings and page_errors:
        raise RuntimeError(f"all listing pages failed: {page_errors}")
    return {
        "fetched_at": datetime.now().isoformat(),
        "page_counts": page_counts,
        "page_errors": page_errors,
        "listings": listings,
    }


def _list_schedules(client: httpx.Client) -> list[dict[str, Any]]:
    response = client.get(
        f"{_api_base()}/v1/workflows/schedules",
        params={"workflow_name": WORKFLOW_NAME},
        headers=_api_headers(),
    )
    _require_ok(response, "list schedules")
    return response.json().get("schedules", [])


def find_state_schedule(schedules: list[dict[str, Any]]) -> dict[str, Any] | None:
    for schedule in schedules:
        input_data = schedule.get("input")
        if isinstance(input_data, dict) and STATE_KEY in input_data:
            return schedule
    return None


SCHEDULE_PASSTHROUGH_FIELDS = (
    "cron_expressions",
    "intervals",
    "calendars",
    "skip",
    "start_at",
    "end_at",
    "jitter",
    "time_zone_name",
    "policy",
    "max_executions",
)


def build_schedule_update(
    schedule: dict[str, Any],
    state: dict[str, Any] | None,
) -> dict[str, Any]:
    schedule_payload = {key: schedule[key] for key in SCHEDULE_PASSTHROUGH_FIELDS if key in schedule}
    schedule_payload["schedule_id"] = schedule["schedule_id"]
    base_input = schedule.get("input") if isinstance(schedule.get("input"), dict) else {}
    schedule_payload["input"] = {**base_input, STATE_KEY: state}
    body: dict[str, Any] = {"workflow_identifier": WORKFLOW_NAME, "schedule": schedule_payload}
    if schedule.get("deployment_name"):
        body["deployment_name"] = schedule["deployment_name"]
    return body


@workflows.activity(start_to_close_timeout=timedelta(minutes=2))
async def load_state_from_schedule() -> dict[str, Any]:
    with httpx.Client(timeout=30) as client:
        schedule = find_state_schedule(_list_schedules(client))
        if schedule is None:
            return {"schedule_id": None, "state": None}
        state = schedule["input"].get(STATE_KEY)
        return {"schedule_id": schedule["schedule_id"], "state": state, "schedule": schedule}


@workflows.activity(start_to_close_timeout=timedelta(minutes=2))
async def save_state_to_schedule(payload: dict[str, Any]) -> dict[str, Any]:
    if payload.get("schedule_id") is None:
        return {"saved": False}
    body = build_schedule_update(payload["schedule"], payload.get("state"))
    with httpx.Client(timeout=30) as client:
        response = client.post(
            f"{_api_base()}/v1/workflows/schedules", json=body, headers=_api_headers()
        )
        _require_ok(response, "save state to schedule")
    return {"saved": True}


@workflows.workflow.define(name="om-immo-gembloux-watch")
class OmImmoGemblouxWatch:
    @workflows.workflow.entrypoint
    async def run(self, input: WatchInput | None = None) -> dict[str, Any]:
        params = input or WatchInput()
        fetched = await fetch_listings()
        gembloux = [
            item
            for item in fetched["listings"]
            if is_watched_zone(item.get("address"), item.get("postal_code"))
        ]

        state_info = None if params.force_baseline else await load_state_from_schedule()
        state = (state_info or {}).get("state")
        known: dict[str, Any] = (state or {}).get("known", {})
        new_listings, updated_known, skipped_sold = compute_new(known, gembloux)

        new_state = {
            "version": 1,
            "updated_at": fetched["fetched_at"],
            "known": updated_known,
        }
        saved_info = await save_state_to_schedule(
            {
                "schedule_id": (state_info or {}).get("schedule_id"),
                "schedule": (state_info or {}).get("schedule"),
                "state": new_state,
            }
        )

        notification: dict[str, Any] = {"sent": False, "reason": "slack webhook not configured"}
        if params.test_notification:
            notification = await send_slack_notification(
                ":house_buildings: Test de la veille OM-IMMO Gembloux — la notification fonctionne."
            )
        else:
            notification = await send_slack_notification(
                build_slack_message(
                    new_listings if not params.force_baseline else [],
                    len(gembloux),
                    len(updated_known),
                    skipped_sold,
                    fetched.get("page_errors", {}),
                )
            )

        return {
            "baseline": state is None or params.force_baseline,
            "fetched_at": fetched["fetched_at"],
            "page_counts": fetched["page_counts"],
            "gembloux_total": len(gembloux),
            "known_total": len(updated_known),
            "new_count": len(new_listings),
            "skipped_sold": skipped_sold,
            "new_listings": new_listings,
            "state_persisted": saved_info.get("saved", False),
            "notification": notification,
        }
