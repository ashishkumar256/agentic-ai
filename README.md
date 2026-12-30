# Agentic AI Platform — v2 rebuild

A clean rebuild of the Kubernetes operations agent, starting with only the **Orchestrator Agent** and **Kubernetes MCP Server**.

> **Core principle:** LLM decides; orchestrator coordinates; MCP executes; Kubernetes provides facts.

## Current development status

- **Working branch:** `dev_v2`
- **Baseline:** branched from `dev`; the existing implementation is reference material, not a requirement to preserve.
- **Active scope:** Orchestrator Agent + Kubernetes MCP Server only.
- **Temporarily disabled:** RAG and GitHub MCP Server. They are future integrations, not part of the first working milestone.
- **README policy:** update this document whenever architecture, interfaces, decisions, implementation status, commands, configuration, or acceptance criteria change. Keep it accurate to the code on this branch.

## v2 clean rebuild status (2026-12-31)

The source directories `build/orchestrator-agent` and `build/mcp-servers/k8s` have been rebuilt from clean source on `dev_v2`. The previous source files in those two directories were replaced; the separate `build/rag` source and GitHub MCP server source were not deleted.

### Current runtime scope

- Orchestrator Agent + Kubernetes MCP Server only.
- RAG is **temporarily disabled**, not removed. Its source remains in the repository; no RAG client, configuration, retrieval call, or prompt dependency is active in the new orchestrator.
- GitHub MCP is **temporarily disabled**, not removed. The existing GitHub MCP source and chart remain untouched and are not configured as an active server in the new orchestrator.
- The first implementation exposes HTTP and WebSocket APIs and discovers tools from the configured Kubernetes MCP server at request start.

### Initial Kubernetes MCP tool surface

Targeted reads include `get_ns`, `get_pod`, `get_deploy`, `get_sts`, `get_ds`, `get_svc`, `get_pvc`, `get_pv`, `get_node`, `get_storage_class`, `get_rs`, `get_job`, `get_cronjob`, and `get_cm`. Discovery is through bounded `list_pod`, `list_node`, and `list_storage_class`. Workload ownership and diagnostics are handled by `get_workload_pods`, `get_pod_logs`, and `get_resource_events`. `apply_manifest` is state-changing and requires approval through WebSocket.

### Important implementation caveats

- This is the first clean source baseline, not yet an accepted deployment. Automated tests, Python compilation, container builds, Helm rendering, and live-cluster tests have **not** been run in this environment.
- The initial approval policy treats `get_*` and `list_*` as read-only and requires interactive WebSocket approval for other tools. The stateless HTTP endpoint refuses state-changing calls because it cannot collect approval. This is specific to the initial Kubernetes MCP contract; a future multi-server implementation should use explicit MCP annotations / a policy registry rather than infer side effects from names.
- Tool catalog discovery currently happens per request rather than using a persistent cache. This avoids stale schemas during the initial contract work; caching can follow once correctness is tested.
- The workload-pod resolver handles direct ownership for StatefulSet, DaemonSet and Job, and Deployment → ReplicaSet → Pod and CronJob → Job → Pod ownership. Direct pod inspection reports the controller chain for ReplicaSet- and Job-owned pods. It scopes Kubernetes API reads to the requested namespace and returns only matching pods.
- The current planner behaviour is prompt-guided through tool calls: it batches parallel read-only calls emitted in one model response, then uses returned evidence for subsequent planning. The model is prompted to split the request into minimum outcome-oriented tasks, gather independent read-only facts together, and then re-plan. The runtime defers mutations when the same model response also requested context reads, and executes at most one state-changing action per model decision so its result is evaluated before another mutation. A separate typed task-plan artifact and explicit dependency graph remain future work.

## Historical pre-rebuild audit (2026-12-31; superseded by the clean v2 source rebuild below)

The initial `dev_v2` source audit found the following inherited implementation details:

