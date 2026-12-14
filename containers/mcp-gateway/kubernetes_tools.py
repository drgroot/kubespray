import asyncio
import json
from typing import Annotated, Literal

from aiohttp import ClientError, ClientResponse, TraceConfig
from kubernetes import config
from kubernetes.aio.client import ApiClient, Configuration, CoreV1Api
from kubernetes.aio.client.exceptions import ApiException
from mcp import types
from pydantic import BaseModel, Field, StringConstraints, ValidationError, field_validator

max_response_bytes = 2 * 1024 * 1024
max_log_bytes = 16 * 1024
excluded_resources = {("generators.external-secrets.io", "generatorstates")}
aggregated_discovery_media_type = "application/json;v=v2;g=apidiscovery.k8s.io;as=APIGroupDiscoveryList"

Namespace = Annotated[str, StringConstraints(
    max_length=63, pattern=r"^[a-z0-9](?:[-a-z0-9]*[a-z0-9])?$"
)]
ObjectName = Annotated[str, StringConstraints(
    max_length=253, pattern=r"^[a-z0-9](?:[-.a-z0-9]*[a-z0-9])?$"
)]
ApiVersion = Annotated[str, StringConstraints(
    max_length=300, pattern=r"^(?:[a-z0-9](?:[-.a-z0-9]*[a-z0-9])?/)?v[0-9]+(?:(?:alpha|beta)[0-9]+)?$"
)]
Resource = Annotated[str, StringConstraints(max_length=253, pattern=r"^[a-z][a-z0-9]*$")]
ObjectApiVersion = Annotated[ApiVersion | None, Field(
    description="Optional Kubernetes API version. Omit to discover it from the cluster."
)]


class Discovery(BaseModel, extra="forbid"):
    api_version: ApiVersion | None = Field(
        default=None, description="Omit to list served API versions. Supply one to list its resource types."
    )


class Page(BaseModel, extra="forbid"):
    limit: int = Field(default=25, ge=1, le=100)
    continue_token: str | None = Field(
        default=None, max_length=8192, description="Token from the previous page. Keep the other filters the same."
    )

    def query(self) -> dict[str, str | int]:
        params: dict[str, str | int] = {"limit": self.limit}
        if self.continue_token:
            params["continue"] = self.continue_token
        return params


class ObjectList(Page):
    api_version: ObjectApiVersion = None
    resource: Resource = Field(description="Plural API resource name, such as pods or deployments.")
    namespace: Namespace | None = Field(
        default=None, description="Omit to list across namespaces or to list cluster-scoped objects."
    )
    label_selector: str | None = Field(default=None, max_length=1024, description="Kubernetes label selector.")
    field_selector: str | None = Field(
        default=None, max_length=1024, description="Kubernetes field selector supported by this resource type."
    )


class ObjectGet(BaseModel, extra="forbid"):
    api_version: ObjectApiVersion = None
    resource: Resource = Field(description="Plural API resource name, such as pods or deployments.")
    namespace: Namespace | None = Field(
        default=None, description="Required for namespaced resources. Omit for cluster-scoped objects."
    )
    name: str = Field(min_length=1, max_length=253, pattern=r"^[^/%\x00-\x1f\x7f]+$")

    @field_validator("name")
    @classmethod
    def validate_name(cls, name: str) -> str:
        if name in {".", ".."}:
            raise ValueError("Provide a Kubernetes object name")
        return name


class EventList(Page):
    namespace: Namespace | None = Field(default=None, description="Omit to search all namespaces.")
    kind: str | None = Field(
        default=None, max_length=253, pattern=r"^[A-Za-z][A-Za-z0-9]*$",
        description="Kind of the referenced object, such as Pod, Deployment, or Node."
    )
    name: ObjectName | None = Field(default=None, description="Name of the referenced object.")
    uid: str | None = Field(
        default=None, max_length=128, pattern=r"^[A-Za-z0-9-]+$",
        description="UID from an object's metadata. Useful when a replacement reuses its name."
    )
    type: Literal["Normal", "Warning"] | None = None


class PodLogs(BaseModel, extra="forbid"):
    namespace: Namespace
    pod: ObjectName
    container: Namespace | None = Field(default=None, description="Specify for a multi-container pod.")
    previous: bool = Field(default=False, description="Read logs from the previous instance of the container.")
    tail_lines: int = Field(default=100, ge=1, le=500)
    since_seconds: int | None = Field(default=None, ge=1, le=604800)


class KubernetesError(Exception):
    pass


def api_path(api_version: str) -> str:
    return f"/apis/{api_version}" if "/" in api_version else f"/api/{api_version}"


def resource_allowed(api_version: str, resource: str) -> bool:
    group, _, _ = api_version.rpartition("/")
    return resource != "secrets" and (group, resource) not in excluded_resources


