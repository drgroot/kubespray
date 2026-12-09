import json
import logging
import os
import sys
from datetime import UTC, datetime, timedelta
from urllib.parse import quote

from pymongo import MongoClient
from pymongo.errors import PyMongoError
from redis import Redis
from redis.exceptions import RedisError
from requests import RequestException

from api import Api, run_for_accounts


MESSAGE_MARKER = "LibreChat messageId: "
STAGED_NOTE = "LibreChat manual remember"
COPIED_NOTE_PREFIX = "LibreChat manual remember: "
MESSAGE_FIELDS = {"messageId": 1, "sender": 1, "text": 1, "content": 1, "createdAt": 1}
DATASET_TOPICS = {
    "servc": "Serv-C business, Modlin, MMM, or Serv-C Gitea repositories",
    "home": "Kubespray, homelab, Sonarr, Radarr, Plex, SABnzbd, movies, TV shows, home finances in Sure, "
            "or personal life including family, preferences, emotions, and personal thoughts",
    "islam": "Islamic knowledge, hadith, Quran, or tafsirs",
    "other": "Anything outside the other topics",
}


def message_text(message):
    text = (message.get("text") or "").strip()
    if text:
        return text
    return "\n".join(
        part["text"].strip()
        for part in message.get("content") or []
        if isinstance(part, dict) and part.get("type") == "text"
        and isinstance(part.get("text"), str) and part["text"].strip()
    )


def pending_filter(messages, conversation, entries):
    has_checkpoint = False
    for entry in reversed(entries):
        context = entry.get("context") or ""
        if context.startswith(MESSAGE_MARKER):
            has_checkpoint = True
            message_id = context.removeprefix(MESSAGE_MARKER)
            anchor = messages.find_one({**conversation, "messageId": message_id}, {"createdAt": 1})
            if anchor is not None:
                return {**conversation, "$or": [
                    {"createdAt": {"$gt": anchor["createdAt"]}},
                    {"createdAt": anchor["createdAt"], "_id": {"$gt": anchor["_id"]}},
                ]}
    if has_checkpoint:
        raise ValueError("No recent import checkpoint still exists in LibreChat")
    return conversation


def choose_topic(decisions, state, question, instructions, criteria):
    answer = decisions.json("POST", "systemone", timeout=90, json={
        "model": "openjev-4b",
        "state": state,
        "questions": {question: {
            "type": "choice",
            "instructions": instructions,
            "criteria": criteria,
        }},
    })
    choice = answer["answers"][question]["choice"]
    if choice not in criteria:
        raise ValueError(f"OpenJev returned an unknown {question} choice")
    return choice


def classify_dataset(decisions, cognee, messages, conversation, user_label):
    recent = list(messages.find({**conversation, "sender": "User"}, MESSAGE_FIELDS)
                  .sort([("createdAt", -1), ("_id", -1)]).limit(6))
    state = "\n".join(message_text(message)[:400] for message in reversed(recent)).strip()
    if not state:
        return None, None

    choice = choose_topic(decisions, state, "dataset",
                          "Choose the primary topic of the conversation. Use other if none fits.", DATASET_TOPICS)
    if choice == "other":
        return None, None
    label = None
    if choice == "home":
        scope = choose_topic(decisions, state, "home_scope", "Choose the scope of this home conversation.", {
            "generic": "General household, homelab, media, or finance topics without personal details about the user.",
            "personal": "Details about the user's own life, such as family, relationships, preferences, "
                        "feelings, or personal reflections.",
        })
        if scope == "personal":
            label = user_label
    matches = [dataset["id"] for dataset in cognee.json("GET", "datasets") if dataset["name"] == choice]
    if len(matches) != 1:
        raise ValueError(f"The selected Cognee dataset {choice!r} is missing or ambiguous")
    return matches[0], label


def cached_entries(cache, owner_id, session_id):
    # The HTTP session response includes only the last 20 entries.
    return [json.loads(raw) for raw in cache.lrange(f"agent_sessions:{owner_id}:{session_id}", 0, -1)]


def store_entry(cognee, lock, session_id, entry, dataset_id=None):
    lock.reacquire()
    payload = {"entry": entry, "session_id": session_id, "self_improvement": False}
    if dataset_id is not None:
        payload["dataset_id"] = dataset_id
    result = cognee.json("POST", "remember/entry", timeout=120, json=payload)
    if not result or result.get("status") != "session_stored" or not result.get("entry_id"):
        raise ValueError("Cognee did not confirm the session entry")


