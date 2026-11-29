import asyncio
import hmac
import json
import logging
import math
import os
import re
import time
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path

import httpx
from mcp import ClientSession, StdioServerParameters, types
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import streamable_http_client
from mcp.server.lowlevel import Server
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from mcp.server.transport_security import TransportSecuritySettings
from mcp.shared.exceptions import McpError
from pydantic import BaseModel, Field, ValidationError
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import PlainTextResponse
from starlette.routing import Route

logger = logging.getLogger(__name__)
secrets = Path(os.environ.get("MCP_SECRET_DIR", "/var/run/mcp-secrets"))
timeout = timedelta(seconds=50)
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
async def affine_transport():
    async with httpx.AsyncClient(
        headers={"Authorization": f"Bearer {read_secret('affine-mcp-token')}"},
        timeout=httpx.Timeout(timeout.total_seconds(), connect=5),
        trust_env=False,
    ) as client:
        async with streamable_http_client(
            os.environ["AFFINE_MCP_URL"], http_client=client
        ) as (read, write, _):
            yield read, write


transports = {"gitea": gitea_transport, "affine": affine_transport}


@asynccontextmanager
async def upstream(provider):
    try:
        async with asyncio.timeout(timeout.total_seconds()):
            async with transports[provider]() as (read, write):
                async with ClientSession(read, write, read_timeout_seconds=timeout) as session:
                    await session.initialize()
                    yield session
    except Exception as error:
        logger.warning("%s MCP request failed (%s)", provider, type(error).__name__)
        raise McpError(
            types.ErrorData(code=-32000, message=f"{provider} MCP request failed")
        ) from None


async def list_upstream_tools(provider: str) -> list[types.Tool]:
    tools = []
    async with upstream(provider) as session:
        cursor = None
        while True:
            page = await session.list_tools(cursor)
            tools.extend(
                tool.model_copy(update={"name": f"{provider}_{tool.name}"})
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


def prometheus_result(result: dict | str) -> types.CallToolResult:
    if isinstance(result, str):
        return prometheus_error(result)
    return types.CallToolResult(
        content=[types.TextContent(type="text", text=json.dumps(result))],
        structuredContent=result,
    )


def prometheus_error(message: str) -> types.CallToolResult:
    return types.CallToolResult(
        isError=True, content=[types.TextContent(type="text", text=message)]
    )


async def query_prometheus(arguments: dict | None) -> types.CallToolResult:
    try:
        args = PrometheusQuery.model_validate(arguments or {})
    except ValidationError:
        return prometheus_error(
            "Provide a PromQL query and, optionally, a duration such as 30min."
        )
    if not args.query.strip():
        return prometheus_error("The PromQL query must not be empty.")

    end = time.time()
    endpoint = "query"
    params: dict[str, str | float | int] = {"query": args.query, "timeout": "25s"}
    if args.duration is None:
        params["time"] = end
    else:
        match = duration_pattern.fullmatch(args.duration)
        if not match:
            return prometheus_error(
                "Use a positive duration such as 30min, 3hrs, or 1day."
            )
        seconds = float(match[1]) * unit_seconds[match[2][0].lower()]
        if not math.isfinite(seconds) or seconds <= 0:
            return prometheus_error("The duration must be positive and finite.")
        endpoint = "query_range"
        params.update(start=end - seconds, end=end, step=max(60, math.ceil(seconds / 1000)))

    return prometheus_result(await fetch_prometheus(endpoint, params))


async def list_workloads(arguments: dict | None) -> types.CallToolResult:
    try:
        args = WorkloadList.model_validate(arguments or {})
    except ValidationError:
        return prometheus_error("Provide a valid Kubernetes namespace or omit it to list all.")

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
        return prometheus_error(data)

    series = data.get("result")
    if data.get("resultType") != "vector" or not isinstance(series, list):
        return prometheus_error("Prometheus returned an unexpected workload result.")

    labels = ("namespace", "workload", "workload_type")
    workloads = set()
    for sample in series:
        metric = sample.get("metric") if isinstance(sample, dict) else None
        if not isinstance(metric, dict):
            return prometheus_error("Prometheus returned an unexpected workload result.")
        values = tuple(metric.get(label) for label in labels)
        if not all(isinstance(value, str) and value for value in values):
            return prometheus_error("Prometheus returned a workload with missing labels.")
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
    gitea, affine = await asyncio.gather(
        list_upstream_tools("gitea"), list_upstream_tools("affine")
    )
    return [*gitea, *affine, prometheus_tool, workloads_tool]


async def call_tool(request: types.CallToolRequest) -> types.ServerResult:
    if request.params.name == prometheus_tool.name:
        return types.ServerResult(await query_prometheus(request.params.arguments))
    if request.params.name == workloads_tool.name:
        return types.ServerResult(await list_workloads(request.params.arguments))
    provider, _, name = request.params.name.partition("_")
    if provider not in transports or not name:
        raise McpError(types.ErrorData(code=-32602, message="Unknown tool"))
    async with upstream(provider) as session:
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
host = os.environ.get("MCP_HOSTNAME", "mcp.yusufali.ca")
manager = StreamableHTTPSessionManager(
    server,
    stateless=True,
    json_response=True,
    security_settings=TransportSecuritySettings(
        allowed_hosts=[host, f"{host}:443", "localhost:*", "127.0.0.1:*"],
        allowed_origins=[f"https://{host}"],
    ),
)


class AuthenticatedMcp:
    async def __call__(self, scope, receive, send):
        request = Request(scope)
        candidates = request.query_params.getlist("token")
        try:
            expected = read_secret("onprem-mcp-token")
        except (OSError, ValueError):
            await PlainTextResponse("Service unavailable", status_code=503)(scope, receive, send)
            return
        if len(candidates) != 1 or not hmac.compare_digest(
            expected.encode(), candidates[0].encode()
        ):
            await PlainTextResponse("Unauthorized", status_code=401)(scope, receive, send)
            return
        await manager.handle_request({**scope, "query_string": b""}, receive, send)


async def health(request):
    return PlainTextResponse("ok")


async def ready(request):
    try:
        for name in ("onprem-mcp-token", "gitea-token", "affine-mcp-token"):
            read_secret(name)
    except (OSError, ValueError):
        return PlainTextResponse("Credentials unavailable", status_code=503)
    return PlainTextResponse("ok")


@asynccontextmanager
async def lifespan(app):
    async with manager.run():
        yield


app = Starlette(
    routes=[
        Route("/healthz", health),
        Route("/readyz", ready),
        Route("/", AuthenticatedMcp()),
        Route("/mcp", AuthenticatedMcp()),
    ],
    lifespan=lifespan,
)