def resource_path(api_version: str, resource: str, namespace: str | None) -> str:
    if not resource_allowed(api_version, resource):
        raise KubernetesError("This resource is excluded from the gateway's Kubernetes tools.")
    scope = f"/namespaces/{namespace}" if namespace else ""
    return f"{api_path(api_version)}{scope}/{resource}"


async def reject_redirect(_session, _context, params):
    params.response.close()
    raise ApiException(status=params.response.status)


async def read_response(response: ClientResponse) -> bytearray:
    async with response:
        if not 200 <= response.status < 300:
            raise ApiException(status=response.status)
        data = bytearray()
        async for chunk in response.content.iter_chunked(64 * 1024):
            data.extend(chunk)
            if len(data) > max_response_bytes:
                raise KubernetesError(
                    "Kubernetes returned more than 2 MiB. Use a smaller page, narrower filters, or a named object."
                )
    return data


async def read_api(
    client: ApiClient, path: str, params=None, *, path_params=None, accept: str = "application/json"
) -> dict:
    # Use the generic client to preserve raw JSON for any served API, including CRDs.
    request = await client.param_serialize(
        "GET", path, path_params=path_params, query_params=params,
        header_params={"Accept": accept}, auth_settings=["BearerToken"],
    )
    response = await client.call_api(*request, _preload_content=False)
    payload = json.loads(await read_response(response.response))
    if not isinstance(payload, dict):
        raise ValueError("Expected a Kubernetes JSON object")
    return payload


async def resolve_api_version(client: ApiClient, resource: str, api_version: str | None) -> str:
    if api_version is not None:
        return api_version
    if not resource_allowed("v1", resource):
        raise KubernetesError("This resource is excluded from the gateway's Kubernetes tools.")

    core = await read_api(client, api_path("v1"))
    if any(entry["name"] == resource for entry in core["resources"]):
        return "v1"

    grouped = await read_api(client, "/apis", accept=aggregated_discovery_media_type)
    matches = []
    for group in grouped.get("items", []):
        name = group["metadata"]["name"]
        # Discovery orders each group's versions by preference.
        for version in group.get("versions", []):
            group_version = f"{name}/{version['version']}"
            if version.get("freshness") == "Stale" or not resource_allowed(group_version, resource):
                continue
            if any(entry["resource"] == resource for entry in version.get("resources", [])):
                matches.append(group_version)
                break

    if len(matches) == 1:
        return matches[0]
    if matches:
        raise KubernetesError(
            f"Resource '{resource}' is served by multiple API groups. Specify api_version from {', '.join(matches)}."
        )
    raise KubernetesError(
        f"Could not discover a usable API version for resource '{resource}'. Check the resource name or specify api_version."
    )


async def discover(client, args: Discovery) -> dict:
    if args.api_version is None:
        core = await read_api(client, "/api")
        grouped = await read_api(client, "/apis")
        return {
            "coreVersions": core["versions"],
            "groups": [
                {
                    "name": group["name"],
                    "preferredVersion": group.get("preferredVersion", {}).get("groupVersion"),
                    "versions": [version["groupVersion"] for version in group["versions"]],
                }
                for group in grouped["groups"]
            ],
        }

    data = await read_api(client, api_path(args.api_version))
    return {
        "apiVersion": args.api_version,
        "resources": [
            {key: entry[key] for key in ("name", "kind", "namespaced", "verbs")}
            for entry in data["resources"]
            if "/" not in entry["name"] and resource_allowed(args.api_version, entry["name"])
        ],
    }


def page_result(data: dict, items: list) -> dict:
    return {"items": items, "continue_token": data.get("metadata", {}).get("continue") or None}


def object_summary(item: dict) -> dict:
    metadata = item["metadata"]
    summary = {key: metadata[key] for key in ("name", "namespace", "creationTimestamp") if key in metadata}
    status = item.get("status")
    if isinstance(status, dict):
        summary["status"] = {
            key: status[key]
            for key in ("phase", "replicas", "readyReplicas", "availableReplicas", "active", "succeeded", "failed")
            if key in status
        }
    return summary


async def list_objects(client, args: ObjectList) -> dict:
    api_version = await resolve_api_version(client, args.resource, args.api_version)
    path = resource_path(api_version, args.resource, args.namespace)
    params = args.query()
    if args.label_selector:
        params["labelSelector"] = args.label_selector
    if args.field_selector:
        params["fieldSelector"] = args.field_selector
    data = await read_api(client, path, params)
    return page_result(data, [object_summary(item) for item in data["items"]])


async def get_object(client, args: ObjectGet) -> dict:
    api_version = await resolve_api_version(client, args.resource, args.api_version)
    path = resource_path(api_version, args.resource, args.namespace)
    data = await read_api(client, f"{path}/{{name}}", path_params={"name": args.name})
    data.get("metadata", {}).pop("managedFields", None)
    return data


