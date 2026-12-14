import asyncio
import base64
import json
import logging
import math
import os
import re
import time
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path
from typing import Annotated, Literal

import httpx
from mcp import ClientSession, StdioServerParameters, types
from mcp.client.stdio import stdio_client
from mcp.server.lowlevel import Server
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from mcp.server.transport_security import TransportSecuritySettings
from mcp.shared.exceptions import McpError
from pydantic import BaseModel, Field, StringConstraints, ValidationError
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import PlainTextResponse
from starlette.routing import Route

from kubernetes_tools import call_kubernetes_tool, kubernetes_tools

logger = logging.getLogger(__name__)
secrets = Path(os.environ.get("MCP_SECRET_DIR", "/var/run/mcp-secrets"))
timeout = timedelta(seconds=50)
image_timeout = 300
max_image_bytes = 10 * 1024 * 1024
duration_pattern = re.compile(
    r"\s*(\d+(?:\.\d+)?)\s*"
    r"(seconds?|secs?|s|minutes?|mins?|m|hours?|hrs?|h|days?|d|weeks?|w)\s*",
    re.IGNORECASE,
)
unit_seconds = {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}


def read_secret(name: str) -> str:
    value = (secrets / name).read_text().strip()
    if not value:
        raise ValueError(f"Empty credential: {name}")
    return value


@asynccontextmanager
async def gitea_transport():
    server = StdioServerParameters(
        command="gitea-mcp",
        args=["-t", "stdio", "-H", os.environ["GITEA_URL"]],
        env={"GITEA_ACCESS_TOKEN": read_secret("gitea-token"), "HOME": "/tmp"},
    )
    with open(os.devnull, "w") as errlog:
        async with stdio_client(server, errlog=errlog) as streams:
            yield streams


@asynccontextmanager
async def gitea_session():
    try:
        async with asyncio.timeout(timeout.total_seconds()):
            async with gitea_transport() as (read, write):
                async with ClientSession(read, write, read_timeout_seconds=timeout) as session:
                    await session.initialize()
                    yield session
    except Exception as error:
        logger.warning("Gitea MCP request failed (%s)", type(error).__name__)
        raise McpError(
            types.ErrorData(code=-32000, message="gitea MCP request failed")
        ) from None


async def list_gitea_tools() -> list[types.Tool]:
    tools = []
    async with gitea_session() as session:
        cursor = None
        while True:
            page = await session.list_tools(cursor)
            tools.extend(
                tool.model_copy(update={"name": f"gitea_{tool.name}"})
                for tool in page.tools
            )
            cursor = page.nextCursor
            if cursor is None:
                return tools


class PrometheusQuery(BaseModel, extra="forbid"):
    query: str = Field(min_length=1, description="PromQL expression, such as up.")
    duration: str | None = Field(
        default=None,
        description="Lookback ending now, such as 30min, 3hrs, or 1day. Omit for an instant query.",
    )


class WorkloadList(BaseModel, extra="forbid"):
    namespace: str | None = Field(
        default=None,
        max_length=63,
        pattern=r"^[a-z0-9](?:[-a-z0-9]*[a-z0-9])?$",
        description="Exact Kubernetes namespace. Omit to list across all namespaces.",
    )


class ImageGeneration(BaseModel, extra="forbid"):
    prompt: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)] = Field(
        description="Describe the image to generate."
    )
    title: str = Field(default="", description="Optional image title. Ignored during generation.")
    model: Literal["gpt", "flux-int4", "flux-fp8"] = Field(
        default="gpt",
        description=(
            "Use GPT by default. For local FLUX.2 Klein 9B, use flux-int4 for 4-bit "
            "or flux-fp8 for 8-bit."
        ),
    )


read_only_annotations = types.ToolAnnotations(
    readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False
)

