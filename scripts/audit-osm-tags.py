"""Inspect street tags and turn restrictions in the exact PBF used by local OSRM.

Install the optional reader into ignored data/tools with:
python -m pip install --target data/tools osmium==4.3.1
Then set PYTHONPATH=data/tools and run this script with --name.
"""

import argparse
import json
from pathlib import Path

import osmium

PBF = Path(__file__).resolve().parents[1] / "data/osrm/kyrgyzstan-latest.osm.pbf"
TAG_KEYS = (
    "name",
    "name:ru",
    "highway",
    "oneway",
    "access",
    "vehicle",
    "motor_vehicle",
    "motorcar",
    "bus",
    "psv",
    "bus:lanes",
    "bus:lanes:forward",
    "bus:lanes:backward",
    "motor_vehicle:lanes",
    "vehicle:lanes",
    "lanes:bus",
    "access:conditional",
    "motor_vehicle:conditional",
)


class StreetAudit(osmium.SimpleHandler):
    def __init__(self, name: str) -> None:
        super().__init__()
        self.name = name.casefold()
        self.ways: list[dict] = []
        self.restrictions: list[dict] = []

    def way(self, way: osmium.osm.Way) -> None:
        names = " ".join(way.tags.get(key, "") for key in ("name", "name:ru", "name:en"))
        if self.name not in names.casefold():
            return
        coordinates = [
            [round(node.lon, 7), round(node.lat, 7)]
            for node in way.nodes
            if node.location.valid()
        ]
        if not coordinates or not any(
            74.4 <= longitude <= 74.8 and 42.7 <= latitude <= 43.0
            for longitude, latitude in coordinates
        ):
            return
        self.ways.append(
            {
                "id": way.id,
                "tags": {key: way.tags[key] for key in TAG_KEYS if key in way.tags},
                "first": coordinates[0],
                "last": coordinates[-1],
                "coordinates": coordinates,
                "node_ids": [node.ref for node in way.nodes],
            }
        )

    def relation(self, relation: osmium.osm.Relation) -> None:
        if relation.tags.get("type") != "restriction":
            return
        self.restrictions.append(
            {
                "id": relation.id,
                "tags": dict(relation.tags),
                "members": [{"type": member.type, "id": member.ref, "role": member.role} for member in relation.members],
            }
        )


class RestrictionMemberAudit(osmium.SimpleHandler):
    def __init__(self, way_ids: set[int], node_ids: set[int]) -> None:
        super().__init__()
        self.way_ids = way_ids
        self.node_ids = node_ids
        self.ways: dict[int, dict] = {}
        self.nodes: dict[int, list[float]] = {}

    def node(self, node: osmium.osm.Node) -> None:
        if node.id in self.node_ids and node.location.valid():
            self.nodes[node.id] = [round(node.lon, 7), round(node.lat, 7)]

    def way(self, way: osmium.osm.Way) -> None:
        if way.id in self.way_ids:
            self.ways[way.id] = {
                "tags": {key: way.tags[key] for key in TAG_KEYS if key in way.tags},
                "coordinates": [
                    [round(node.lon, 7), round(node.lat, 7)]
                    for node in way.nodes
                    if node.location.valid()
                ],
            }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--name", required=True, help="Substring of the OSM street name")
    parser.add_argument("--limit", type=int, default=20)
    args = parser.parse_args()
    audit = StreetAudit(args.name)
    audit.apply_file(str(PBF), locations=True)
    road_ids = {way["id"] for way in audit.ways}
    restrictions = [
        relation
        for relation in audit.restrictions
        if any(member["type"] == "w" and member["id"] in road_ids for member in relation["members"])
    ]
    member_way_ids = {
        member["id"]
        for relation in restrictions
        for member in relation["members"]
        if member["type"] == "w"
    }
    via_node_ids = {
        member["id"]
        for relation in restrictions
        for member in relation["members"]
        if member["type"] == "n" and member["role"] == "via"
    }
    members = RestrictionMemberAudit(member_way_ids, via_node_ids)
    if restrictions:
        members.apply_file(str(PBF), locations=True)
    for relation in restrictions:
        for member in relation["members"]:
            if member["type"] == "w":
                member.update(members.ways.get(member["id"], {}))
            if member["type"] == "n":
                member["coordinate"] = members.nodes.get(member["id"])
    print(
        json.dumps(
            {
                "pbf": str(PBF),
                "matching_ways": len(audit.ways),
                "ways": audit.ways[: args.limit],
                "restrictions": restrictions,
            },
            ensure_ascii=True,
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
