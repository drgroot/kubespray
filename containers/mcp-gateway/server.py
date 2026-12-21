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
default_flux_model = "flux2-4bit"
# Direct MLXServe requests use the upstream IDs behind LiteLLM's aliases.
flux_upstreams = {
    "flux2-4bit": "flux2-klein-9b-4bit",
    "flux2-8bit": "flux2-klein-9b-8bit",
}
lora_folders = {
    **dict.fromkeys(flux_upstreams, "flux"),
    "krea-turbo": "krea",
    "ltx2.5-4b": "ltx",
    "ltx2.5-6b": "ltx",
}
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


DiscoveryName = Annotated[str, StringConstraints(
    strip_whitespace=True, pattern=r"^[^./\\\x00][^/\\\x00]*$"
)]


class LoRAList(BaseModel, extra="forbid"):
    model: DiscoveryName = Field(
        description="LoRA folder (flux, krea, or ltx) or a FLUX.2 Klein 9B, Krea Turbo, or LTX 2.5 model ID."
    )


class LoRADocs(LoRAList):
    lora: DiscoveryName = Field(description="Exact LoRA name from list_loras, without .safetensors.")


class ImageGeneration(BaseModel, extra="forbid"):
    prompt: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)] = Field(
        description="Describe the image to generate."
    )
    title: str = Field(default="", description="Optional image title. Ignored during generation.")
    model: Literal["gpt", "flux2-4bit", "flux2-8bit", "krea-turbo"] | None = Field(
        default=None,
        description=(
            f"Defaults to GPT via LiteLLM, or {default_flux_model} when using references, steps, seed or LoRAs."
        ),
    )
    reference_images: list[Annotated[int, Field(strict=True, ge=1)] | str] | None = Field(
        default=None, min_length=1, max_length=4,
        description=(
            "For FLUX edits, select 1–4 images in order. In LibreChat use 1-based image numbers "
            "from the current user message, e.g. [2, 1] edits image 2 using image 1 as reference. "
            "Direct clients may supply Base64 PNG, JPEG or WebP strings. Omit for text-only generation."
        ),
    )
    size: str | None = Field(
        default=None, pattern=r"^[1-9][0-9]*x[1-9][0-9]*$", description="Image size, e.g. 1024x1024."
    )
    steps: int | None = Field(default=None, gt=0, description="Diffusion inference steps.")
    seed: int | None = Field(default=None, description="Random seed for diffusion models.")
    lora_paths: list[Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]] | None = Field(
        default=None, min_length=1, max_length=8,
        description="LoRA names on the Mac Studio, e.g. ['style', 'detail']. Directories and final extensions are ignored.",
    )
    lora_scales: list[Annotated[float, Field(allow_inf_nan=False)]] | None = Field(
        default=None, min_length=1, max_length=8,
        description="One weight per LoRA, in path order. Defaults to 1.0 each.",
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
    description="Generate an image with GPT, FLUX.2 Klein 9B, or Krea Turbo. Edit attached images with FLUX. Edits regenerate pixels and may change details.",
    inputSchema=ImageGeneration.model_json_schema(),
    annotations=types.ToolAnnotations(
        readOnlyHint=False, destructiveHint=False, idempotentHint=False, openWorldHint=True
    ),
)


discovery_schemas = {"list_loras": LoRAList, "get_lora_docs": LoRADocs}
image_tools = [
    image_tool,
    types.Tool(
        name="list_loras",
        description="List available LoRAs for a model. Use names from the matching flux or krea folder in generate_image.lora_paths.",
        inputSchema=LoRAList.model_json_schema(),
        annotations=read_only_annotations,
    ),
    types.Tool(
        name="get_lora_docs",
        description="Get the full Markdown guide for a LoRA, including any trigger words and recommended settings.",
        inputSchema=LoRADocs.model_json_schema(),
        annotations=read_only_annotations,
    ),
]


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


def image_resource(name: str, body: str) -> types.EmbeddedResource:
    # LibreChat keeps ui:// HTML in the display attachment instead of model context.
    html = (
        '<!doctype html><style>body{margin:0;color-scheme:light dark}'
        'img{display:block;max-width:100%;height:auto}figure{margin:0 0 1em}</style>'
        + body
    )
    return types.EmbeddedResource(
        type="resource",
        resource=types.TextResourceContents(
            uri=f"ui://mcp-gateway/{name}", mimeType="text/html", text=html
        ),
    )


