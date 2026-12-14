import json
from pathlib import Path

from worker.workflows.om_immo import (
    compute_new,
    decode_state_file,
    encode_state_file,
    extract_address,
    extract_price,
    extract_status,
    is_gembloux,
    parse_listings,
)

FIXTURES = Path(__file__).parent / "fixtures"


def _page(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def test_parse_listings_extracts_offers():
    html = _page("ventes_maisons.html")
    listings = parse_listings(html, "maisons")
    ids = [item["id"] for item in listings]
    assert "4373040" in ids
    assert len(ids) == len(set(ids))
    gembloux_item = next(i for i in listings if i["id"] == "4373040")
    assert gembloux_item["postal_code"] == "5030"
    assert "Gembloux" in gembloux_item["address"]
    assert gembloux_item["url"].endswith("/fr/offre/4373040")


def test_is_gembloux_matches_entity():
    assert is_gembloux("Rue du Moulin 56, 5030 Gembloux", "5030")
    assert is_gembloux("Rue de la Station 1, 5030 Lonzée", "5030")
    assert is_gembloux("Chemin du Bois 2, 5031 Ernage", "5031")
    assert is_gembloux("Rue X 1, 5000 Namur", "5000") is False
    assert is_gembloux("Rue Y 2, 5002 Saint-Servais", "5002") is False


def test_compute_new_reports_only_unknown():
    known = {"111": {"id": "111", "url": "u", "status": None}}
    current = [
        {"id": "111", "url": "u", "address": "a", "status": None},
        {"id": "222", "url": "v", "address": "b", "status": None},
        {"id": "333", "url": "w", "address": "c", "status": "vendu"},
    ]
    new, updated, skipped_sold = compute_new(known, current)
    assert [item["id"] for item in new] == ["222"]
    assert skipped_sold == 1
    assert set(updated) == {"111", "222", "333"}


def test_extract_address_and_price():
    text = "Maison\nRue Eugène-Coulon 22\n5032 Bothey\nÀ partir de € 399.000"
    address, postal = extract_address(text)
    assert postal == "5032"
    assert "Eugène-Coulon" in address
    assert "399.000" in extract_price(text)
    assert extract_status(text) is None


def test_extract_status():
    assert extract_status("Appartement\nRue X 1\n5030 Gembloux\n€ 199.000\nVendu") == "vendu"
    assert extract_status("Appartement\nRue X 1\n5030 Gembloux\n€ 199.000\nSous offre") == "sous offre"


def test_state_roundtrip_shape():
    state = {"version": 1, "updated_at": "2026-01-01T00:00:00", "known": {"1": {"id": "1"}}}
    assert json.loads(json.dumps(state)) == state


def test_state_file_roundtrip():
    state = {
        "version": 1,
        "updated_at": "2026-01-01T00:00:00",
        "known": {"4373040": {"id": "4373040", "address": "Rue X 1, 5030 Gembloux"}},
    }
    content = encode_state_file(state).decode("utf-8")
    assert len(content.strip().splitlines()) == 1
    line = json.loads(content.strip())
    assert line["custom_id"] == "om-immo-state"
    assert line["body"]["messages"][0]["role"] == "user"
    assert decode_state_file(content) == state