prometheus_tool = types.Tool(
    name="query_prometheus",
    description="Run a read-only PromQL instant or range query against cluster metrics.",
    inputSchema=PrometheusQuery.model_json_schema(),
    annotations=read_only_annotations,
)

workloads_tool = types.Tool(
    name="list_workloads",
    description=(
        "List Kubernetes workload names, types, and namespaces from current Prometheus "
        "pod-owner metrics. Workloads without recorded pods may be absent."
    ),
    inputSchema=WorkloadList.model_json_schema(),
    annotations=read_only_annotations,
)

image_tool = types.Tool(
    name="generate_image",
    description="Generate a new image from a text prompt and display it in the chat.",
    inputSchema=ImageGeneration.model_json_schema(),
    annotations=types.ToolAnnotations(
        readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=True
    ),
)


def prometheus_result(result: dict | str) -> types.CallToolResult:
    if isinstance(result, str):
        return tool_error(result)
    return types.CallToolResult(
        content=[types.TextContent(type="text", text=json.dumps(result))],
        structuredContent=result,
    )


def tool_error(message: str) -> types.CallToolResult:
    return types.CallToolResult(
        isError=True, content=[types.TextContent(type="text", text=message)]
    )


async def generate_image(arguments: dict | None) -> types.CallToolResult:
    try:
        args = ImageGeneration.model_validate(arguments or {})
    except ValidationError as error:
        if any(issue["loc"] == ("model",) for issue in error.errors()):
            return tool_error("Choose gpt, flux-int4, or flux-fp8 as the image model.")
        return tool_error("Provide a nonempty prompt describing the image to generate.")

    base_url = os.environ.get("LITELLM_IMAGE_URL", "").strip().rstrip("/")
    model = os.environ.get("LITELLM_IMAGE_MODEL", "").strip() if args.model == "gpt" else args.model
    if not base_url or not model:
        return tool_error("Image generation is not configured.")
    try:
        api_key = read_secret("litellm-image-key")
    except (OSError, ValueError):
        return tool_error("The image generation credential is unavailable.")

    try:
        async with asyncio.timeout(image_timeout):
            async with httpx.AsyncClient(
                trust_env=False, timeout=httpx.Timeout(image_timeout, connect=5)
            ) as client:
                response = await client.post(
                    f"{base_url}/images/generations",
                    headers={"Authorization": f"Bearer {api_key}"},
                    json={"model": model, "prompt": args.prompt, "n": 1},
                )
        response.raise_for_status()
    except (TimeoutError, httpx.TimeoutException):
        return tool_error("Image generation timed out.")
    except httpx.HTTPStatusError as error:
        return tool_error(f"LiteLLM rejected image generation (HTTP {error.response.status_code}).")
    except (httpx.HTTPError, httpx.InvalidURL):
        return tool_error("The LiteLLM image generation endpoint is unavailable.")

    try:
        data = response.json()["data"][0]["b64_json"]
        if not isinstance(data, str) or not data:
            raise ValueError("Missing image data")
        if len(data) > 4 * ((max_image_bytes + 2) // 3):
            return tool_error("The generated image exceeds 10 MiB.")
        image = base64.b64decode(data, validate=True)
    except (ValueError, KeyError, IndexError, TypeError):
        return tool_error("LiteLLM returned an invalid image response.")

    if len(image) > max_image_bytes:
        return tool_error("The generated image exceeds 10 MiB.")
    if image.startswith(b"\x89PNG\r\n\x1a\n"):
        mime_type = "image/png"
    elif image.startswith(b"\xff\xd8\xff"):
        mime_type = "image/jpeg"
    elif image.startswith(b"RIFF") and image[8:12] == b"WEBP":
        mime_type = "image/webp"
    else:
        return tool_error("LiteLLM returned an unsupported image format.")

    # LibreChat stringifies MCP ImageContent for custom providers. A ui:// HTML
    # resource keeps the bytes in the display attachment and out of model context.
    html = (
        '<!doctype html><style>body{margin:0}img{display:block;max-width:100%;height:auto}</style>'
        f'<img alt="Generated image" src="data:{mime_type};base64,{data}">'
    )
    return types.CallToolResult(content=[
        types.TextContent(type="text", text="Image generated. Display it using the UI resource marker."),
        types.EmbeddedResource(
            type="resource",
            resource=types.TextResourceContents(
                uri="ui://mcp-gateway/generated-image", mimeType="text/html", text=html
            ),
        ),
    ])


async def query_prometheus(arguments: dict | None) -> types.CallToolResult:
    try:
        args = PrometheusQuery.model_validate(arguments or {})
    except ValidationError:
        return tool_error(
            "Provide a PromQL query and, optionally, a duration such as 30min."
        )
    if not args.query.strip():
        return tool_error("The PromQL query must not be empty.")

    end = time.time()
    endpoint = "query"
    params: dict[str, str | float | int] = {"query": args.query, "timeout": "25s"}
    if args.duration is None:
        params["time"] = end
    else:
        match = duration_pattern.fullmatch(args.duration)
        if not match:
            return tool_error(
                "Use a positive duration such as 30min, 3hrs, or 1day."
            )
        seconds = float(match[1]) * unit_seconds[match[2][0].lower()]
        if not math.isfinite(seconds) or seconds <= 0:
            return tool_error("The duration must be positive and finite.")
        endpoint = "query_range"
        params.update(start=end - seconds, end=end, step=max(60, math.ceil(seconds / 1000)))

    return prometheus_result(await fetch_prometheus(endpoint, params))


async def list_workloads(arguments: dict | None) -> types.CallToolResult:
    try:
        args = WorkloadList.model_validate(arguments or {})
    except ValidationError:
        return tool_error("Provide a valid Kubernetes namespace or omit it to list all.")

    namespace_matcher = (
        f"namespace={json.dumps(args.namespace)}"
        if args.namespace is not None
        else 'namespace!=""'
    )
    query = (
        "group by (namespace, workload, workload_type) ("
        "namespace_workload_pod:kube_pod_owner:relabel"
        f'{{{namespace_matcher}, workload!=""}})'
    )
    data = await fetch_prometheus(
        "query", {"query": query, "time": time.time(), "timeout": "25s"}
    )
    if isinstance(data, str):
        return tool_error(data)

    series = data.get("result")
    if data.get("resultType") != "vector" or not isinstance(series, list):
        return tool_error("Prometheus returned an unexpected workload result.")

    labels = ("namespace", "workload", "workload_type")
    workloads = set()
    for sample in series:
        metric = sample.get("metric") if isinstance(sample, dict) else None
        if not isinstance(metric, dict):
            return tool_error("Prometheus returned an unexpected workload result.")
        values = tuple(metric.get(label) for label in labels)
        if not all(isinstance(value, str) and value for value in values):
            return tool_error("Prometheus returned a workload with missing labels.")
        workloads.add(values)

    result = {"workloads": [dict(zip(labels, values)) for values in sorted(workloads)]}
    for key in ("warnings", "infos"):
        if key in data:
            result[key] = data[key]
    return prometheus_result(result)


async def fetch_prometheus(
    endpoint: str, params: dict[str, str | float | int]
) -> dict | str:
    base_url = os.environ.get("PROMETHEUS_URL", "").strip().rstrip("/")
    if not base_url:
        return "PROMETHEUS_URL is not configured."
    try:
        async with asyncio.timeout(30):
            async with httpx.AsyncClient(
                trust_env=False, timeout=httpx.Timeout(30, connect=5)
            ) as client:
                response = await client.get(f"{base_url}/api/v1/{endpoint}", params=params)
            payload = response.json()
    except (TimeoutError, httpx.HTTPError, httpx.InvalidURL, ValueError):
        return "The Prometheus query endpoint is unavailable or returned an invalid response."

    if isinstance(payload, dict):
        if payload.get("status") == "error":
            return f"Prometheus query failed: {payload.get('error', 'unknown error')}"
        data = payload.get("data")
        if response.is_success and payload.get("status") == "success" and isinstance(data, dict):
            result = dict(data)
            for key in ("warnings", "infos"):
                if key in payload:
                    result[key] = payload[key]
            return result
    return f"Unexpected Prometheus response (HTTP {response.status_code})."


server = Server("onprem-mcp")


@server.list_tools()
async def list_tools() -> list[types.Tool]:
    try:
        gitea = await list_gitea_tools()
    except McpError:
        gitea = []
    return [*gitea, prometheus_tool, workloads_tool, image_tool, *kubernetes_tools]


async def call_tool(request: types.CallToolRequest) -> types.ServerResult:
    if request.params.name == prometheus_tool.name:
        return types.ServerResult(await query_prometheus(request.params.arguments))
    if request.params.name == workloads_tool.name:
        return types.ServerResult(await list_workloads(request.params.arguments))
    if request.params.name == image_tool.name:
        return types.ServerResult(await generate_image(request.params.arguments))
    kubernetes_result = await call_kubernetes_tool(request.params.name, request.params.arguments)
    if kubernetes_result is not None:
        return types.ServerResult(kubernetes_result)
    provider, _, name = request.params.name.partition("_")
    if provider != "gitea" or not name:
        raise McpError(types.ErrorData(code=-32602, message="Unknown tool"))
    async with gitea_session() as session:
        result = await session.send_request(
            types.ClientRequest(
                types.CallToolRequest(
                    params=types.CallToolRequestParams(
                        name=name, arguments=request.params.arguments
                    )
                )
            ),
            types.CallToolResult,
        )
    return types.ServerResult(result)


server.request_handlers[types.CallToolRequest] = call_tool

image_server = Server("onprem-mcp-image")


@image_server.list_tools()
async def list_image_tools() -> list[types.Tool]:
    return [image_tool]


async def call_image_tool(request: types.CallToolRequest) -> types.ServerResult:
    if request.params.name != image_tool.name:
        raise McpError(types.ErrorData(code=-32602, message="Unknown tool"))
    return types.ServerResult(await generate_image(request.params.arguments))


image_server.request_handlers[types.CallToolRequest] = call_image_tool


def make_session_manager(mcp_server: Server) -> StreamableHTTPSessionManager:
    return StreamableHTTPSessionManager(
        mcp_server,
        stateless=True,
        json_response=True,
        security_settings=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )


manager = make_session_manager(server)
image_manager = make_session_manager(image_server)


class LibreChatMcp:
    async def __call__(self, scope, receive, send):
        # This header is trusted. Only trusted callers should have access to this endpoint.
        emails = Request(scope).headers.getlist("x-librechat-user-email")
        selected = image_manager
        if len(emails) == 1 and emails[0].strip():
            try:
                yusuf_email = read_secret("yusuf-email")
            except (OSError, ValueError):
                logger.warning("Yusuf account unavailable, limiting access to image generation")
            else:
                if emails[0].strip().lower() == yusuf_email.lower():
                    selected = manager
        await selected.handle_request({**scope, "query_string": b""}, receive, send)


async def health(request):
    return PlainTextResponse("ok")


async def ready(request):
    try:
        for name in ("yusuf-email", "gitea-token"):
            read_secret(name)
    except (OSError, ValueError):
        return PlainTextResponse("Credentials unavailable", status_code=503)
    return PlainTextResponse("ok")


@asynccontextmanager
async def lifespan(app):
    async with manager.run(), image_manager.run():
        yield


app = Starlette(
    routes=[
        Route("/healthz", health),
        Route("/readyz", ready),
        Route("/", LibreChatMcp()),
        Route("/mcp", LibreChatMcp()),
    ],
    lifespan=lifespan,
)