async def list_events(client, args: EventList) -> dict:
    path = resource_path("v1", "events", args.namespace)
    params = args.query()
    selectors = {
        "involvedObject.kind": args.kind,
        "involvedObject.name": args.name,
        "involvedObject.uid": args.uid,
        "type": args.type,
    }
    if any(selectors.values()):
        params["fieldSelector"] = ",".join(f"{key}={value}" for key, value in selectors.items() if value)
    data = await read_api(client, path, params)
    for event in data["items"]:
        event.get("metadata", {}).pop("managedFields", None)
    return page_result(data, data["items"])


async def pod_logs(client, args: PodLogs) -> dict:
    response = await CoreV1Api(client).read_namespaced_pod_log_without_preload_content(
        name=args.pod,
        namespace=args.namespace,
        container=args.container,
        previous=args.previous,
        since_seconds=args.since_seconds,
        tail_lines=args.tail_lines,
        timestamps=True,
        limit_bytes=max_log_bytes,
    )
    output = await read_response(response)
    return {"logs": output.decode("utf-8", errors="replace"), "limit_bytes": max_log_bytes}


tools = {
    "kubernetes_discover": (
        Discovery, discover,
        "Discover Kubernetes API versions and their resource names and scopes. Discovery shows served types, "
        "which may require permissions the gateway lacks."
    ),
    "kubernetes_list_objects": (
        ObjectList, list_objects,
        "List Kubernetes objects of one resource type with optional label and field selectors. "
        "Returns names, namespaces, and basic status. Use continue_token for the next page."
    ),
    "kubernetes_get_object": (
        ObjectGet, get_object,
        "Read a named Kubernetes object's details, including spec, status, and conditions when present. "
        "Use kubernetes_discover for API versions and resource scope."
    ),
    "kubernetes_list_events": (
        EventList, list_events,
        "Read pages of Kubernetes events including reasons, messages, counts, and timestamps. "
        "Filter by namespace, referenced object, or Warning/Normal. Events are returned in API order."
    ),
    "kubernetes_pod_logs": (
        PodLogs, pod_logs,
        "Read timestamped recent logs from a pod (up to 16 KiB). Specify the container for a "
        "multi-container pod or request previous logs to diagnose restarts."
    ),
}

kubernetes_tools = [
    types.Tool(
        name=name,
        description=description,
        inputSchema=model.model_json_schema(),
        annotations=types.ToolAnnotations(
            readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False
        ),
    )
    for name, (model, _, description) in tools.items()
]


def error_result(message: str) -> types.CallToolResult:
    return types.CallToolResult(isError=True, content=[types.TextContent(type="text", text=message)])


async def call_kubernetes_tool(name: str, arguments: dict | None) -> types.CallToolResult | None:
    entry = tools.get(name)
    if entry is None:
        return None
    model, handler, _ = entry
    try:
        args = model.model_validate(arguments or {})
    except ValidationError as error:
        fields = ", ".join(".".join(map(str, item["loc"])) for item in error.errors())
        return error_result(f"Check the tool schema for invalid or missing fields: {fields}.")

    trace = TraceConfig()
    trace.on_request_redirect.append(reject_redirect)
    configuration = Configuration(
        ignore_operation_servers=True,
        client_session_kwargs={"trust_env": False},
        trace_configs=[trace],
    )
    try:
        config.load_incluster_config(client_configuration=configuration)
        client = ApiClient(configuration)
    except (config.ConfigException, OSError):
        return error_result("The in-cluster Kubernetes API address or service account credentials are unavailable.")

    try:
        async with asyncio.timeout(25):
            async with client:
                data = await handler(client, args)
    except KubernetesError as error:
        return error_result(str(error))
    except ApiException as error:
        status = error.status
        explanations = {
            400: "Check the selectors or specify the container for pod logs.",
            401: "The Kubernetes API rejected the gateway's service account credentials.",
            403: "The gateway service account lacks permission for this request.",
            404: "Check the API version, resource, name, and namespace.",
            410: "The page token expired. Restart the list without a continue token.",
        }
        message = explanations.get(status, "Retry the request if the API is temporarily unavailable.")
        return error_result(f"Kubernetes API returned HTTP {status}. {message}")
    except TimeoutError:
        return error_result("The Kubernetes API request timed out.")
    except ClientError:
        return error_result("Could not reach the Kubernetes API.")
    except (ValueError, KeyError, TypeError, AttributeError):
        return error_result("The Kubernetes API returned an unexpected response.")

    return types.CallToolResult(
        content=[types.TextContent(type="text", text=json.dumps(data))],
        structuredContent=data,
    )
