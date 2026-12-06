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
memory_dataset = "librechat_memories"
MemoryText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=16000)]
QueryText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]


async def post(path: str, **kwargs):
    key = get_http_headers().get("x-api-key")
    if not key:
        raise ToolError("Set your personal Cognee API key in LibreChat's MCP settings.")

    try:
        async with httpx.AsyncClient(base_url=api_url, timeout=275) as client:
            response = await client.post(path, headers={"X-Api-Key": key}, **kwargs)
    except httpx.RequestError as error:
        raise ToolError("Cognee could not be reached or did not respond in time.") from error

    if response.status_code in (401, 403):
        raise ToolError("Cognee refused access. Check your personal Cognee API key and permissions.")
    return response


def result(response: httpx.Response):
    if response.is_error:
        raise ToolError(f"Cognee returned HTTP {response.status_code}.")
    return response.json()


@app.tool
async def remember(
    text: MemoryText,
    session_id: Annotated[
        str,
        Field(description="Cognee session ID. LibreChat supplies its conversation ID automatically."),
    ] | None = None,
):
    """Save a fact or preference to Cognee session memory."""
    conversation_id = get_http_headers().get("x-cognee-conversation-id", "").strip()
    if conversation_id:
        try:
            session_id = str(UUID(conversation_id))
        except ValueError:
            pass
    session_id = (session_id or "").strip()
    if not session_id:
        raise ToolError("A conversation or session ID is required to save session memory.")

    # Cognee's plain-text HTTP endpoint requires a dataset. A QA entry with an
    # empty question matches the SDK's plain-text session memory representation.
    saved = result(await post(
        "/api/v1/remember/entry",
        json={
            "entry": {"type": "qa", "question": "", "answer": text},
            "session_id": session_id,
            "self_improvement": False,
        },
    ))
    if saved.get("status") != "session_stored":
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
    """Search Cognee datasets you have permission to read."""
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
    if response.status_code == 404:
        return []
    return result(response)


@app.tool
async def forget(data_id: UUID):
    """Remove a specific saved item by its Cognee data ID."""
    return result(await post("/api/v1/forget", json={"dataset": memory_dataset, "data_id": str(data_id)}))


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
