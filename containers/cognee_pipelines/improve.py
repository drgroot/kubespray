import logging
import os
import sys
from collections import defaultdict
from datetime import UTC, datetime

from requests import RequestException

from api import Api


def list_sessions(cognee):
    offset = 0
    while True:
        page = cognee.json("GET", "sessions", params={
            "range": "all", "limit": 500, "offset": offset, "order_by": "started_at", "descending": "false",
        })
        sessions = page["sessions"]
        yield from sessions
        if not page["has_more"]:
            return
        if not sessions:
            raise ValueError("Cognee returned an empty page with more sessions to list")
        offset += len(sessions)


def needs_improve(cognee, owner_id, dataset_id, session_id, last_activity):
    if not last_activity:
        return True

    activity_at = datetime.fromisoformat(last_activity).astimezone(UTC)
    limit = 50
    offset = 0
    while True:
        rows = cognee.json("GET", "activity/pipeline-runs", params={
            "dataset_id": dataset_id, "session_id": session_id, "limit": limit, "offset": offset,
        })
        for row in rows:
            if (
                row["kind"] == "operation"
                and row["operation_name"] == "improve"
                and row["user_id"] == owner_id
            ):
                if row["outcome"] != "succeeded" or not row["started_at"] or not row["ended_at"]:
                    return True
                # Compare against the start so activity during a run stays eligible.
                return activity_at >= datetime.fromisoformat(row["started_at"]).astimezone(UTC)
        if len(rows) < limit:
            return True
        offset += len(rows)


def improve_sessions(cognee):
    owner_id = cognee.json("GET", "users/me")["id"]
    datasets = {
        dataset["id"]: dataset["name"]
        for dataset in cognee.json("GET", "datasets")
        if dataset["name"] != "main_dataset"
    }
    grouped = defaultdict(dict)
    for session in list_sessions(cognee):
        dataset_id = session.get("dataset_id")
        # The session listing also includes other users' sessions on shared
        # datasets. Improve reads session memory under the caller's identity.
        if session["user_id"] == owner_id and dataset_id in datasets:
            grouped[dataset_id][session["session_id"]] = session.get("last_activity_at")

    failed = skipped = submitted = 0
    for dataset_id, sessions in grouped.items():
        name = datasets[dataset_id]
        try:
            session_ids = sorted(
                session_id for session_id, last_activity in sessions.items()
                if needs_improve(cognee, owner_id, dataset_id, session_id, last_activity)
            )
            skipped += len(sessions) - len(session_ids)
            if not session_ids:
                continue

            submitted += len(session_ids)
            result = cognee.json("POST", "improve", timeout=1800, json={
                "dataset_id": dataset_id,
                "session_ids": session_ids,
                "run_in_background": False,
            })
            status = (result or {}).get("status")
            if status not in {"completed", "skipped"}:
                stages = [stage["stage"] for stage in (result or {}).get("stages", []) if stage["status"] == "errored"]
                raise ValueError(f"Cognee reported {status or 'no status'} (failed stages: {', '.join(stages) or 'unknown'})")
            logging.info("Improve %s: %s for %d sessions", name, status, len(session_ids))
        except (KeyError, RequestException, ValueError) as error:
            logging.error("Improve %s: %s", name, error)
            failed += 1

    logging.info("Improve considered %d datasets and %d sessions, submitted=%d unchanged=%d failed datasets=%d",
                 len(grouped), sum(map(len, grouped.values())), submitted, skipped, failed)
    return int(failed > 0)


def main():
    cognee = Api(os.environ["COGNEE_API_URL"], {"X-Api-Key": os.environ["COGNEE_API_KEY"]})
    return improve_sessions(cognee)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    sys.exit(main())
