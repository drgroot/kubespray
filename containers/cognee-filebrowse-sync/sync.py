import hashlib
import json
import logging
import os
import re
import sys
from collections import defaultdict
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory
from uuid import UUID

import requests

from extract import extract, extraction_type


COMPLETED = {"PipelineRunCompleted", "PipelineRunAlreadyCompleted"}
UPDATED = {"incremental", "full_rebuild", "unchanged"}
SOURCE_KEY = "filebrowser_source"


class Api:
    def __init__(self, url, headers):
        self.url = url.rstrip("/")
        self.session = requests.Session()
        self.session.headers.update(headers)

    def request(self, method, endpoint, timeout=30, missing_ok=False, **kwargs):
        response = self.session.request(
            method, f"{self.url}/{endpoint}", timeout=(10, timeout), allow_redirects=False, **kwargs
        )
        if missing_ok and response.status_code == 404:
            response.close()
            return None
        if not 200 <= response.status_code < 300:
            response.close()
            raise ValueError(f"{method} {endpoint} returned HTTP {response.status_code}")
        return response

    def json(self, method, endpoint, **kwargs):
        with self.request(method, endpoint, **kwargs) as response:
            return response.json() if response.content else None


def directory_entries(listing, path):
    if not isinstance(listing, dict) or listing.get("type") != "directory":
        raise ValueError(f"Expected a FileBrowser directory at {path}")
    entries = {}
    for field in ("folders", "files"):
        children = listing.get(field, [])
        if not isinstance(children, list):
            raise ValueError(f"Invalid FileBrowser listing at {path}")
        for item in children:
            name = item.get("name")
            if (not isinstance(name, str) or not name or name in {".", ".."}
                    or any(char in name for char in "/\\\0") or name in entries):
                raise ValueError(f"Invalid FileBrowser directory entry at {path}")
            entries[name] = (field == "folders", item)
    return entries


def list_resource(browser, source, path, missing_ok=False):
    response = browser.request(
        "GET", "resources", params={"source": source, "path": str(path), "skipExtendedAttrs": "true"},
        missing_ok=missing_ok,
    )
    if response is None:
        return None
    with response:
        listing = response.json()
    if not isinstance(listing, dict) or listing.get("source") != source:
        raise ValueError(f"Invalid FileBrowser resource listing at {path}")
    return listing


def root_listing(browser, source, root):
    listing = list_resource(browser, source, root, missing_ok=True)
    if listing is not None:
        return listing

    # Confirm a missing root via an accessible ancestor before pruning its files.
    child = root
    for parent in root.parents:
        listing = list_resource(browser, source, parent, missing_ok=True)
        if listing is not None:
            entry = directory_entries(listing, parent).get(child.name)
            if entry is None or not entry[0]:
                return {"type": "directory"}
            break
        child = parent
    raise ValueError(f"Could not verify the missing FileBrowser directory {root}")


def inventory(browser, source, root, nodeset):
    pending = [(root, root_listing(browser, source, root))]
    files = {}
    while pending:
        directory, listing = pending.pop()
        if listing is None:
            listing = list_resource(browser, source, directory)
        for name, (is_dir, item) in directory_entries(listing, directory).items():
            path = directory / name
            if is_dir:
                pending.append((path, None))
                continue
            kind = extraction_type(path.suffix.lower(), item.get("type"))
            if kind:
                files[path] = (browser, kind, nodeset)
    return files


def managed_documents(cognee, dataset, source, roots):
    documents = {}
    limit = 100
    for offset in range(0, 1_000_001, limit):
        rows = cognee.json("GET", f"{dataset}/data", params={"limit": limit, "offset": offset})
        if not isinstance(rows, list):
            raise ValueError("Expected a page of Cognee documents")
        for row in rows:
            metadata = (row.get("externalMetadata") or {}).get(SOURCE_KEY)
            if not isinstance(metadata, dict) or metadata.get("source") != source:
                continue
            path = PurePosixPath(metadata["path"])
            if not any(path.is_relative_to(root) for root in roots):
                continue
            if ".." in path.parts or path in documents:
                raise ValueError(f"Invalid or duplicate FileBrowser source path in Cognee: {path}")
            documents[path] = row
        if len(rows) < limit:
            return documents
    raise ValueError("Cognee document listing exceeded the API pagination limit")


def document_content(browser, source, path, kind):
    extraction, extension = kind
    with TemporaryDirectory() as temp:
        local = Path(temp) / f"source{extension}"
        with browser.request(
            "GET", "resources/download", timeout=120, stream=True,
            params={"source": source, "file": str(path)},
        ) as response, local.open("wb") as output:
            if response.status_code != 200 or response.headers.get("Content-Range"):
                raise ValueError("FileBrowser did not return a complete file")
            # FileBrowser's listing size can represent allocated disk blocks.
            # The download's HTTP framing detects truncated response bodies.
            for chunk in response.iter_content(chunk_size=128 * 1024):
                output.write(chunk)
        content = extract(local, extraction)

    # Downloads at distinct paths must have distinct Cognee content hashes,
    # including identical files and documents with no readable text.
    identity = json.dumps({"source": source, "path": str(path)}, ensure_ascii=False)
    return f"FileBrowser: {identity}\n\n{content}".encode()


