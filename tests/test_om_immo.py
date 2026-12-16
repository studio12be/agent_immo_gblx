import json
from pathlib import Path

from worker.workflows.om_immo import (
    STUDIO_URL,
    parse_immovillages,
    build_schedule_update,
    build_slack_message,
    compute_new,
    extract_address,
    extract_price,
    extract_status,
    find_state_schedule,
    is_watched_zone,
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


def test_is_watched_zone_matches_radius():
    assert is_watched_zone("Rue du Moulin 56, 5030 Gembloux", "5030")
    assert is_watched_zone("Rue de la Station 1, 5030 Lonzée", "5030")
    assert is_watched_zone("Chemin du Bois 2, 5031 Ernage", "5031")
    assert is_watched_zone("Rue Basse 3, 5033 Sauvenière", "5033")
    assert is_watched_zone("Rue de Chastre 5, 1451 Cortil-Noirmont", "1451")
    assert is_watched_zone("Rue du Village 1, 5140 Tongrinne", "5140")
    assert is_watched_zone("Rue X 1, 1457 Walhain-Saint-Paul", "1457")
    assert is_watched_zone("Rue X 1, 5190 Onoz", "5190")
    assert is_watched_zone("Rue X 1, 5000 Namur", "5000") is False
    assert is_watched_zone("Rue Y 2, 5002 Saint-Servais", "5002") is False
    assert is_watched_zone("Rue Z 3, 1457 Nil-Saint-Vincent-Saint-Martin", "1457") is False
    assert is_watched_zone("Rue Z 4, 1361 Thorembais-les-Béguinottes", "1361") is False
    assert is_watched_zone("Rue Z 5, 5140 Ligny", "5140") is False
    assert is_watched_zone("Rue de Tongrinne 18, 5190 Balâtre", "5190") is False
    assert is_watched_zone("Rue de Gembloux 7, 5190 Jemeppe-sur-Sambre", "5190") is False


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


def test_extract_address_and_price_split_lines():
    text = "Maison\nRue Eugène-Coulon 22\n5032\nBothey\nÀ partir de € 399.000"
    address, postal = extract_address(text)
    assert postal == "5032"
    assert address == "Rue Eugène-Coulon 22 5032 Bothey"
    assert "399.000" in extract_price(text)
    assert extract_status(text) is None


def test_extract_address_single_line():
    text = "Maison\nRue Eugène-Coulon 22, 5030 Gembloux\n€ 399.000"
    address, postal = extract_address(text)
    assert postal == "5030"
    assert address == "Rue Eugène-Coulon 22, 5030 Gembloux"


def test_extract_status():
    assert extract_status("Appartement\nRue X 1\n5030 Gembloux\n€ 199.000\nVendu") == "vendu"
    assert extract_status("Appartement\nRue X 1\n5030 Gembloux\n€ 199.000\nSous offre") == "sous offre"


def test_state_roundtrip_shape():
    state = {"version": 1, "updated_at": "2026-01-01T00:00:00", "known": {"1": {"id": "1"}}}
    assert json.loads(json.dumps(state)) == state


def test_find_state_schedule():
    schedules = [
        {"schedule_id": "other", "input": {"foo": 1}},
        {"schedule_id": "s1", "input": {"watch_state": None}},
    ]
    assert find_state_schedule(schedules)["schedule_id"] == "s1"
    assert find_state_schedule([{"schedule_id": "x", "input": None}]) is None


def test_build_schedule_update():
    schedule = {
        "schedule_id": "s1",
        "input": {"watch_state": {"known": {"1": {}}}},
        "cron_expressions": ["17 * * * *"],
        "time_zone_name": "Europe/Brussels",
        "policy": {"pause_on_failure": True},
        "deployment_name": "om-immo-gembloux-watch",
    }
    body = build_schedule_update(schedule, {"version": 1, "known": {}})
    assert body["workflow_identifier"] == "om-immo-gembloux-watch"
    assert body["deployment_name"] == "om-immo-gembloux-watch"
    assert body["schedule"]["schedule_id"] == "s1"
    assert body["schedule"]["cron_expressions"] == ["17 * * * *"]
    assert body["schedule"]["input"]["watch_state"] == {"version": 1, "known": {}}


def test_build_slack_message():
    listings = [
        {"address": "Rue X 1 5030 Gembloux", "price": "\u20ac 199.000", "status": None, "url": "u1"},
        {"address": "Rue Y 2 5032 Mazy", "price": "\u20ac 285.000", "status": "vendu", "url": "u2"},
    ]
    message = build_slack_message(listings, 15, 14, 4, {})
    assert "2 nouveau(x)" in message
    assert "Rue X 1 5030 Gembloux, \u20ac 199.000 \u2014 u1" in message
    assert "(vendu)" in message
    assert "Biens actuels dans la zone : 15" in message
    assert "Vendus ignorés : 4" in message
    assert "<" + STUDIO_URL + "|Voir le détail dans Studio>" in message


def test_build_slack_idle_message():
    message = build_slack_message([], 15, 14, 0, {"terrains": "HTTP 403"})
    assert "rien de nouveau" in message
    assert ":warning: Pages en échec ce tour : terrains" in message
    assert "Voir le détail dans Studio" in message


def test_watch_input_ignores_schedule_payload():
    from worker.workflows.om_immo import WatchInput
    params = WatchInput.model_validate({"watch_state": {"known": {"1": {}}}})
    assert params.force_baseline is False
    assert params.test_notification is False


def test_parse_immovillages():
    payload = {
        "result": {
            "data": {
                "allProperty": {
                    "edges": [
                        {
                            "node": {
                                "id": "abc-123",
                                "type": "house",
                                "attributes": {
                                    "status": "available",
                                    "location": {"city": "GEMBLOUX", "postal_code": "5030"},
                                    "price": {"published_price": {"amount": 295000, "currency": "EUR"}},
                                },
                            }
                        },
                        {
                            "node": {
                                "id": "def-456",
                                "type": "land",
                                "attributes": {
                                    "status": "option",
                                    "location": {"city": "CHASTRE", "postal_code": "1450"},
                                    "price": {"published_price": {"amount": 175000, "currency": "EUR"}},
                                },
                            }
                        },
                        {
                            "node": {
                                "id": "ghi-789",
                                "type": "house",
                                "attributes": {
                                    "status": "sold",
                                    "location": {"city": "GEMBLOUX", "postal_code": "5030"},
                                },
                            }
                        },
                    ]
                }
            }
        }
    }
    listings = parse_immovillages(payload)
    assert len(listings) == 2
    first = listings[0]
    assert first["id"] == "iv:abc-123"
    assert first["url"].endswith("/fr/sale/abc-123/")
    assert first["address"] == "Maison à Gembloux"
    assert first["price"] == "\u20ac 295.000"
    assert first["status"] is None
    assert listings[1]["status"] == "sous option"
