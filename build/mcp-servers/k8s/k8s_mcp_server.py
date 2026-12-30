import logging
import re
import time

import yaml
from kubernetes import client, config
from kubernetes.dynamic import DynamicClient
from kubernetes.config.config_exception import ConfigException
from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("k8s-mcp")

transport_security = TransportSecuritySettings(
    allowed_hosts=[
        "k8s-mcp-server", "k8s-mcp-server:8000", "k8s-mcp-server:*",
        "k8s-mcp-server.ai", "k8s-mcp-server.ai:8000", "k8s-mcp-server.ai:*",
        "k8s-mcp-server.ai.svc", "k8s-mcp-server.ai.svc:8000", "k8s-mcp-server.ai.svc:*",
        "k8s-mcp-server.ai.svc.cluster.local",
        "k8s-mcp-server.ai.svc.cluster.local:8000",
        "k8s-mcp-server.ai.svc.cluster.local:*",
    ]
)

mcp = FastMCP(
    "Kubernetes MCP Server",
    host="0.0.0.0",
    port=8000,
    stateless_http=True,
    json_response=True,
    transport_security=transport_security,
)

try:
    config.load_incluster_config()
    logger.info("Loaded in-cluster Kubernetes configuration")
except ConfigException:
    config.load_kube_config()
    logger.info("Loaded local kubeconfig")

api_client = client.ApiClient()
core_v1 = client.CoreV1Api(api_client)
apps_v1 = client.AppsV1Api(api_client)
storage_v1 = client.StorageV1Api(api_client)
dynamic_client = DynamicClient(api_client)


@mcp.tool()
def list_namespaces() -> list[dict]:
    """List namespaces in the Kubernetes cluster."""
    result = core_v1.list_namespace()
    return [{"name": item.metadata.name, "status": item.status.phase} for item in result.items]


@mcp.tool()
def list_pods(namespace: str) -> list[dict]:
    """List pods with phase, readiness, container states, restart counts, and node."""
    result = core_v1.list_namespaced_pod(namespace=namespace)
    pods = []

    for pod in result.items:
        status = pod.status
        regular_statuses = status.container_statuses or [] if status else []
        init_statuses = status.init_container_statuses or [] if status else []

        def container_details(container_status):
            state = container_status.state
            if state.running:
                state_name = "Running"
                state_details = {"started_at": (
                    state.running.started_at.isoformat()
                    if state.running.started_at else None
                )}
            elif state.waiting:
                state_name = "Waiting"
                state_details = {
                    "reason": state.waiting.reason,
                    "message": state.waiting.message,
                }
            elif state.terminated:
                state_name = "Terminated"
                state_details = {
                    "reason": state.terminated.reason,
                    "message": state.terminated.message,
                    "exit_code": state.terminated.exit_code,
                    "finished_at": (
                        state.terminated.finished_at.isoformat()
                        if state.terminated.finished_at else None
                    ),
                }
            else:
                state_name = "Unknown"
                state_details = {}

            return {
                "name": container_status.name,
                "ready": container_status.ready,
                "restart_count": container_status.restart_count,
                "state": state_name,
                "details": state_details,
            }

        containers = [container_details(item) for item in regular_statuses]
        init_containers = [container_details(item) for item in init_statuses]
        all_containers_ready = (
            bool(containers)
            and all(item["ready"] for item in containers)
            and all(item["state"] == "Terminated" and item["details"].get("exit_code") == 0
                    for item in init_containers)
        )

        pods.append({
            "name": pod.metadata.name,
            "namespace": pod.metadata.namespace,
            "phase": status.phase if status else None,
            "ready": all_containers_ready,
            "node": pod.spec.node_name if pod.spec else None,
            "containers": containers,
            "init_containers": init_containers,
        })

    return pods


LOG_FAILURE_PATTERN = re.compile(
    r"(\berror\b|\bfatal\b|\bpanic\b|\bcritical\b|"
    r"\bexception\b|stack[\s_-]*trace|traceback|\bwarning\b|\bwarn\b|"
    r"oomkilled|\bkilled\b|fail(?:ed|ure)?|refused|tim(?:e|ed)[\s_-]*out|"
    r"unhealthy|missing|not found|permission denied|crashloopbackoff|"
    r"imagepullbackoff|errimagepull|back-off|connection reset|"
    r"http\s*/?\s*[45]\d{2}|status(?:\s*code)?\s*[:=]?\s*[45]\d{2}|\b[45]\d{2}\b)",
    re.IGNORECASE,
)
LOG_MAX_MATCHES = 30
LOG_MAX_LINE_CHARS = 500
LOG_MAX_RESPONSE_CHARS = 6000
EVENT_MAX_ITEMS = 40
EVENT_MAX_MESSAGE_CHARS = 400


