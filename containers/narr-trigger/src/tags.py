import re
from typing import Literal, cast

from pyarr import RadarrAPI, SonarrAPI

from src import Item

Arr = RadarrAPI | SonarrAPI
MediaType = Literal["movie", "series"]
STATE_LABEL = re.compile(r"narr-search-([0-9]+)-i([0-9]+)")


class SearchTags:
    def __init__(self, narr: Arr, media_type: MediaType):
        self.narr = narr
        self.media_type = media_type
        tags = cast(list[dict], narr.get_tag())
        self.ids_by_label: dict[str, int] = {}
        self.states_by_id: dict[int, tuple[int, int]] = {}
        for tag in tags:
            label = tag["label"]
            match = STATE_LABEL.fullmatch(label)
            if match:
                tag_id = tag["id"]
                self.ids_by_label[label] = tag_id
                self.states_by_id[tag_id] = (int(match[1]), int(match[2]))

    def state(self, item: Item) -> tuple[int, int]:
        # A previous run may have added the new tag just before an interrupted cleanup.
        return max(
            (self.states_by_id[tag_id] for tag_id in self._state_ids(item)),
            default=(0, 0),
        )

    def save(self, item: Item, count: int, indexers: int) -> None:
        label = f"narr-search-{count}-i{indexers}"
        tag_id = self.ids_by_label.get(label)
        if tag_id is None:
            tag_id = cast(int, self.narr.create_tag(label)["id"])
            self.ids_by_label[label] = tag_id
            self.states_by_id[tag_id] = (count, indexers)

        old_ids = self._state_ids(item)
        if tag_id not in old_ids:
            self._edit([int(item["id"])], [tag_id], "add")

        stale_ids = old_ids - {tag_id}
        if stale_ids:
            self._edit([int(item["id"])], sorted(stale_ids), "remove")

    def clear_completed(self, items: list[Item]) -> None:
        items_by_tag: dict[int, list[int]] = {}
        for item in items:
            if item["percent"] >= 100:
                for tag_id in self._state_ids(item):
                    items_by_tag.setdefault(tag_id, []).append(int(item["id"]))

        for tag_id, item_ids in items_by_tag.items():
            self._edit(item_ids, [tag_id], "remove")

    def _state_ids(self, item: Item) -> set[int]:
        return self.states_by_id.keys() & item.get("tags", [])

    def _edit(
        self, item_ids: list[int], tag_ids: list[int], mode: Literal["add", "remove"]
    ) -> None:
        # pyarr 5.2 exposes a public movie editor but no series editor method.
        self.narr._put(
            f"{self.media_type}/editor",
            self.narr.ver_uri,
            data={
                f"{self.media_type}Ids": item_ids,
                "tags": tag_ids,
                "applyTags": mode,
            },
        )