- `build/orchestrator-agent/agent/engine.py` is a LangGraph-based agent and still constructs both RAG and MCP clients.
- `build/orchestrator-agent/clients/mcp.py` discovers tools from configured MCP servers and converts their MCP input schemas to OpenAI-compatible function definitions. It currently opens server sessions during discovery and returns those sessions for execution.
- `build/orchestrator-agent/clients/rag.py` and RAG-related settings remain in the inherited source and must be removed from the active v2 execution path while RAG is disabled.
- The inherited MCP gateway still knows about GitHub MCP; v2 must initially configure and connect only to Kubernetes MCP.
- `build/mcp-servers/k8s/k8s_mcp_server.py` currently exposes broad listing tools (including namespace/pod/storage-class listings), pod diagnostics, manifest apply, and Deployment readiness waiting. It does not yet implement the agreed targeted `get_<resource>` interface.
- The inherited Agent Dockerfile comment references the old `build/ai-agent` context; image build context and copy paths must be made consistent with `build/orchestrator-agent`.
- No automated test suite was found during the initial targeted repository search. Test coverage is therefore an explicit early implementation task, not something assumed to exist.

**Status:** branch and architecture documentation are in place; the clean v2 application implementation has not yet been committed. Do not treat inherited code as meeting the v2 acceptance criteria until it has been replaced or verified by tests.

## v2 architecture decisions

### Components and boundaries

- **Orchestrator Agent:** receives user intent, discovers available MCP tools, identifies the minimum meaningful tasks, gathers relevant facts, creates and revises the execution plan, invokes tools, evaluates failures, and verifies outcomes.
- **Kubernetes MCP Server:** owns Kubernetes API interactions, tool schemas, argument validation, resource ownership resolution, concise result formatting, and actionable errors.
- **LLM:** chooses relevant tools and recovery actions based on the request and observed evidence. Do not encode fixed Kubernetes workflows or resource-specific recovery sequences in the orchestrator.
- **Safety boundary:** the orchestrator enforces tool permissions, approval requirements, argument validation, execution budgets, and rejection handling. The LLM cannot bypass these controls.

### Planning and execution lifecycle

1. Understand the requested outcome and constraints.
2. Split it into the minimum useful set of outcome-oriented tasks.
3. Discover the relevant MCP capabilities and gather independent required context together, in one batch where practical.
4. Build an execution plan from the gathered facts; do not plan from assumptions.
5. Execute dependency-aware actions.
6. On failure, provide the LLM with a compact, structured error and relevant state. Let the LLM select diagnostics or a recovery action, then revise the plan.
7. Verify the requested outcome using targeted evidence before reporting completion.

Do not impose a fixed command sequence, fixed troubleshooting playbook, or arbitrary small step ceiling. Use explicit safety, time, iteration, and token budgets to prevent runaway execution.

### MCP tool design

Prefer a small set of resource-oriented tools with one clear responsibility each. Do not create hundreds of near-duplicate tools, and do not create one giant tool with many nullable resource-name arguments.

- Use explicit resource identity, such as `kind`, `name`, and `namespace`, where a shared operation genuinely applies to multiple resource kinds.
- Keep fundamentally different operations separate (for example, resource inspection, logs, manifest apply, and deletion).
- Required inputs must be required in the schema. Optional inputs must be truly optional. Define null/default behaviour deliberately; never rely on the LLM to guess argument combinations.
- Tool descriptions must state purpose, scope, supported resource kinds, required/optional inputs, side effects, and output semantics.
- Validate all inputs at the MCP boundary and return compact, structured, actionable errors.
- Keep implementation logic, credentials, client code, and internal helpers inside the MCP server. The LLM receives only tool name, description, and input schema—not implementation code.

### Kubernetes lookup convention

**Prefer `get_<resource>` for targeted inspection. Use `list_<resource>` only when the requested resource identity is unknown and discovery is necessary.**

Examples:

- `get_ns(name="middleware")` checks only that namespace and returns exactly `<name> ns exists` or `<name> ns does not exist`.
- `get_sts(name="postgres", namespace="middleware")` inspects only that StatefulSet.
- `get_deploy(name="nginx-deployment", namespace="middleware")` inspects only that Deployment.
- `get_pod_logs(pod_name="postgres-0", namespace="middleware", ...)` retrieves logs for the named pod directly.
- `list_storage_class()` is appropriate when no storage class is identified.
- `get_workload_pods(kind="StatefulSet", name="postgres", namespace="middleware")` discovers only pods owned by that workload.

Do not run blanket listings when the request names a resource. If the name is unknown, narrow discovery using known namespace, owner references, labels, or field selectors. Kubernetes ownership must be followed through owner references rather than guessed from pod names or labels alone.

### Targeted diagnostics and concise responses