def _event_time(event):
    timestamp = (
        event.event_time
        or event.last_timestamp
        or event.first_timestamp
        or event.metadata.creation_timestamp
    )
    return timestamp.isoformat() if timestamp else None


def _event_record(event) -> dict:
    involved = event.involved_object
    return {
        "type": event.type,
        "reason": event.reason,
        "message": (event.message or "")[:EVENT_MAX_MESSAGE_CHARS],
        "count": event.count,
        "timestamp": _event_time(event),
        "object": f"{involved.kind}/{involved.name}",
        "namespace": event.metadata.namespace,
    }


def _events_for_resource(namespace: str | None, kind: str, name: str) -> list[dict]:
    selector = f"involvedObject.kind={kind},involvedObject.name={name}"
    if namespace:
        response = core_v1.list_namespaced_event(
            namespace=namespace, field_selector=selector, limit=100
        )
    else:
        response = core_v1.list_event_for_all_namespaces(
            field_selector=selector, limit=100
        )
    return [_event_record(event) for event in response.items]


def _object_value(obj, key: str, default=None):
    # Kubernetes typed models expose snake_case attributes; DynamicClient
    # ResourceInstance objects may expose the original camelCase API fields.
    camel_key = key.split("_")[0] + "".join(
        part[:1].upper() + part[1:] for part in key.split("_")[1:]
    )
    if isinstance(obj, dict):
        return obj.get(key, obj.get(camel_key, default))
    return getattr(obj, key, getattr(obj, camel_key, default))


@mcp.tool()
def get_pod_logs(
    namespace: str,
    pod_name: str,
    tail_lines: int = 100,
    container: str | None = None,
) -> dict:
    """Return only diagnostic log lines (errors, warnings, exceptions and common failure signals), with bounded context and response size. No matches does not mean the pod is healthy."""
    if not 1 <= tail_lines <= 200:
        raise ValueError("tail_lines must be between 1 and 200")
    raw_logs = core_v1.read_namespaced_pod_log(
        name=pod_name,
        namespace=namespace,
        tail_lines=tail_lines,
        container=container,
        timestamps=True,
    ) or ""
    lines = raw_logs.splitlines()
    matches = [index for index, line in enumerate(lines) if LOG_FAILURE_PATTERN.search(line)]
    selected: list[int] = []
    for index in matches:
        # Keep one adjacent line on either side when available for diagnostic context.
        for candidate in (index - 1, index, index + 1):
            if 0 <= candidate < len(lines) and candidate not in selected:
                selected.append(candidate)
    selected = selected[-LOG_MAX_MATCHES:]
    filtered_lines = [lines[index][:LOG_MAX_LINE_CHARS] for index in selected]
    response_chars = 0
    bounded_lines = []
    for line in filtered_lines:
        remaining = LOG_MAX_RESPONSE_CHARS - response_chars
        if remaining <= 0:
            break
        bounded = line[:remaining]
        bounded_lines.append(bounded)
        response_chars += len(bounded)
    return {
        "pod": pod_name,
        "namespace": namespace,
        "container": container,
        "scanned_lines": len(lines),
        "matched_lines": len(matches),
        "returned_lines": len(bounded_lines),
        "filtered": True,
        "logs": bounded_lines,
        "message": (
            "No diagnostic log patterns matched in the scanned lines; this is not proof of health."
            if not matches else None
        ),
    }


@mcp.tool()
def get_pod_events(namespace: str, pod_name: str) -> dict:
    """Get events associated specifically with one Pod. Pair with get_pod_related_events for an initial diagnostic snapshot."""
    events = _events_for_resource(namespace, "Pod", pod_name)
    events.sort(key=lambda item: item["timestamp"] or "", reverse=True)
    return {
        "resource": f"Pod/{pod_name}",
        "namespace": namespace,
        "count": len(events),
        "events": events[:EVENT_MAX_ITEMS],
    }


@mcp.tool()
def get_resource_events(
    resource_kind: str,
    resource_name: str,
    namespace: str | None = None,
) -> dict:
    """Get events for an exact Kubernetes resource kind and name. Set namespace to narrow namespaced resources; omit it for cluster-wide lookup or cluster-scoped resources."""
    if not resource_kind.strip() or not resource_name.strip():
        raise ValueError("resource_kind and resource_name must be non-empty")
    events = _events_for_resource(namespace, resource_kind, resource_name)
    events.sort(key=lambda item: item["timestamp"] or "", reverse=True)
    return {
        "resource": f"{resource_kind}/{resource_name}",
        "namespace": namespace,
        "count": len(events),
        "events": events[:EVENT_MAX_ITEMS],
    }


