# Kubernetes MCP Server v2

A focused MCP server for Kubernetes operations. Tool schemas are the public contract; Python implementation details stay inside this service.

## Build and runtime
- Build context: `build/mcp-servers/k8s`
- Python 3.12
- Kubernetes Python client and MCP Streamable HTTP
- Listens on port 8000 at `/mcp`
- Uses in-cluster service account when available; otherwise local kubeconfig.

## Initial tools
- Deployment monitoring: `wait_for_deployment` (5-second polling, maximum 120-second deadline, condition-aware early termination, live desired-replica and generation checks)\n- Targeted reads: `get_ns`, `get_pod`, `get_deploy`, `get_sts`, `get_ds`, `get_svc`, `get_pvc`, `get_pv`, `get_node`, `get_storage_class`, `get_rs`, `get_job`, `get_cronjob`, `get_cm`
- Discovery: `list_storage_class`, `list_node`, `list_pod` (namespace required and bounded)
- Ownership-aware: `get_workload_pods`, `get_workload_diagnostics`, `get_workload_diagnostics` (workload, owned Pods, Events, PVCs and unhealthy-Pod logs in one focused call)
- Diagnostics: `get_pod_logs`, `get_resource_events`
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