- For a named workload, inspect that workload and its owned pods; do not list every pod in the namespace.
- For a named pod, support direct status, logs, events, and diagnostic requests without forcing an unrelated deployment workflow.
- Include the relevant generator/owner (Pod, ReplicaSet, StatefulSet, DaemonSet, Job, CronJob), readiness, container state, restart information, and only relevant events/log evidence.
- Return pinpoint results. Example: `middleware namespace exists`, not a full namespace table.
- Bound log tails, event counts, output size, and duplicate history. Preserve evidence required for safe diagnosis; fetch more detail only when needed.

### Tool discovery and token discipline

- Cache discovered MCP tool catalogs and schemas for the session/configuration lifetime, with a refresh mechanism.
- Select and send only relevant tool definitions to each LLM call where practical. The model must be able to request additional relevant capabilities when the initial selection is insufficient.
- Keep the system prompt generic across MCP servers; do not hard-code Kubernetes-only workflows into it.
- Avoid duplicate tool results, repeated unchanged context, full cluster listings, oversized logs, and unnecessary model calls.
- Measure actual prompt/tool/result token usage. Fewer tools alone does not guarantee fewer tokens.

## First milestone and acceptance tests

The first milestone is complete only when the Orchestrator Agent and Kubernetes MCP Server work together end-to-end. RAG and GitHub MCP remain disabled until this milestone is accepted.

Minimum acceptance tests:

1. Start the agent and connect through its WebSocket interface.
2. Discover Kubernetes MCP tools and validate their schemas.
3. Check a named namespace with `get_ns`, returning only its existence status.
4. List StorageClasses when no specific class is known.
5. Inspect a named Deployment and a named StatefulSet.
6. Resolve pods owned by a StatefulSet and report their actual status.
7. Fetch logs/events for a specifically named pod directly.
8. Apply a simple Deployment and verify its readiness.
9. Exercise a real failure; let the LLM choose a relevant diagnostic/recovery tool from the error evidence.
10. Verify approval/rejection and ensure rejected actions cannot execute.
11. Confirm responses and model context remain bounded and do not contain unrelated cluster data.

## Future integrations (not enabled in the first milestone)

- **RAG:** later provide grounded reference context. Retrieved content is evidence, not executable authority; it must not override tool schemas, live cluster state, or safety controls.
- **GitHub MCP Server:** later provide repository and source-control capabilities. It must be discovered and selected only when relevant to a request.
- Additional MCP servers should integrate through the same discovery, schema, planning, execution, approval, error, and result contracts. The orchestrator must not require a rewrite for each new server.


## Build and deploy (first v2 milestone)

Build the two images from their dedicated clean contexts:

```bash
docker build -t ashishkumar256/k8s-mcp-server:dev_v2 -f build/mcp-servers/k8s/Dockerfile build/mcp-servers/k8s
docker build -t ashishkumar256/orchestrator-agent:dev_v2 -f build/orchestrator-agent/Dockerfile build/orchestrator-agent
docker push ashishkumar256/k8s-mcp-server:dev_v2
docker push ashishkumar256/orchestrator-agent:dev_v2
```

Deploy only Kubernetes MCP and the standalone Orchestrator Agent chart:

```bash
helm dependency build charts/mcp-servers
helm upgrade --install mcp-servers charts/mcp-servers --namespace ai --create-namespace
helm upgrade --install orchestrator-agent charts/orchestrator-agent --namespace ai --set-string credentials.groqApiKey="$GROQ_API_KEY"
```

- Kubernetes MCP NodePort: `30701` (service port `8001`, container port `8000`).
- Orchestrator Agent NodePort: `30900`.
- GitHub MCP chart is disabled by default in `charts/mcp-servers/values.yaml`.
- RAG is not wired into the new orchestrator runtime; its existing source/chart are retained for later re-enablement.

The commands above are documented but have **not** been executed from this environment. Image builds, pushes, Helm dependency resolution/rendering, and cluster deployment remain to be verified in the user's environment.

## Development rules

- Work on `dev_v2` unless explicitly instructed otherwise.
- Keep this README updated in the same change whenever the documented contract or project status changes.
- Make changes in coherent milestones; avoid speculative patch accumulation.
- Add tests for tool schemas, optional/default/null arguments, MCP result/error handling, planning, approval, recovery, and targeted verification.
- Do not claim tests, builds, image pushes, or cluster deployments passed unless they were actually run.
- Preserve the `dev` branch; do not force-push, reset, or delete existing history as part of this rebuild without explicit instruction.