@mcp.tool()
def get_pod_related_events(namespace: str, pod_name: str) -> dict:
    """Collect events for a Pod's owner/controller chain and directly linked PVCs and assigned Node. This compact snapshot complements get_pod_events."""
    pod = core_v1.read_namespaced_pod(name=pod_name, namespace=namespace)
    resources: list[dict] = []
    seen: set[tuple[str, str, str | None]] = set()

    def add_resource(kind: str, name: str, resource_namespace: str | None, relation: str):
        key = (kind, name, resource_namespace)
        if key not in seen:
            seen.add(key)
            resources.append({
                "kind": kind,
                "name": name,
                "namespace": resource_namespace,
                "relation": relation,
            })

    current = pod
    # Follow controller ownerReferences, e.g. Pod -> ReplicaSet -> Deployment or
    # Pod -> Job -> CronJob. Dynamic resolution also supports custom controllers.
    for _ in range(8):
        metadata = _object_value(current, "metadata")
        owner_refs = _object_value(metadata, "owner_references", []) or []
        if not owner_refs:
            break
        controller_ref = next(
            (ref for ref in owner_refs if _object_value(ref, "controller", False)),
            owner_refs[0],
        )
        owner_kind = _object_value(controller_ref, "kind")
        owner_name = _object_value(controller_ref, "name")
        owner_api_version = _object_value(controller_ref, "api_version")
        if not owner_kind or not owner_name or not owner_api_version:
            break
        add_resource(owner_kind, owner_name, namespace, "owner")
        try:
            owner_resource = dynamic_client.resources.get(
                api_version=owner_api_version, kind=owner_kind
            )
            owner = (
                owner_resource.get(name=owner_name, namespace=namespace)
                if owner_resource.namespaced
                else owner_resource.get(name=owner_name)
            )
        except Exception as exc:
            # Preserve already discovered owner identity and continue collecting
            # events for directly linked PVCs and the assigned Node.
            break
        current = owner

    pod_spec = pod.spec
    for volume in (pod_spec.volumes or []) if pod_spec else []:
        claim = volume.persistent_volume_claim
        if claim and claim.claim_name:
            add_resource("PersistentVolumeClaim", claim.claim_name, namespace, "pod-volume")
    if pod_spec and pod_spec.node_name:
        add_resource("Node", pod_spec.node_name, None, "assigned-node")

    all_events: list[dict] = []
    errors: list[dict] = []
    for resource in resources:
        try:
            all_events.extend(_events_for_resource(
                resource["namespace"], resource["kind"], resource["name"]
            ))
        except Exception as exc:
            errors.append({
                "resource": f"{resource['kind']}/{resource['name']}",
                "error": f"{type(exc).__name__}: {exc}"[:300],
            })

    unique: dict[tuple, dict] = {}
    for event in all_events:
        key = (event["object"], event["namespace"], event["reason"], event["message"])
        previous = unique.get(key)
        if previous is None or (event["timestamp"] or "") > (previous["timestamp"] or ""):
            unique[key] = event
    ordered_events = sorted(
        unique.values(), key=lambda item: item["timestamp"] or "", reverse=True
    )
    return {
        "pod": pod_name,
        "namespace": namespace,
        "resources_inspected": resources,
        "event_count": len(ordered_events),
        "events": ordered_events[:EVENT_MAX_ITEMS],
        "lookup_errors": errors,
    }


@mcp.tool()
def list_storage_classes() -> list[dict]:
    """List StorageClasses and identify the default StorageClass."""
    result = storage_v1.list_storage_class()
    return [
        {
            "name": item.metadata.name,
            "provisioner": item.provisioner,
            "is_default": (item.metadata.annotations or {}).get(
                "storageclass.kubernetes.io/is-default-class", "false"
            ) == "true",
        }
        for item in result.items
    ]


