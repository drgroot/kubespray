import logging
import os
import sys
from datetime import UTC, datetime, timedelta
from urllib.parse import quote

from pymongo import MongoClient
from pymongo.errors import PyMongoError
from requests import RequestException

from api import Api


MESSAGE_MARKER = "LibreChat messageId: "
MESSAGE_FIELDS = {"messageId": 1, "sender": 1, "text": 1, "content": 1, "createdAt": 1}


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


def pending_filter(messages, conversation, session):
    has_checkpoint = False
    for entry in reversed(session["qas"] if session else []):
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


def sync_conversation(cognee, owner_id, messages, librechat_user_id, conversation_id):
    conversation = {"user": librechat_user_id, "conversationId": conversation_id}
    if messages.find_one({**conversation, "sender": "User"}, {"_id": 1}) is None:
        return 0

    session = cognee.json("GET", f"sessions/{quote(conversation_id, safe='')}", missing_ok=True)
    if session is not None and session["user_id"] != owner_id:
        raise ValueError("Cognee returned a session belonging to another user")

    query = pending_filter(messages, conversation, session)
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
            result = cognee.json("POST", "remember/entry", timeout=120, json={
                "entry": entry,
                "session_id": conversation_id,
                "self_improvement": False,
            })
            if not result or result.get("status") != "session_stored" or not result.get("entry_id"):
                raise ValueError("Cognee did not confirm the session entry")
            imported += 1
    return imported


def sync_sessions(cognee, database, librechat_user_id, cutoff):
    owner_id = cognee.json("GET", "users/me")["id"]
    conversations = database.conversations.find(
        {"user": librechat_user_id, "updatedAt": {"$gte": cutoff}}, {"conversationId": 1},
    )
    scanned = imported = failed = 0
    with conversations:
        for conversation in conversations:
            scanned += 1
            conversation_id = conversation["conversationId"]
            try:
                imported += sync_conversation(cognee, owner_id, database.messages, librechat_user_id, conversation_id)
            except (KeyError, ValueError, PyMongoError, RequestException) as error:
                logging.error("Session %s: %s", conversation_id, error)
                failed += 1
    logging.info("LibreChat sessions scanned=%d messages imported=%d failed sessions=%d", scanned, imported, failed)
    return int(failed > 0)


def main():
    user_id = os.environ["LIBRECHAT_USER_ID"].strip()
    api_key = os.environ["COGNEE_API_KEY"].strip()
    if not user_id or not api_key:
        raise ValueError("A LibreChat user ID and the matching Cognee API key are required")
    cognee = Api(os.environ["COGNEE_API_URL"], {"X-Api-Key": api_key})
    with MongoClient(os.environ["LIBRECHAT_MONGO_URI"], tz_aware=True, timeoutMS=30_000) as mongo:
        cutoff = datetime.now(UTC) - timedelta(days=7)
        return sync_sessions(cognee, mongo.get_default_database(), user_id, cutoff)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    sys.exit(main())
