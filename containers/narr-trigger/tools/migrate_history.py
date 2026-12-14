"""Copy retry counters from a mounted legacy Iceberg table into Arr tags."""

import argparse
import os
import runpy

from pyarr import RadarrAPI, SonarrAPI

from src import Item
from src.radarr import get_radarr_items
from src.sonarr import get_sonarr_items
from src.tags import SearchTags


def migrate(rows: list[dict], items: list[Item], tags: SearchTags) -> int:
    history: dict[str, tuple[int, int]] = {}
    for row in rows:
        item_id = row["id"]
        state = (row["searchcount"], row["indexers"])
        history[item_id] = max(state, history.get(item_id, (0, 0)))

    migrated = 0
    for item in items:
        count, indexers = history.get(item["id"], (0, 0))
        if count > 0 and item["percent"] < 100 and tags.state(item) == (0, 0):
            tags.save(item, count, indexers)
            migrated += 1
    return migrated


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("app", choices=["radarr", "sonarr"])
    parser.add_argument("legacy_module", help="Path to the previous image's src/table.py")
    args = parser.parse_args()

    prefix = args.app.upper()
    host = os.environ[f"{prefix}_HOST"]
    api_key = os.environ[f"{prefix}_API_KEY"]
    table = runpy.run_path(args.legacy_module)["MY_TABLE"]
    rows = table.read(
        columns=["id", "searchcount", "indexers"],
        partitions={"host_url": [host]},
    ).to_pylist()

    if args.app == "radarr":
        radarr = RadarrAPI(host, api_key)
        count = migrate(rows, get_radarr_items(radarr), SearchTags(radarr, "movie"))
    else:
        sonarr = SonarrAPI(host, api_key)
        count = migrate(rows, get_sonarr_items(sonarr), SearchTags(sonarr, "series"))
    print(f"Migrated {count} titles in {args.app}")


if __name__ == "__main__":
    main()