def copy_staged_notes(cognee, cache, lock, owner_id, conversation_id, entries):
    staging_id = f"{conversation_id}-manual"
    staged = cached_entries(cache, owner_id, staging_id)
    saved_contexts = {entry.get("context") for entry in entries}
    copied = 0
    for note in staged:
        if note.get("context") != STAGED_NOTE:
            continue
        context = f"{COPIED_NOTE_PREFIX}{note['qa_id']}"
        if context in saved_contexts:
            continue
        entry = {"type": "qa", "question": "", "answer": note["answer"], "context": context, "time": note["time"]}
        store_entry(cognee, lock, conversation_id, entry)
        saved_contexts.add(context)
        copied += 1
    return copied


def sync_conversation(cognee, decisions, cache, owner_id, messages, librechat_user_id, conversation_id, user_label):
    conversation = {"user": librechat_user_id, "conversationId": conversation_id}
    if messages.count_documents({**conversation, "sender": "User"}, limit=2) < 2:
        return 0, 0

    lock_key = f"cognee-librechat-sync:{owner_id}:{conversation_id}"
    with cache.lock(lock_key, timeout=300, blocking_timeout=10) as lock:
        return sync_locked_conversation(cognee, decisions, cache, lock, owner_id, messages, conversation, user_label)


def sync_locked_conversation(cognee, decisions, cache, lock, owner_id, messages, conversation, user_label):
    conversation_id = conversation["conversationId"]
    session = cognee.json("GET", f"sessions/{quote(conversation_id, safe='')}", missing_ok=True)
    if session is not None and session["user_id"] != owner_id:
        raise ValueError("Cognee returned a session belonging to another user")

    bound = bool(session and session.get("dataset_id"))
    entries = cached_entries(cache, owner_id, conversation_id)
    query = pending_filter(messages, conversation, entries)
    imported = 0
    with messages.find(query, MESSAGE_FIELDS).sort([("createdAt", 1), ("_id", 1)]) as pending:
        for message in pending:
            text = message_text(message)
            if not text:
                continue
            is_user = message.get("sender") == "User"
            entry = {
                "type": "qa",
                "question": text if is_user else "",
                "answer": "" if is_user else text,
                "context": f"{MESSAGE_MARKER}{message['messageId']}",
                "time": message["createdAt"].isoformat(),
            }
            dataset_id = None
            if not bound:
                dataset_id, label = classify_dataset(decisions, cognee, messages, conversation, user_label)
                if label:
                    # Cognee pins the node set for subsequent entries in this session.
                    entry["node_set"] = [label]
            store_entry(cognee, lock, conversation_id, entry, dataset_id)
            bound = True
            imported += 1
    copied = copy_staged_notes(cognee, cache, lock, owner_id, conversation_id, entries) if bound else 0
    return imported, copied


def sync_sessions(cognee, decisions, cache, database, owner_id, librechat_user_id, cutoff, user_label):
    conversations = database.conversations.find(
        {"user": librechat_user_id, "updatedAt": {"$gte": cutoff}}, {"conversationId": 1},
    )
    scanned = imported = copied = failed = 0
    with conversations:
        for conversation in conversations:
            scanned += 1
            conversation_id = conversation["conversationId"]
            try:
                count, notes = sync_conversation(
                    cognee, decisions, cache, owner_id, database.messages, librechat_user_id, conversation_id, user_label,
                )
                imported += count
                copied += notes
            except (KeyError, ValueError, PyMongoError, RedisError, RequestException) as error:
                logging.error("Session %s: %s", conversation_id, error)
                failed += 1
    logging.info("LibreChat sessions scanned=%d messages imported=%d notes copied=%d failed sessions=%d",
                 scanned, imported, copied, failed)
    return int(failed > 0)


def main():
    decisions = Api(os.environ["LITELLM_URL"], {"Authorization": f"Bearer {os.environ['LITELLM_API_KEY']}"})
    with (
        decisions.session,
        MongoClient(os.environ["LIBRECHAT_MONGO_URI"], tz_aware=True, timeoutMS=30_000) as mongo,
        Redis(host=os.environ["COGNEE_REDIS_HOST"], password=os.environ["COGNEE_REDIS_PASSWORD"], socket_timeout=5) as cache,
    ):
        database = mongo.get_default_database()
        cutoff = datetime.now(UTC) - timedelta(days=7)

        def sync_account(cognee, user):
            try:
                email = user["email"].strip().lower()
                with database.users.find({"email": email}, {"_id": 1, "name": 1}).limit(2) as matches:
                    users = list(matches)
                if not users:
                    logging.info("No LibreChat account matches the configured Cognee email. Skipping session sync.")
                    return 0
                if len(users) != 1:
                    raise ValueError("Multiple LibreChat accounts match the configured Cognee email")
                account = users[0]
                user_label = (account.get("name") or "").strip() or email
                return sync_sessions(cognee, decisions, cache, database, user["id"], str(account["_id"]), cutoff,
                                     user_label)
            except (PyMongoError, RedisError) as error:
                logging.error("LibreChat session sync failed (%s)", type(error).__name__)
                return 1

        return run_for_accounts(sync_account)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    sys.exit(main())