# Match the data URI itself so Markdown, HTML and reference-style images are covered.
inline_image = re.compile(
    r"data:image/([\w.+-]+)(?:;[\w-]+=[\w.-]+)*;base64,\s*"
    r"((?:[a-z0-9+/=]+\s+)*[a-z0-9+/=]+(?=[)>\"'])|[a-z0-9+/=]+)",
    re.IGNORECASE | re.ASCII,
)


def lora_document(markdown: str) -> types.CallToolResult:
    figures = []

    def extract(match: re.Match) -> str:
        subtype = match[1].lower()
        data = "".join(match[2].split())
        if subtype not in {"png", "jpeg", "jpg", "webp", "gif", "avif"}:
            return "unsupported-image"
        if len(data) > 4 * ((max_image_bytes + 2) // 3):
            return "oversized-image"
        try:
            if len(base64.b64decode(data, validate=True)) > max_image_bytes:
                return "oversized-image"
        except ValueError:
            return "invalid-image"
        number = len(figures) + 1
        # Only allowlisted MIME types and validated base64 enter the HTML.
        figures.append(
            f'<figure><img alt="Example {number}" src="data:image/{subtype};base64,{data}">'
            f'<figcaption>Example {number}</figcaption></figure>'
        )
        return f"lora-example-{number}"

    text = inline_image.sub(extract, markdown)
    if not figures:
        return types.CallToolResult(content=[types.TextContent(type="text", text=text)])
    text = re.sub(r"!\[([^\]]*)\]\(lora-example-(\d+)\)", r"[Example \2: \1]", text)
    text += "\n\nDisplay the numbered examples using the UI resource marker."
    return types.CallToolResult(content=[
        types.TextContent(type="text", text=text),
        image_resource("lora-examples", "".join(figures)),
    ])


async def discover_loras(name: str, arguments: dict | None) -> types.CallToolResult:
    try:
        query = discovery_schemas[name].model_validate(arguments or {})
    except ValidationError as error:
        issue = error.errors()[0]
        return tool_error(f"Invalid {issue['loc'][0]}: {issue['msg']}")

    base_url = os.environ.get("MLX_IMAGE_URL", "").strip()
    if not base_url:
        return tool_error("LoRA discovery is not configured.")
    try:
        url = httpx.URL(base_url).join("/loras")
        async with httpx.AsyncClient(trust_env=False, timeout=30) as client:
            params = query.model_dump()
            params["model"] = lora_folders.get(query.model, query.model)
            response = await client.get(url, params=params)
        response.raise_for_status()
    except httpx.HTTPStatusError as error:
        status = error.response.status_code
        reason = {
            400: "Invalid model or LoRA name.",
            404: "Model folder or LoRA documentation not found.",
            503: "LoRA storage is inaccessible.",
        }.get(status, "LoRA discovery failed.")
        return tool_error(f"{reason} (HTTP {status})")
    except httpx.TimeoutException:
        return tool_error("LoRA discovery timed out.")
    except (httpx.HTTPError, httpx.InvalidURL):
        return tool_error("The LoRA discovery endpoint is unavailable.")

    if isinstance(query, LoRADocs):
        return lora_document(response.text)
    try:
        names = response.json()
    except ValueError:
        return tool_error("Invalid LoRA list response.")
    if not isinstance(names, list) or not all(isinstance(item, str) for item in names):
        return tool_error("Invalid LoRA list response.")
    text = json.dumps(names, ensure_ascii=False)
    return types.CallToolResult(content=[types.TextContent(type="text", text=text)])


def image_mime_type(image: bytes) -> str | None:
    if image.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if image.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if image.startswith(b"RIFF") and image[8:12] == b"WEBP":
        return "image/webp"
    return None


def reference_base64(value: int | str) -> str:
    if isinstance(value, int):
        raise ValueError("Image number unavailable. Attach the image to this LibreChat message.")
    data = value.strip()
    if data.startswith("data:"):
        header, _, data = data.partition(",")
        if header not in {"data:image/png;base64", "data:image/jpeg;base64", "data:image/webp;base64"}:
            raise ValueError("Use a Base64 PNG, JPEG or WebP data URL.")
    if len(data) > 4 * ((max_image_bytes + 2) // 3):
        raise ValueError("Reference image exceeds 10 MiB.")
    try:
        image = base64.b64decode(data, validate=True)
    except ValueError:
        raise ValueError("Invalid Base64 reference image.") from None
    if len(image) > max_image_bytes:
        raise ValueError("Reference image exceeds 10 MiB.")
    if not image_mime_type(image):
        raise ValueError("Use PNG, JPEG or WebP reference images.")
    return data


async def generate_image(arguments: dict | None) -> types.CallToolResult:
    try:
        args = ImageGeneration.model_validate(arguments or {})
    except ValidationError as error:
        issue = error.errors()[0]
        field = ".".join(map(str, issue["loc"]))
        return tool_error(f"Invalid {field}: {issue['msg']}")

    options = args.model_dump(exclude={"model", "title", "prompt"}, exclude_none=True)
    payload = {"prompt": args.prompt}
    diffusion_options = options.keys() - {"size"}
    model = args.model or (default_flux_model if diffusion_options else "gpt")
    if args.reference_images and model not in flux_upstreams:
        return tool_error("Reference images require a FLUX.2 Klein 9B model.")
    if model == "gpt" and diffusion_options:
        return tool_error("Steps, seed and LoRAs require a diffusion model.")
    if model in lora_folders and options:
        if args.reference_images:
            try:
                primary, *references = [reference_base64(value) for value in options.pop("reference_images")]
            except ValueError as error:
                return tool_error(str(error))
            options.update(mode="edit", image=primary, ref_images=references)
        if args.lora_scales and len(args.lora_scales) != len(args.lora_paths or []):
            return tool_error("Provide matching lora_paths and lora_scales lists.")
        if args.lora_paths:
            directory = Path("/Users/yusuf/models/loras") / lora_folders[model]
            names = [os.path.splitext(os.path.basename(path))[0] for path in args.lora_paths]
            if any(not name.strip(" .") or "\x00" in name for name in names):
                return tool_error("Provide a LoRA name for each entry in lora_paths.")
            options["lora_paths"] = [str(directory / f"{name}.safetensors") for name in names]
            if args.lora_scales is None:
                options["lora_scales"] = [1.0] * len(names)
        provider = "MLXServe"
        base_url = os.environ.get("MLX_IMAGE_URL", "")
        credential = "mlx-serve-api-key"
        image_timeout = 3600
        payload.update(options, model=flux_upstreams.get(model, model), response_format="b64_json")
    else:
        provider = "LiteLLM"
        base_url = os.environ.get("LITELLM_IMAGE_URL", "")
        credential = "litellm-image-key"
        image_timeout = 300
        if model == "gpt":
            model = os.environ.get("LITELLM_IMAGE_MODEL", "").strip()
        payload.update(options, model=model, n=1)

    base_url = base_url.strip().rstrip("/")
    if not base_url or not payload["model"]:
        return tool_error(f"{provider} image generation is not configured.")
    try:
        api_key = read_secret(credential)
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
                    json=payload,
                )
        response.raise_for_status()
    except (TimeoutError, httpx.TimeoutException):
        return tool_error("Image generation timed out.")
    except httpx.HTTPStatusError as error:
        return tool_error(f"{provider} rejected image generation (HTTP {error.response.status_code}).")
    except (httpx.HTTPError, httpx.InvalidURL):
        return tool_error(f"The {provider} image generation endpoint is unavailable.")

    try:
        data = response.json()["data"][0]["b64_json"]
        if not isinstance(data, str) or not data:
            raise ValueError("Missing image data")
        if len(data) > 4 * ((max_image_bytes + 2) // 3):
            return tool_error("The generated image exceeds 10 MiB.")
        image = base64.b64decode(data, validate=True)
    except (ValueError, KeyError, IndexError, TypeError):
        return tool_error(f"{provider} returned an invalid image response.")

    if len(image) > max_image_bytes:
        return tool_error("The generated image exceeds 10 MiB.")
    mime_type = image_mime_type(image)
    if not mime_type:
        return tool_error(f"{provider} returned an unsupported image format.")

    return types.CallToolResult(content=[
        types.TextContent(type="text", text="Image generated. Display it using the UI resource marker."),
        image_resource(
            "generated-image", f'<img alt="Generated image" src="data:{mime_type};base64,{data}">'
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
    return [*gitea, prometheus_tool, workloads_tool, *image_tools, *kubernetes_tools]


async def call_tool(request: types.CallToolRequest) -> types.ServerResult:
    if request.params.name == prometheus_tool.name:
        return types.ServerResult(await query_prometheus(request.params.arguments))
    if request.params.name == workloads_tool.name:
        return types.ServerResult(await list_workloads(request.params.arguments))
    if any(tool.name == request.params.name for tool in image_tools):
        return await call_image_tool(request)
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
    return image_tools


async def call_image_tool(request: types.CallToolRequest) -> types.ServerResult:
    if request.params.name in discovery_schemas:
        return types.ServerResult(await discover_loras(request.params.name, request.params.arguments))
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