def upload_filename(source, path):
    identity = json.dumps([source, str(path)], ensure_ascii=False).encode()
    path_hash = hashlib.sha256(identity).hexdigest()
    # Keep the name flat for Cognee and retain uniqueness when the label is truncated.
    label = re.sub(r"[^A-Za-z0-9._-]+", "_", f"{source}/{str(path).lstrip('/')}")
    return f"{label[:170]}-{path_hash}.txt"


def sync_document(cognee, dataset_id, source, path, entry, existing):
    browser, kind, nodeset = entry
    content = document_content(browser, source, path, kind)
    digest = hashlib.md5(content, usedforsecurity=False).hexdigest()
    stored_nodeset = ((existing or {}).get("externalMetadata") or {}).get("node_set")
    nodeset_changed = bool(nodeset) and stored_nodeset != [nodeset]
    if existing and existing.get("contentHash") == digest and not nodeset_changed:
        return "unchanged", existing["id"]

    filename = upload_filename(source, path)
    files = {"data": (filename, content, "text/plain")}
    form = {"node_set": nodeset} if nodeset_changed else {}
    if existing:
        data_id = str(UUID(existing["id"]))
        result = cognee.json(
            "PATCH", "update", timeout=900, files=files, data=form,
            params={"dataset_id": dataset_id, "data_id": data_id},
        )
        if (result or {}).get("status") not in UPDATED:
            raise ValueError("Cognee did not confirm the update")
        return "updated", data_id

    metadata = {SOURCE_KEY: {"source": source, "path": str(path)}}
    result = cognee.json(
        "POST", "add", timeout=120, files=files,
        data={**form, "datasetId": dataset_id, "external_metadata": json.dumps([metadata])},
    )
    if (result or {}).get("status") not in COMPLETED or len(result.get("data_ids", [])) != 1:
        raise ValueError("Cognee did not confirm the addition")
    return "added", result["data_ids"][0]


def cognify_pending(cognee, dataset_id, document_ids):
    if not document_ids:
        return

    def pending():
        status = cognee.json("GET", f"datasets/{dataset_id}/processing-status")
        completed = {item["id"] for item in status["items"] if item["completed"]}
        return document_ids - completed

    if pending():
        result = cognee.json("POST", "cognify", timeout=1800, json={
            "dataset_ids": [dataset_id],
            "run_in_background": False,
        })
        if (result or {}).get(dataset_id, {}).get("status") not in COMPLETED or pending():
            raise ValueError("Cognee did not confirm indexing completion")


def sync_dataset(cognee, name, source, roots):
    # Scan every root in this dataset before applying changes, so a partial
    # inventory cannot be interpreted as a batch of deletions.
    current = {}
    for root, (browser, nodeset) in roots.items():
        current.update(inventory(browser, source, root, nodeset))

    dataset_id = str(UUID(cognee.json("POST", "datasets", json={"name": name})["id"]))
    dataset = f"datasets/{dataset_id}"
    existing = managed_documents(cognee, dataset, source, roots)
    stats = dict.fromkeys(("added", "updated", "unchanged", "removed", "failed"), 0)
    ids = set()
    for path, entry in sorted(current.items()):
        item = existing.get(path)
        try:
            action, data_id = sync_document(cognee, dataset_id, source, path, entry, item)
            stats[action] += 1
            ids.add(data_id)
        except Exception as error:
            logging.error("%s %s: %s", name, path, error)
            stats["failed"] += 1

    for path in sorted(existing.keys() - current.keys()):
        try:
            data_id = UUID(existing[path]["id"])
            receipt = cognee.json("DELETE", f"{dataset}/data/{data_id}", timeout=120)
            if receipt is not None and (
                receipt.get("status") not in {"success", "not_found"} or receipt.get("dataRemaining") is True
            ):
                raise ValueError("Cognee did not confirm the deletion")
            stats["removed"] += 1
        except (ValueError, OSError, requests.RequestException) as error:
            logging.error("%s %s: %s", name, path, error)
            stats["failed"] += 1

    cognify_pending(cognee, dataset_id, ids)
    logging.info("%s: %s", name, json.dumps(stats))
    return stats["failed"] == 0


def main():
    config = json.loads(Path("/config/paths.json").read_text())
    cognee = Api(os.environ["COGNEE_API_URL"], {"X-Api-Key": os.environ["COGNEE_API_KEY"]})
    source = os.environ["FILEBROWSER_SOURCE"]
    datasets = defaultdict(dict)
    for entry in config:
        name = entry["dataset"]
        raw_path = entry["path"]
        root = PurePosixPath("/" + raw_path.strip("/"))
        if not raw_path or ".." in root.parts or "\\" in raw_path or root in datasets[name]:
            raise ValueError(f"Invalid or duplicate FileBrowser root in {name}: {raw_path}")
        datasets[name][root] = entry

    failed = False
    for name, roots in datasets.items():
        try:
            configured_roots = {}
            for root, entry in roots.items():
                token = (Path("/credentials") / entry["tokenFile"]).read_text().strip()
                if not token:
                    raise ValueError(f"Empty FileBrowser token for {root}")
                browser = Api(os.environ["FILEBROWSER_API_URL"], {"Authorization": f"Bearer {token}"})
                configured_roots[root] = (browser, entry.get("nodeset"))
            if not sync_dataset(cognee, name, source, configured_roots):
                failed = True
        except Exception as error:
            logging.error("%s: %s", name, error)
            failed = True
    return int(failed)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    sys.exit(main())
