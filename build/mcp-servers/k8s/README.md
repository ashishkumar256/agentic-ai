# Kubernetes MCP Server v2

A focused MCP server for Kubernetes operations. Tool schemas are the public contract; Python implementation details stay inside this service.

## Build and runtime
- Build context: `build/mcp-servers/k8s`
- Python 3.12
- Kubernetes Python client and MCP Streamable HTTP
- Listens on port 8000 at `/mcp`
- Uses in-cluster service account when available; otherwise local kubeconfig.

## Initial tools
- Workload monitoring: `wait_for_deployment`, `wait_for_statefulset` (5-second polling, maximum 120-second deadline, live desired-replica and generation checks)
- Targeted reads: `get_ns`, `get_pod`, `get_deploy`, `get_sts`, `get_ds`, `get_svc`, `get_pvc`, `get_pv`, `get_node`, `get_storage_class`, `get_rs`, `get_job`, `get_cronjob`, `get_cm`
- Discovery: `list_storage_class`, `list_node`, `list_pod` (namespace required and bounded)
- Ownership-aware: `get_workload_pods`, `get_workload_diagnostics` (workload, owned Pods, Events, PVCs and unhealthy-Pod logs in one focused call)
- Diagnostics: `get_pod_logs`, `get_resource_events` (requires explicit `resource_kind` and `resource_name`; namespace is required for namespaced resources and omitted for cluster-scoped resources)
- Mutation: `apply_manifest`

## Tool selection convention
Use `get_<resource>` when identity is known. Use `list_<resource>` only when identity is unknown and discovery is necessary. Keep results pinpoint and bounded. Workload pod discovery follows owner-reference UIDs, not pod-name guesses.

## Security
The server uses Kubernetes RBAC. Grant only required permissions. `apply_manifest` is state-changing and the orchestrator requires approval before invoking it. Do not expose Secret values in tool results.


## Deployment readiness monitoring

Use `wait_for_deployment(name, namespace)` after applying a Deployment. It re-reads the Deployment on every poll, so changes to desired replicas and generation are respected. Defaults are a 5-second interval and a fixed 120-second overall deadline.

| Condition type | Status | Reason | Break polling |
|---|---|---|---|
| Progressing | False | ProgressDeadlineExceeded | Yes — failed |
| ReplicaFailure | True | FailedCreate | Yes — failed |
| Progressing | True | NewReplicaSetCreated | No |
| Progressing | True | FoundNewReplicaSet | No |
| Progressing | True | NewReplicaSetAvailable | No — verify replica counts |
| Available | False | MinimumReplicasUnavailable | No |
| Available | True | MinimumReplicasAvailable | No — verify replica counts |

Unknown conditions are returned but do not independently stop polling. Success requires the observed generation to catch up and ready, available, and updated replicas to meet the latest desired replica count. Terminal condition responses include the complete condition block and Deployment-associated Events.


## Workload monitoring and diagnostics

After applying a Deployment, call `wait_for_deployment(name, namespace)`. After applying a StatefulSet, call `wait_for_statefulset(name, namespace)`. These tools poll the workload controller directly (5-second default interval, maximum 120-second deadline) and return a final readiness, timeout, or failure result. Do not call `get_workload_pods` on every poll. Each actual poll is also emitted as an MCP progress notification with the poll number and current ready/current/updated/available replica counts; the orchestrator forwards those notifications to the chat UI immediately. These are live controller reads, not synthetic timer updates.

For StatefulSets, readiness checks include the latest desired replica count, observed generation, ready replicas, and current replicas. RollingUpdate partition is respected when checking updated replicas; OnDelete strategy does not require updated replicas to reach the desired count.

Only investigate child resources when the waiter reports a terminal failure/timeout, a negative condition is present, or controller progress is demonstrably stalled. Then use `get_workload_pods(kind, name, namespace)` or `get_workload_diagnostics(kind, name, namespace)` for focused investigation. Follow the actual owner references and inspect the specific implicated Pod, PVC, PV, or ReplicaSet.

### Resource-scoped Events

Always call `get_resource_events(resource_kind, resource_name, namespace)` with the exact object identity. Namespace is mandatory for namespaced resources (Pod, StatefulSet, Deployment, ReplicaSet, PVC) and omitted for cluster-scoped resources (PV, Node, StorageClass, Namespace). Examples:

- StatefulSet: `resource_kind="StatefulSet", resource_name="postgres"`
- Pod: `resource_kind="Pod", resource_name="postgres-0"`
- PVC: `resource_kind="PersistentVolumeClaim", resource_name="pgdata-postgres-0"`
- ReplicaSet: `resource_kind="ReplicaSet", resource_name="nginx-abc123", namespace="middleware"`
- PV: `resource_kind="PersistentVolume", resource_name="pvc-123"` (no namespace)

The response identifies the queried object and declares `event_scope="exact_resource_only"`. The tool does not silently combine Events from a controller and its children.


### StatefulSet terminal-condition handling

The StatefulSet waiter stops before the deadline for:
- `Progressing=False / ProgressDeadlineExceeded`.
- `ReplicaFailure=True / FailedCreate` only when its message indicates a permanent admission or policy rejection (for example, forbidden, quota/LimitRange exceeded, invalid, denied, or immutable).

A `FailedCreate` condition without a recognized permanent cause remains under observation because some creation failures can recover. `Available=False / MinimumReplicasUnavailable`, missing conditions, and other unrecognized conditions do not independently stop polling. A terminal failure returns `failure_condition`, `failure_classification`, the complete conditions, and StatefulSet-associated Events; the agent then invokes `get_workload_diagnostics`. A timeout also triggers diagnostics. A Ready result does not.

Both workload waiters record each real poll in `poll_history` and emit an MCP progress notification containing elapsed time, desired/ready/current/updated/available replica counts where applicable, observed/current generation, and the continue/break decision. The poll history is also returned in the final tool result so the UI can display every poll if live notifications are unavailable.