@mcp.tool()
def apply_manifest(manifest: str, namespace: str = "default") -> list[str]:
    """Validate all resources, then apply them using Kubernetes server-side apply. StatefulSet manifests must include serviceName, selector labels, matching pod-template labels, and named containers with images; partial StatefulSet updates are rejected."""
    documents = [doc for doc in yaml.safe_load_all(manifest) if doc]
    if not documents:
        raise ValueError("No Kubernetes resources found in the supplied YAML")

    # Validate the entire request before making any changes. This avoids
    # applying early documents (for example a Namespace or Service) before a
    # malformed later workload is rejected.
    for body in documents:
        if not isinstance(body, dict):
            raise ValueError("Each YAML document must be a Kubernetes object")
        api_version = body.get("apiVersion")
        kind = body.get("kind")
        metadata = body.get("metadata") or {}
        name = metadata.get("name")
        if not api_version or not kind or not name:
            raise ValueError("Every resource must include apiVersion, kind and metadata.name")

        if kind == "StatefulSet":
            spec = body.get("spec") or {}
            selector = (spec.get("selector") or {}).get("matchLabels") or {}
            template = spec.get("template") or {}
            template_labels = (template.get("metadata") or {}).get("labels") or {}
            containers = (template.get("spec") or {}).get("containers") or []
            if not spec.get("serviceName"):
                raise ValueError(
                    f"StatefulSet/{name} requires spec.serviceName; submit the complete StatefulSet manifest."
                )
            if not selector:
                raise ValueError(
                    f"StatefulSet/{name} requires spec.selector.matchLabels; partial StatefulSet updates are rejected."
                )
            if not template_labels or any(
                template_labels.get(key) != value for key, value in selector.items()
            ):
                raise ValueError(
                    f"StatefulSet/{name} template labels must satisfy spec.selector.matchLabels."
                )
            if not containers or any(
                not isinstance(item, dict) or not item.get("name") or not item.get("image")
                for item in containers
            ):
                raise ValueError(
                    f"StatefulSet/{name} requires named containers with images; submit the complete pod template."
                )

    applied = []
    for body in documents:
        api_version = body["apiVersion"]
        kind = body["kind"]
        metadata = body["metadata"]
        name = metadata["name"]
        resource = dynamic_client.resources.get(api_version=api_version, kind=kind)
        if resource.namespaced:
            resource_namespace = metadata.get("namespace") or namespace
            body.setdefault("metadata", {})["namespace"] = resource_namespace
            response = resource.patch(
                name=name,
                namespace=resource_namespace,
                body=body,
                content_type="application/apply-patch+yaml",
                field_manager="kubernetes-mcp-server",
            )
        else:
            response = resource.patch(
                name=name,
                body=body,
                content_type="application/apply-patch+yaml",
                field_manager="kubernetes-mcp-server",
            )
        applied.append(f"{kind}/{response.metadata.name} applied")
    return applied

@mcp.tool()
def wait_for_deployment_ready(
    namespace: str,
    deployment_name: str,
    timeout_seconds: int = 180,
    poll_interval_seconds: int = 5,
) -> dict:
    """Wait for a Deployment rollout after apply_manifest. Call this after applying a Deployment. Returns Ready only when all desired replicas are updated and available; otherwise returns Failed or TimedOut with replica counts."""
    if not 1 <= timeout_seconds <= 600:
        raise ValueError("timeout_seconds must be between 1 and 600")
    if not 1 <= poll_interval_seconds <= 30:
        raise ValueError("poll_interval_seconds must be between 1 and 30")

    deadline = time.monotonic() + timeout_seconds

    while True:
        deployment = apps_v1.read_namespaced_deployment(
            name=deployment_name,
            namespace=namespace,
        )
        desired = (
            deployment.spec.replicas
            if deployment.spec and deployment.spec.replicas is not None
            else 1
        )
        status = deployment.status
        ready = (status.ready_replicas or 0) if status else 0
        available = (status.available_replicas or 0) if status else 0
        updated = (status.updated_replicas or 0) if status else 0
        conditions = (status.conditions or []) if status else []

        failed_condition = next(
            (
                condition for condition in conditions
                if condition.type == "Progressing"
                and condition.status == "False"
                and condition.reason == "ProgressDeadlineExceeded"
            ),
            None,
        )

        result = {
            "status": "Ready" if available >= desired and updated >= desired else "Progressing",
            "namespace": namespace,
            "deployment": deployment_name,
            "desired_replicas": desired,
            "ready_replicas": ready,
            "available_replicas": available,
            "updated_replicas": updated,
        }

        if result["status"] == "Ready":
            return result

        if failed_condition:
            result["status"] = "Failed"
            result["reason"] = failed_condition.message or failed_condition.reason
            return result

        remaining = deadline - time.monotonic()
        if remaining <= 0:
            result["status"] = "TimedOut"
            result["message"] = (
                f"Deployment did not become ready within {timeout_seconds} seconds"
            )
            return result

        time.sleep(min(poll_interval_seconds, remaining))


if __name__ == "__main__":
    mcp.run(transport="streamable-http")
