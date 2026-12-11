import json
import os
from typing import Annotated
from uuid import UUID

import httpx
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.server.dependencies import get_http_headers
from pydantic import Field, StringConstraints
from starlette.responses import PlainTextResponse

app = FastMCP(
    "Cognee",
    instructions=(
        "Save information to the current session with remember and "
        "search your accessible Cognee datasets with recall."
    ),
)
api_url = os.environ["COGNEE_BASE_URL"]
MemoryText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=16000)]
QueryText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]


def load_accounts() -> dict[str, tuple[str, str]]:
    accounts = {}
    for name, value in os.environ.items():
        if not name.startswith("COGNEE_") or not name.endswith("_EMAIL"):
            continue
        email = value.strip().lower()
        token = os.environ.get(f"{name.removesuffix('_EMAIL')}_TOKEN", "").strip()
        if not email or not token:
            continue
        if email in accounts:
            raise ValueError("Multiple Cognee credentials are configured for the same email.")
        username = name.removeprefix("COGNEE_").removesuffix("_EMAIL").lower()
        accounts[email] = (username, token)
    return accounts


accounts = load_accounts()


async def post(path: str, **kwargs):
    email = get_http_headers().get("x-librechat-user-email", "").strip().lower()
    if not email:
        raise ToolError("LibreChat did not provide an email for Cognee Memory.")
    account = accounts.get(email)
    if not account:
        raise ToolError("Cognee Memory has no account credential configured for your LibreChat email.")
    _, key = account

    try:
        async with httpx.AsyncClient(base_url=api_url, timeout=275) as client:
            response = await client.post(path, headers={"X-Api-Key": key}, **kwargs)
    except httpx.RequestError as error:
        raise ToolError("Cognee could not be reached or did not respond in time.") from error

    if response.status_code in (401, 403):
        raise ToolError("Cognee refused access for your account. Ask an administrator to check your credential and permissions.")
    return response


def result(response: httpx.Response):
    if response.is_error:
        raise ToolError(f"Cognee returned HTTP {response.status_code}.")
    return response.json()


def source_email(hit: dict) -> str | None:
    # The LibreChat session importer tags personal memories with the account's
    # profile name, which is its email on this deployment. Other tags are topics.
    raw = hit.get("raw")
    metadata = raw.get("external_metadata") if isinstance(raw, dict) else None
    if isinstance(metadata, str):
        try:
            metadata = json.loads(metadata)
        except ValueError:
            return None
    tags = metadata.get("node_set") if isinstance(metadata, dict) else None
    if not isinstance(tags, list):
        return None

    tagged_accounts = {tag.strip().lower() for tag in tags if isinstance(tag, str)} & accounts.keys()
    return tagged_accounts.pop() if len(tagged_accounts) == 1 else None


@app.tool
async def remember(
    text: MemoryText,
    session_id: Annotated[
        str,
        Field(description="LibreChat conversation ID. LibreChat supplies it automatically."),
    ] | None = None,
):
    """Save a fact or preference to Cognee session memory."""
    conversation_id = get_http_headers().get("x-cognee-conversation-id", "").strip()
    if conversation_id:
        try:
            conversation_id = str(UUID(conversation_id))
        except ValueError:
            conversation_id = ""
    conversation_id = conversation_id or (session_id or "").strip()
    if not conversation_id:
        raise ToolError("A conversation ID is required to save session memory.")

    saved = result(await post("/api/v1/remember/entry", json={
        "entry": {"type": "qa", "question": "", "answer": text, "context": "LibreChat manual remember"},
        "session_id": f"{conversation_id.removesuffix('-manual')}-manual",
        "self_improvement": False,
    }))
    if saved.get("status") != "session_stored" or not saved.get("entry_id"):
        raise ToolError("Cognee did not confirm that the session memory was saved.")
    return saved


@app.tool
async def recall(
    query: QueryText,
    limit: Annotated[int, Field(ge=1, le=25)] = 5,
    search_code: Annotated[bool, Field(description="Search indexed code graphs for repository questions.")] = False,
    dataset: Annotated[
        str,
        StringConstraints(strip_whitespace=True, min_length=1),
        Field(description="Dataset name or UUID. Use a UUID for shared datasets. Omit to search all readable datasets."),
    ] | None = None,
):
    """Search readable memories. Use signed_in_username as the reader and source_username to identify whose account supplied each result."""
    if search_code:
        payload = {
            "query": query,
            "topK": limit,
            "scope": "code",
            "codeQuery": {"operation": "ask", "question": query},
        }
    else:
        payload = {"query": query, "topK": limit, "searchType": "CHUNKS"}
    if dataset is not None:
        try:
            dataset_id = UUID(dataset)
        except ValueError:
            payload["datasets"] = [dataset]
        else:
            payload["datasetIds"] = [str(dataset_id)]
    response = await post("/api/v1/recall", json=payload)
    hits = [] if response.status_code == 404 else result(response)
    if search_code:
        return hits
    headers = get_http_headers()
    email = headers.get("x-librechat-user-email", "").strip().lower()
    username = headers.get("x-librechat-user-username", "").strip()
    results = []
    for hit in hits:
        owner_email = source_email(hit)
        source_username, account = None, "unknown"
        if owner_email:
            source_username = accounts[owner_email][0]
            account = "signed_in_account" if owner_email == email else "another_account"
        results.append({
            **{key: value for key, value in hit.items() if key not in {"raw", "system_prompt"}},
            "source_username": source_username,
            "personal_memory_account": account,
        })
    return {
        "signed_in_username": username if username != "{{LIBRECHAT_USER_USERNAME}}" and username else None,
        "results": results,
    }


@app.custom_route("/health", methods=["GET"])
async def health(request):
    return PlainTextResponse("ok")


if __name__ == "__main__":
    app.run(
        transport="http",
        host="0.0.0.0",
        port=8000,
        stateless_http=True,
        host_origin_protection=True,
        allowed_hosts=[os.environ["MCP_HOST"], f'{os.environ["MCP_HOST"]}:*'],
    )
