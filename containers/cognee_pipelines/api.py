import logging
import os

import requests


COMPLETED = {"PipelineRunCompleted", "PipelineRunAlreadyCompleted"}
DECISION_MODEL = "clef-flash"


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
        response = self.request(method, endpoint, **kwargs)
        if response is None:
            return None
        with response:
            return response.json() if response.content else None


def choose_topic(decisions, state, question, instructions, criteria):
    answer = decisions.json("POST", "systemone", timeout=90, json={
        "model": DECISION_MODEL,
        "state": state,
        "questions": {question: {
            "type": "choice",
            "instructions": instructions,
            "criteria": criteria,
        }},
    })
    choice = answer["answers"][question]["choice"]
    if choice not in criteria:
        raise ValueError(f"{DECISION_MODEL} returned an unknown {question} choice")
    return choice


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


def run_for_accounts(process):
    account_prefixes = sorted({
        name.rsplit("_", 1)[0]
        for name in os.environ
        if name.startswith("COGNEE_") and name.endswith(("_EMAIL", "_TOKEN"))
    })
    if not account_prefixes:
        logging.error("No Cognee accounts are configured.")
        return 1

    api_url = os.environ["COGNEE_API_URL"]
    seen_emails = set()
    failed = False
    for prefix in account_prefixes:
        account = prefix.removeprefix("COGNEE_")
        email = os.environ.get(f"{prefix}_EMAIL", "").strip().lower()
        token = os.environ.get(f"{prefix}_TOKEN", "").strip()
        if not email or not token or email in seen_emails:
            logging.error("Missing or duplicate Cognee account configuration for %s", account)
            failed = True
            continue

        cognee = Api(api_url, {"X-Api-Key": token})
        try:
            with cognee.session:
                user = cognee.json("GET", "users/me")
                if (
                    not isinstance(user, dict)
                    or str(user.get("email", "")).strip().lower() != email
                    or not user.get("id")
                ):
                    raise ValueError("Cognee API key does not match the configured account")
                seen_emails.add(email)
                logging.info("Processing Cognee account %s", account)
                failed |= bool(process(cognee, user))
        except requests.RequestException as error:
            logging.error("Cognee account %s: request failed (%s)", account, type(error).__name__)
            failed = True
        except (KeyError, ValueError) as error:
            logging.error("Cognee account %s: %s", account, error)
            failed = True

    return int(failed)
