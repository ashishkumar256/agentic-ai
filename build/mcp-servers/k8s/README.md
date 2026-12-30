# Kubernetes MCP Server v2

A focused MCP server for Kubernetes operations. Tool schemas are the public contract; Python implementation details stay inside this service.

## Build and runtime
- Build context: `build/mcp-servers/k8s`
- Python 3.12
- Kubernetes Python client and MCP Streamable HTTP
- Listens on port 8000 at `/mcp`
- Uses in-cluster service account when available; otherwise local kubeconfig.

## Initial tools
- Targeted reads: `get_ns`, `get_pod`, `get_deploy`, `get_sts`, `get_ds`, `get_svc`, `get_pvc`, `get_pv`, `get_node`, `get_storage_class`, `get_rs`, `get_job`, `get_cronjob`, `get_cm`
- Discovery: `list_storage_class`, `list_node`, `list_pod` (namespace required and bounded)
- Ownership-aware: `get_workload_pods`, `get_workload_diagnostics`, `get_workload_diagnostics` (workload, owned Pods, Events, PVCs and unhealthy-Pod logs in one focused call)
- Diagnostics: `get_pod_logs`, `get_resource_events`
- Mutation: `apply_manifest`

## Tool selection convention
Use `get_<resource>` when identity is known. Use `list_<resource>` only when identity is unknown and discovery is necessary. Keep results pinpoint and bounded. Workload pod discovery follows owner-reference UIDs, not pod-name guesses.

## Security
The server uses Kubernetes RBAC. Grant only required permissions. `apply_manifest` is state-changing and the orchestrator requires approval before invoking it. Do not expose Secret values in tool results.
