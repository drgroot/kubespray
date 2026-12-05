import json
import os
import sys
from urllib.error import URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


ACTIVE_STATUSES = {"DATASET_PROCESSING_INITIATED", "DATASET_PROCESSING_STARTED"}
SUCCESS_STATUSES = {"PipelineRunCompleted", "PipelineRunAlreadyCompleted"}


def request(path, payload=None):
    base_url = os.environ["COGNEE_BASE_URL"].rstrip("/")
    headers = {"X-Api-Key": os.environ["COGNEE_API_KEY"]}
    body = None
    if payload is not None:
        headers["Content-Type"] = "application/json"
        body = json.dumps(payload).encode()
    api_request = Request(f"{base_url}/api/v1/{path}", data=body, headers=headers)
    with urlopen(api_request, timeout=1800 if payload is not None else 30) as response:
        return json.load(response)


def rebuild_pending_datasets():
    user_id = request("users/me")["id"]
    failed = False
    for dataset in request("datasets"):
        if dataset["ownerId"] != user_id:
            continue

        dataset_id = dataset["id"]
        name = dataset["name"]
        query = urlencode({
            "dataset": dataset_id,
            "pipeline": ["code_graph_pipeline", "indexing_pipeline", "cognify_pipeline"],
        }, doseq=True)
        try:
            statuses = request(f"datasets/status?{query}").get(dataset_id, {})
            if "code_graph_pipeline" not in statuses or ACTIVE_STATUSES.intersection(statuses.values()):
                continue

            # Cognee clears item-level completion stamps when a code rebuild is deferred.
            pending = request(f"datasets/{dataset_id}/processing-status")["pending"]
            if pending == 0:
                continue

            print(f"Rebuilding {name} ({dataset_id}), {pending} pending items")
            runs = request("cognify", {"dataset_ids": [dataset_id], "run_in_background": False})
            if runs.get(dataset_id, {}).get("status") not in SUCCESS_STATUSES:
                raise RuntimeError("Cognee did not confirm a completed rebuild")

            remaining = request(f"datasets/{dataset_id}/processing-status")["pending"]
            print(f"Completed {name} ({dataset_id}), {remaining} items pending")
        except (URLError, TimeoutError, ValueError, KeyError, RuntimeError) as error:
            print(f"Rebuild check failed for {name} ({dataset_id}): {error}", file=sys.stderr)
            failed = True

    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(rebuild_pending_datasets())
