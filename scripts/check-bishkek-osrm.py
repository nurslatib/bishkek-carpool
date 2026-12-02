"""Reproducible live OSRM checks against the local Geofabrik PBF snapshot.

Requires `osmium==4.3.1` in ignored data/tools (see docs/testing.md) and a
running OSRM on http://127.0.0.1:5000. No third-party route service is used.
"""

import json
import os
import sys
import urllib.request
from pathlib import Path

import osmium

PBF = Path(__file__).resolve().parents[1] / "data/osrm/kyrgyzstan-latest.osm.pbf"
BASE_URL = os.environ.get("OSRM_AUDIT_URL", "http://127.0.0.1:5000").rstrip("/")
CASES = (
    (
        "Киевская",
        374851982,
        "Киев көчөсү",
        (74.6020962, 42.8747402),
        (74.6080705, 42.8745318),
    ),
    (
        "Токтогула",
        91765018,
        "Токтогул көчөсү",
        (74.6057664, 42.8721428),
        (74.5910120, 42.8726450),
    ),
)
TURN_RESTRICTION_ID = 2577222  # Токомбаева -> Айтматова, left turn


class GraphTagAudit(osmium.SimpleHandler):
    def __init__(self) -> None:
        super().__init__()
        self.ways: dict[int, dict[str, str]] = {}
        self.restriction: dict[str, object] | None = None

    def way(self, way: osmium.osm.Way) -> None:
        if way.id in {case[1] for case in CASES}:
            self.ways[way.id] = dict(way.tags)

    def relation(self, relation: osmium.osm.Relation) -> None:
        if relation.id == TURN_RESTRICTION_ID:
            self.restriction = {
                "tags": dict(relation.tags),
                "members": {member.role: member.ref for member in relation.members},
            }


def route(start: tuple[float, float], end: tuple[float, float]) -> dict:
    coordinates = ";".join(f"{lon:.7f},{lat:.7f}" for lon, lat in (start, end))
    url = (
        f"{BASE_URL}/route/v1/driving/{coordinates}"
        "?overview=full&geometries=geojson&steps=true&alternatives=false"
    )
    with urllib.request.urlopen(url, timeout=10) as response:
        payload = json.load(response)
    assert payload["code"] == "Ok", payload.get("code")
    result = payload["routes"][0]
    coordinates = result["geometry"]["coordinates"]
    assert result["geometry"]["type"] == "LineString" and len(coordinates) >= 2
    assert result["distance"] > 0 and result["duration"] > 0
    for actual, expected in ((coordinates[0], start), (coordinates[-1], end)):
        assert abs(actual[0] - expected[0]) < 0.0005
        assert abs(actual[1] - expected[1]) < 0.0005
    assert all(-180 <= lon <= 180 and -90 <= lat <= 90 for lon, lat in coordinates)
    return result


def road_names(result: dict) -> set[str]:
    return {step["name"] for step in result["legs"][0]["steps"] if step.get("name")}


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")
    tags = GraphTagAudit()
    tags.apply_file(str(PBF))
    assert tags.restriction is not None
    assert tags.restriction["tags"]["restriction"] == "no_left_turn"
    assert tags.restriction["members"] == {
        "from": 721163997,
        "via": 620859875,
        "to": 191017198,
    }
    print("OSM relation 2577222: no_left_turn at Tokombaeva–Aitmatova (tag confirmed)")
    for street, way_id, osm_name, allowed_start, allowed_end in CASES:
        assert tags.ways[way_id]["oneway"] == "yes"
        allowed = route(allowed_start, allowed_end)
        reverse = route(allowed_end, allowed_start)
        allowed_roads = road_names(allowed)
        reverse_roads = road_names(reverse)
        assert osm_name in allowed_roads
        assert any(name != osm_name for name in reverse_roads), reverse_roads
        assert reverse["distance"] > allowed["distance"]
        print(
            f"{street}: OSM way {way_id} oneway=yes; "
            f"allowed={allowed['distance']:.1f}m/{len(allowed['geometry']['coordinates'])}pts; "
            f"reverse={reverse['distance']:.1f}m/{len(reverse['geometry']['coordinates'])}pts; "
            f"reverse roads={', '.join(sorted(reverse_roads))}"
        )
    turn_start = (74.5862814, 42.8293345)
    turn_end = (74.58518, 42.8283)
    forbidden_left = route(turn_start, turn_end)
    reverse = route(turn_end, turn_start)
    # Instead of the direct left at 74.58525, the line continues west and
    # returns on the opposite carriageway before turning south.
    assert min(lon for lon, _ in forbidden_left["geometry"]["coordinates"]) < 74.584
    assert "Чыңгыз Айтматов проспекти" in road_names(forbidden_left)
    print(
        "Tokombaeva -> Aitmatova south: "
        f"detour={forbidden_left['distance']:.1f}m/"
        f"{len(forbidden_left['geometry']['coordinates'])}pts; "
        f"reverse={reverse['distance']:.1f}m"
    )


if __name__ == "__main__":
    main()
