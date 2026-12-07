from unittest.mock import Mock, call

from pyarr import RadarrAPI, SonarrAPI

from main import run
from src.radarr import get_radarr_items
from src.tags import SearchTags
from tools.migrate_history import migrate


def item(id_, percent, tags=()):
    return {"id": str(id_), "name": str(id_), "percent": percent, "tags": list(tags)}


def test_save_keeps_latest_state_when_removal_was_interrupted():
    narr = Mock(spec=RadarrAPI)
    narr.ver_uri = "/api/v3"
    narr.get_tag.return_value = [
        {"id": 1, "label": "narr-search-9-i5"},
        {"id": 2, "label": "narr-search-10-i4"},
        {"id": 3, "label": "manual"},
    ]
    narr.create_tag.return_value = {"id": 4, "label": "narr-search-11-i5"}
    tags = SearchTags(narr, "movie")
    movie = item(123, 50, [1, 2, 3])

    assert tags.state(movie) == (10, 4)
    tags.save(movie, 11, 5)
    tags.save(item(124, 25), 11, 5)

    narr.create_tag.assert_called_once_with("narr-search-11-i5")
    assert narr._put.call_args_list == [
        call("movie/editor", "/api/v3", data={"movieIds": [123], "tags": [4], "applyTags": "add"}),
        call("movie/editor", "/api/v3", data={"movieIds": [123], "tags": [1, 2], "applyTags": "remove"}),
        call("movie/editor", "/api/v3", data={"movieIds": [124], "tags": [4], "applyTags": "add"}),
    ]


def test_run_clears_completed_items_when_queue_is_busy():
    narr = Mock(spec=SonarrAPI)
    narr.ver_uri = "/api/v3"
    narr.get_tag.return_value = [
        {"id": 1, "label": "narr-search-2-i3"},
        {"id": 2, "label": "manual"},
    ]
    narr.get_queue.return_value = {"records": [{"status": "Downloading"}] * 5}
    items = [item(1, 100, [1, 2]), item(2, 100, [1]), item(3, 95, [1, 2])]
    search = Mock()

    run(narr, "series", Mock(return_value=items), search)

    narr._put.assert_called_once_with(
        "series/editor",
        "/api/v3",
        data={"seriesIds": [1, 2], "tags": [1], "applyTags": "remove"},
    )
    search.assert_not_called()


def test_radarr_clears_only_movies_that_meet_quality_rules():
    narr = Mock(spec=RadarrAPI)
    narr.ver_uri = "/api/v3"
    narr.get_tag.return_value = [{"id": 1, "label": "narr-search-2-i3"}]
    narr.get_queue.return_value = {"records": [{"status": "Downloading"}] * 5}
    narr.get_movie.return_value = [
        {
            "id": id_,
            "year": year,
            "sizeOnDisk": 100,
            "tags": [1, 9],
            "movieFile": {"relativePath": filename},
        }
        for id_, year, filename in [
            (1, 2014, "1080p REMUX.mkv"),
            (2, 2015, "2160p REMUX.mkv"),
            (3, 2015, "1080p REMUX.mkv"),
            (4, 2015, "2160p WEB-DL.mkv"),
        ]
    ]

    run(narr, "movie", get_radarr_items, Mock())

    narr._put.assert_called_once_with(
        "movie/editor",
        "/api/v3",
        data={"movieIds": [1, 2], "tags": [1], "applyTags": "remove"},
    )


def test_run_prioritizes_fewer_searches_then_lower_completion():
    narr = Mock(spec=RadarrAPI)
    narr.ver_uri = "/api/v3"
    narr.get_tag.return_value = [
        {"id": 1, "label": "narr-search-10-i2"},
        {"id": 2, "label": "narr-search-10-i3"},
        {"id": 3, "label": "narr-search-1-i3"},
        {"id": 4, "label": "narr-search-2-i3"},
    ]
    narr.create_tag.return_value = {"id": 5}
    narr.get_queue.return_value = {"records": []}
    narr.get_indexer.return_value = [{}, {}, {}]
    items = [
        item(1, 99, [1]),
        item(2, 0, [2]),
        item(3, 50),
        item(4, 100),
        item(5, 0),
        item(6, 0, [3]),
    ]
    search = Mock()

    run(narr, "movie", Mock(return_value=items), search)

    assert search.call_args_list == [call(narr, items[i]) for i in [4, 2, 5]]

    search.reset_mock()
    run(narr, "movie", Mock(return_value=items[:2]), search)

    search.assert_called_once_with(narr, items[0])
    assert narr.create_tag.call_args == call("narr-search-11-i3")


def test_migration_copies_state_for_incomplete_untagged_titles():
    narr = Mock(spec=SonarrAPI)
    narr.ver_uri = "/api/v3"
    narr.get_tag.return_value = [{"id": 4, "label": "narr-search-9-i1"}]
    narr.create_tag.return_value = {"id": 5}
    tags = SearchTags(narr, "series")
    rows = [
        {"id": str(id_), "searchcount": count, "indexers": 3}
        for id_, count in [(1, 10), (2, 5), (3, 1), (4, 0), (9, 7)]
    ]
    items = [item(1, 50), item(2, 100), item(3, 0, [4]), item(4, 0)]

    assert migrate(rows, items, tags) == 1
    narr.create_tag.assert_called_once_with("narr-search-10-i3")
    narr._put.assert_called_once_with(
        "series/editor",
        "/api/v3",
        data={"seriesIds": [1], "tags": [5], "applyTags": "add"},
    )
