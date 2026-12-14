#!/usr/bin/env python

import os
from typing import Callable, TypedDict, TypeVar

from pyarr import RadarrAPI, SonarrAPI

from src import Item
from src.radarr import get_radarr_items, search_radarr_item
from src.sonarr import get_sonarr_items, search_sonarr_item
from src.tags import MediaType, SearchTags


class ServerConfig(TypedDict):
    host_url: str | None
    api_key: str


servers: list[ServerConfig] = [
    {
        "host_url": os.environ.get("RADARR_HOST"),
        "api_key": os.environ.get("RADARR_API_KEY", "fbab53fa0a474e28a4a4f31443a057ca"),
    },
    {
        "host_url": os.environ.get("SONARR_HOST"),
        "api_key": os.environ.get("SONARR_API_KEY", "dfc4b7ca2bc8498f9c679d5021c16a2c"),
    },
]

ArrClient = TypeVar("ArrClient", RadarrAPI, SonarrAPI)


def run(
    narr: ArrClient,
    media_type: MediaType,
    get_items: Callable[[ArrClient], list[Item]],
    search_item: Callable[[ArrClient, Item], str],
) -> None:
    items = get_items(narr)
    tags = SearchTags(narr, media_type)
    tags.clear_completed(items)

    search = 0
    for item in narr.get_queue()["records"]:
        if item["status"].lower() not in ["unknown", "warning", "queued"]:
            search += 1
            print(item["status"])

    if search >= 5:
        return

    indexers = len(narr.get_indexer())
    candidates = []
    for item in items:
        if item["percent"] >= 100:
            continue
        count, previous_indexers = tags.state(item)
        if count < 10 or previous_indexers != indexers:
            candidates.append((count, item))

    candidates.sort(key=lambda candidate: (candidate[0], candidate[1]["percent"]))
    for count, item in candidates[:3]:
        search_item(narr, item)
        tags.save(item, count + 1, indexers)
        print("searched for", item["name"])


def main() -> None:
    radarr, sonarr = servers
    radarr_host = radarr["host_url"]
    if radarr_host:
        run(
            RadarrAPI(radarr_host, radarr["api_key"]),
            "movie",
            get_radarr_items,
            search_radarr_item,
        )
    sonarr_host = sonarr["host_url"]
    if sonarr_host:
        run(
            SonarrAPI(sonarr_host, sonarr["api_key"]),
            "series",
            get_sonarr_items,
            search_sonarr_item,
        )


if __name__ == "__main__":
    main()
