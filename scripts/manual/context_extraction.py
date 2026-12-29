"""Manual probe for explicit-tag context retrieval against the canonical v1 API.

Not collected by pytest. Start the API (``make api``), then run
``uv run --locked python scripts/manual/context_extraction.py``.
"""

from __future__ import annotations

import httpx

BASE_URL = "http://localhost:8000/api/v1"
REQUEST_TIMEOUT_SECONDS = 15.0
ENTITY_IDS = ["char_black_knight", "loc_kings_gate", "sys_magic"]


def main() -> None:
    nodes = [
        {
            "id": "char_black_knight",
            "type": "Character",
            "properties": {"name": "The Black Knight", "hp": 100},
        },
        {
            "id": "loc_kings_gate",
            "type": "Location",
            "properties": {"name": "King's Gate", "danger_level": "High"},
        },
        {
            "id": "sys_magic",
            "type": "System",
            "properties": {"name": "Dark Magic", "rules": "Requires sacrifice"},
        },
    ]
    payload = {
        "text": (
            "The [Black Knight](entity:Character:char_black_knight) stood before the "
            "[Kings Gate](entity:Location:loc_kings_gate)."
        ),
        "context_type": "scene_generation",
    }

    with httpx.Client(base_url=BASE_URL, timeout=REQUEST_TIMEOUT_SECONDS) as client:
        try:
            print("Setting up test nodes...")
            for node in nodes:
                client.post("/entities", json=node).raise_for_status()

            print("Setting up test edges...")
            client.post(
                "/edges",
                json={
                    "source": "char_black_knight",
                    "target": "loc_kings_gate",
                    "type": "LOCATED_AT",
                    "properties": {"since": "yesterday"},
                },
            ).raise_for_status()
            client.post(
                "/edges",
                json={
                    "source": "char_black_knight",
                    "target": "sys_magic",
                    "type": "USES_MAGIC",
                    "properties": {"skill": 99},
                },
            ).raise_for_status()

            print("Testing TAG and Context Engine retrieval...")
            response = client.post("/context", json=payload)
            print(f"Status Code: {response.status_code}")
            if response.status_code == 200:
                returned = response.json().get("nodes", [])
                print(f"Returned {len(returned)} nodes dynamically.")
                for node in returned:
                    print(f" - {node['id']} ({node['type']})")
            else:
                print(response.text)
        except httpx.HTTPError as e:
            print(f"Failed: {e}")
        finally:
            print("Cleaning up...")
            for entity_id in ENTITY_IDS:
                try:
                    client.delete(f"/entities/{entity_id}")
                except httpx.HTTPError as exc:
                    print(f"Cleanup warning for {entity_id}: {exc}")


if __name__ == "__main__":
    main()