---

## Legacy implementation reference (inherited from `dev`)

The sections below document the implementation that existed when `dev_v2` was branched. They are retained as historical reference only. They are **not** the v2 architecture contract. RAG, GitHub MCP Server, LangGraph workflow details, old tool behaviours, and old installation instructions must not be assumed to be enabled or retained in v2. Update or replace these sections as the clean implementation is built.

---

A Python-based Kubernetes operations agent built around:

**LLM decides; workflow controls; MCP executes; RAG informs.**

## Repository layout

- `build/ai-agent/`: Python AI Agent application and its Docker build context (FastAPI, LangGraph, Groq client, MCP client, RAG client).
- `build/mcp-servers/`: Kubernetes and GitHub MCP server source and Docker build contexts.
- `build/rag/`: RAG service Docker build contexts.
- `charts/common/`: shared services such as Valkey.
- `charts/mcp-servers/mcp-server/k8s/`: standalone Kubernetes MCP Server chart.
- `charts/mcp-servers/mcp-server/github/`: standalone GitHub MCP Server chart.
- `charts/rag/charts/`: RAG umbrella chart and its components.
- `charts/ai-agent/`: AI Agent umbrella chart and API subchart.

## Build the Python AI Agent

Run from the repository root. The final argument selects `build/ai-agent` as the Docker build context, so its `.dockerignore` is applied:

```bash
docker build -f build/ai-agent/Dockerfile -t ashishkumar256/ai-agent:dev build/ai-agent
```

The image contains the Python FastAPI service. Push it to the registry used by your Kubernetes nodes before enabling the AI Agent Helm subchart.

## Run the API

For local development:

```bash
cd build/ai-agent
python -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
```

The API accepts requests at `POST /v1/agent/run`. It retrieves runbook chunks from RAG, obtains tool definitions from the configured MCP servers, and lets the Groq model select and call those tools. The response includes execution evidence.

```json
{"request":"Inspect the cluster and report available StorageClasses."}
```

The agent uses a LangGraph workflow to alternate between model reasoning and MCP tool execution. It does not impose a fixed maximum number of reasoning/tool iterations: when the model requests another tool, the workflow executes the approved action and returns the result to the model so it can decide what to do next. The workflow finishes when the model responds without requesting another tool, or when execution cannot continue.

The stateless `POST /v1/agent/run` endpoint cannot collect interactive approval, so tools that require approval are not executed through that endpoint. Use the stateful WebSocket endpoint for interactive operations and approvals.

### Interactive WebSocket session

Connect to the Agent API (NodePort `30900` in the local cluster):

```bash
websocat ws://localhost:30900/ws/chat
```

Send a JSON message:

```json
{"message":"List the Kubernetes namespaces."}
```

When an MCP action requires approval, the server sends an action/tool preview and waits on the same WebSocket connection. Reply with raw `y` to approve or `n` to reject; do not wrap the approval response in JSON. The agent receives the tool result and continues its reasoning in that same session. Read-only diagnostic tools in the configured auto-approval allowlist do not prompt for approval.

There is intentionally no fixed iteration ceiling. The workflow continues through model reasoning and MCP tool execution until one of the following terminal conditions is reached:

1. **Requested outcome achieved and validated:** the agent performs the relevant read-only checks (such as resource readiness, events, logs, or application-level validation) and has evidence that the requested outcome is healthy. Applying a manifest or receiving a successful API response alone is not sufficient.
2. **No useful next action is available:** the model has no further relevant tool action to take and returns its conclusion.
3. **A required tool fails and recovery is not possible:** the agent may inspect the failure and try a safe, relevant recovery action. If no safe recovery path remains, it must explain the blocker and what is still incomplete.
4. **The user rejects an approval request:** rejection is enforced by the LangGraph workflow as a hard stop. The rejected action is not executed, remaining actions in that same tool-call batch are skipped, and the model is not given another opportunity to work around the rejection.
5. **Information or a decision is required from the user:** the agent stops tool execution and asks a clear, specific question rather than guessing.

