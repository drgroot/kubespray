from typing import NotRequired, TypedDict


class Item(TypedDict):
    name: str
    id: str
    percent: float
    tags: NotRequired[list[int]]