The workflow enforces the approval-rejection stop programmatically. The other completion and blocker decisions are guided by the agent instructions and the model's assessment of tool results; they are not independent guarantees that the model will always recognize every condition correctly. This is an unbounded workflow, not a guarantee of progress: a model may repeatedly request ineffective actions. Monitor long-running sessions and disconnect them if necessary. Always review the execution trace and verify the relevant resource and application health before treating an operational task as complete.

## Kubernetes diagnostic evidence

For Pod-focused investigations, the agent is instructed to request Pod-specific events and related-resource events in the same initial tool-call batch. The workflow executes independent observational MCP calls concurrently; approval-gated operations keep their existing approval flow.

- `get_pod_events` returns events for the exact Pod.
- `get_pod_related_events` follows controller owner references (for example Pod → ReplicaSet → Deployment or Pod → Job → CronJob) and collects events for directly referenced PVCs and the assigned Node.
- `get_pod_logs` scans a bounded recent log tail and returns only diagnostic matches (errors, warnings, exceptions, common failure signals) plus adjacent context. Output line count, line length, and total response size are bounded. No matches do not prove health.
- `get_resource_events` supports further event investigation by exact resource kind/name and optional namespace.

These are starting preferences, not a fixed troubleshooting playbook. The LLM remains free to request logs, broader events, or other resource diagnostics whenever the task or evidence warrants them.

The MCP client prefers `structuredContent` when available instead of appending both structured and text representations of the same tool result, avoiding duplicate payloads in the LLM context.

## Local NodePort allocation

| Stack | Service | NodePort |
|---|---|---:|
| Common | Valkey | 30635 |
| MCP | Kubernetes MCP | 30701 |
| MCP | GitHub MCP | 30702 |
| RAG | Retrieval API | 30800 |
| RAG | Parser | 30801 |
| RAG | Chunker | 30802 |
| RAG | Embedder | 30803 |
| RAG | Distiller | 30804 |
| RAG | Qdrant HTTP | 30805 |
| RAG | Qdrant gRPC | 30806 |
| RAG | Chroma | 30807 |
| AI Agent | Agent API | 30900 |

These assignments are within Kubernetes' default NodePort range (30000–32767). Check the target cluster for existing allocations before installation; conflicts have not yet been checked.

## Credentials

The GitHub MCP and RAG retrieval charts create Kubernetes Secrets from credentials passed at install/upgrade time. The AI Agent reads its Groq key from its own Kubernetes Secret. Do not commit token values to Git.

**Credential handling note:** Helm stores supplied values in its release records. Protect access to Helm release Secrets and avoid exposing credentials through shell history or process arguments.

## Kubernetes MCP permissions

For this learning/POC phase, Kubernetes MCP is intentionally bound to the built-in `cluster-admin` ClusterRole. This is highly privileged; use it only in a trusted development cluster.

## Install order

Install the common stack and RAG stack in the same namespace initially. RAG expects the common Valkey Service at `rag-cache:6379`.

```bash
helm dependency build charts/common
helm dependency build charts/ai-agent
helm dependency build charts/rag/charts

helm upgrade --install common charts/common --namespace ai --create-namespace
```

Deploy both MCP servers through the local umbrella chart, following the same layout as the RAG platform. The child charts are maintained in this repository; no external chart repository is used:

```bash
helm dependency build charts/mcp-servers

helm upgrade --install mcp-servers charts/mcp-servers \
  --namespace ai --create-namespace \
  --set-string kubernetes-mcp-server.image.repository=ashishkumar256/kubernetes-mcp-server \
  --set-string kubernetes-mcp-server.image.tag=dev \
  --set-string github-mcp-server.image.tag=dev \
  --set-string github-mcp-server.credentials.githubToken="$GITHUB_TOKEN"
```

Each child chart can also be installed independently from `charts/mcp-servers/charts/kubernetes-mcp-server` or `charts/mcp-servers/charts/github-mcp-server`.

Install RAG using the credential values documented in its charts. Build and push the Python Agent image before enabling the AI Agent chart:

```bash
helm upgrade --install ai-agent charts/ai-agent \
  --namespace ai \
  --set agent-api.enabled=true \
  --set-string agent-api.credentials.groqApiKey="$GROQ_API_KEY"
```

The Agent MCP client currently expects Streamable HTTP endpoints at the configured `/mcp` URLs. Confirm that the deployed Kubernetes and GitHub MCP POC servers expose that transport and route; adapt the client transport if they use SSE or another endpoint.
