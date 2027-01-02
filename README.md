# Agentic AI Platform — v2

A clean rebuild of the Kubernetes operations agent. The first milestone contains only:

1. **Orchestrator Agent**
2. **Kubernetes MCP Server**

> **Core principle:** LLM decides; orchestrator coordinates; MCP executes; Kubernetes provides facts.

## Current status

- **Working branch:** `dev_v2`
- **Source:** `build/orchestrator-agent` and `build/mcp-servers/k8s` were rebuilt from clean source.
- **Active integrations:** Kubernetes MCP only.
- **Optional integrations:** RAG can be enabled or disabled per Orchestrator deployment and can run in-cluster or externally. GitHub MCP remains disabled by default.
- **Validation status:** source and Helm configuration have been committed, but automated tests, Python compilation, image builds, Helm rendering and live-cluster tests have not yet been run from this environment.

## Architecture

```text
User
  |
  v
Orchestrator Agent
  |-- understand outcome and constraints
  |-- split into minimum meaningful tasks
  |-- discover relevant MCP tools and schemas
  |-- gather independent facts in one batch
  |-- plan / re-plan from observed state
  |-- execute with approval and safety controls
  |-- evaluate errors and choose recovery tools
  |-- verify requested end state
  |
  v
Kubernetes MCP Server
  |
  v
Kubernetes API
```

The LLM chooses tools and recovery actions from the discovered tool definitions and observed results. The orchestrator controls the execution boundary: schema validation, approval, execution budgets, and rejection handling. Kubernetes MCP owns Kubernetes API calls, resource ownership resolution, input validation, and concise results.

### Planning and execution contract

1. Understand the requested outcome and constraints.
2. Split the request internally into the minimum useful outcome-oriented tasks. Do not create artificial micro-tasks.
3. Discover the tools relevant to the request.
4. Gather independent read-only information together in a single model tool-call batch where possible.
5. Reuse prior turns' actual tool calls, arguments, results and manifests. Follow-up requests must not rediscover facts already established by successful operations.
6. Re-plan from prior evidence plus genuinely missing facts; do not execute a plan based on assumptions.
7. Execute dependency-aware actions. If a model response mixes reads and mutations, the orchestrator performs the reads first and defers mutations for a new model decision.
8. Execute at most one state-changing operation per model decision. The LLM must evaluate its result before choosing another mutation.
9. On failure, return compact error evidence to the LLM. The LLM chooses the next diagnostic or recovery tool; there is no fixed Kubernetes troubleshooting sequence. Repeated identical workload diagnostics within one request reuse the first successful result.
10. Verify the requested outcome with targeted reads after the mutation. A mutation request cannot be reported completed when no state-changing tool ran or when no subsequent read verified the end state.

The task split and plan are currently prompt-guided rather than stored as a separate typed task graph. This is an intentional first implementation boundary; a typed plan should be introduced only if tests demonstrate that it improves reliability.

## System prompt principles

The prompt is provider- and MCP-server-agnostic. It does not encode a fixed Kubernetes workflow. It directs the model to:

- select tools using their descriptions and input schemas;
- gather independent facts in parallel;
- use actual tool results as the source of truth;
- re-plan when the state or an error changes the assumptions;
- avoid repeated unchanged observations and large irrelevant output;
- never bypass approval or retry an exactly rejected action;
- verify outcomes rather than treating a successful API call as proof of success.

Future RAG results are reference context only. They must never override live state, tool schemas, or safety rules.

## Kubernetes MCP tool catalogue

### Targeted getters

Use `get_<resource>` when the resource identity is known.

| Tool | Purpose |
|---|---|
| `get_ns(name)` | Check one namespace; returns `<name> ns exists` or `<name> ns does not exist`. |
| `get_pod(name, namespace)` | Inspect one Pod, its container states, restarts, node and owner chain. |
| `get_deploy(name, namespace)` | Inspect one Deployment's rollout status. |
| `get_sts(name, namespace)` | Inspect one StatefulSet's rollout status, governing Service name, pod selector and container ports. |
| `get_ds(name, namespace)` | Inspect one DaemonSet's rollout status. |
| `get_rs(name, namespace)` | Inspect one ReplicaSet. |
| `get_job(name, namespace)` | Inspect one Job. |
| `get_cronjob(name, namespace)` | Inspect one CronJob. |
| `get_svc(name, namespace)` | Inspect one Service's type, cluster IP, ports, selector and ready/not-ready endpoints. |
| `get_pvc(name, namespace)` | Inspect one PVC. |
| `get_pv(name)` | Inspect one PV. |
| `get_storage_class(name)` | Inspect one StorageClass. |
| `get_node(name)` | Inspect one Node. |
| `get_cm(name, namespace)` | Return ConfigMap metadata and key names, never values. |

### Discovery-only list operations

Use `list_<resource>` only when identity is unknown and discovery is necessary.

- `list_storage_class()`: discover StorageClasses when no class is specified or inferable.
- `list_node(label_selector?, limit?)`: discover Nodes, optionally filtered by labels.
- `list_pod(namespace, label_selector?, field_selector?, limit?)`: discover Pods only within a known namespace, with bounded results.

Do not list every namespace, Pod, or workload when the request identifies a specific resource.

### Workload and diagnostic tools

- `get_workload_pods(kind, name, namespace)`: find Pods belonging to one Deployment, StatefulSet, DaemonSet, Job or CronJob. Ownership is resolved through Kubernetes owner-reference UIDs, including Deployment → ReplicaSet → Pod and CronJob → Job → Pod.
- `get_workload_diagnostics(kind, name, namespace, tail_lines?)`: in one targeted call, gather workload status, only its owned Pods, Pod Events, referenced PVC status, and bounded logs for unhealthy Pods. Healthy Pod logs are omitted to save tokens.
- `get_pod_logs(name, namespace, container?, tail_lines?, previous?)`: fetch logs directly for a named Pod. The default tail is bounded; returned log text is capped.
- `get_resource_events(kind, name, namespace)`: fetch events for the exact resource kind and name.
- `apply_manifest(manifest)`: validate and server-side apply YAML/JSON documents. This is state-changing and requires interactive approval.

A direct request for a named Pod's logs or events should invoke the corresponding tool directly; it must not trigger an unrelated discovery workflow. For workload validation, inspect the named workload and its owned Pods, then request only relevant Pod logs/events when the status indicates a problem.

## Safety and approval

- `get_*` and `list_*` are treated as read-only in this initial Kubernetes tool contract.
- Other tools require explicit `y` / `n` approval through `/ws/chat`.
- The stateless HTTP endpoint refuses state-changing calls because it cannot collect interactive approval.
- An exactly rejected action is not retried.
- The orchestrator executes one mutation per model decision and returns the result before allowing another mutation.
- The current Kubernetes MCP chart grants cluster-admin for this proof-of-concept. This is intentionally broad and must be replaced with least-privilege RBAC before production use.

For future MCP servers, replace name-prefix side-effect inference with explicit MCP annotations or a central tool policy registry.

## Token discipline

- Return pinpoint status, not whole-cluster output.
- Resolve Pod ownership inside Kubernetes MCP; do not make the LLM correlate all Pods.
- Bound Pod logs, list results, events, tool results and conversation history. Oversized tool results are wrapped in a valid JSON truncation envelope rather than cut mid-JSON.
- Prefer structured results over duplicated text renderings.
- Validate tool arguments against discovered JSON Schemas before MCP execution.
- Drop explicit null values for optional non-nullable arguments; reject invalid required values.
- Tool catalog discovery currently happens per request. Persistent caching and dynamic per-call tool filtering are deferred until correctness and token usage can be measured.

## Repository layout

```text
build/
  orchestrator-agent/
    app/
      agent.py
      config.py
      main.py
      mcp_client.py
      prompts.py
    tests/
    Dockerfile
    requirements.txt
  mcp-servers/
    k8s/
      server.py
      tests/
      Dockerfile
      requirements.txt
  rag/                       # retained; not connected in v2 yet

charts/
  orchestrator-agent/        # standalone chart for exactly one service
  mcp-servers/
    charts/
      k8s-mcp-server/
      github-mcp-server/      # disabled by default in v2
  rag/                       # retained for later re-enablement
```

## Configuration

Orchestrator environment:

| Variable | Default |
|---|---|
| `GROQ_API_KEY` | required |
| `GROQ_BASE_URL` | `https://api.groq.com/openai/v1` |
| `GROQ_MODEL` | `openai/gpt-oss-120b` |
| `KUBERNETES_MCP_URL` | `http://k8s-mcp-server:8001/mcp` |
| `MAX_TOOL_ROUNDS` | `20` |
| `MAX_TOOL_RESULT_CHARS` | `6000` |
| `MAX_HISTORY_MESSAGES` | `24` |

The Kubernetes MCP server uses in-cluster credentials when running in Kubernetes and local kubeconfig otherwise.

RAG environment: `RAG_ENABLED` defaults to `false`; when enabled, `RAG_URL` points to a RAG service implementing `POST /ask` and `GET /health/ready`. `RAG_TIMEOUT_SECONDS` defaults to `30`, and `RAG_TOP_K` defaults to `5`.

## Service connection diagnostics

The Orchestrator Agent identifies failed integrations in server logs using the service and operation (for example, `groq/chat_completion` or `kubernetes-mcp/connect_and_discover_tools`). Diagnostics include endpoint host, elapsed time, configured timeout where relevant, exception type and reason. Credentials and authorization headers are not logged. The original exception is preserved so DNS failures, refused connections, timeouts and HTTP response errors remain distinguishable. RAG uses the same diagnostic format with `service=rag`. When disabled, no RAG client is constructed and no RAG connection is attempted. When enabled, readiness checks and retrieval use the configured RAG endpoint; failures are surfaced rather than silently bypassed.

## Build and deploy

Build the two images from their dedicated clean contexts:

```bash
docker build -t ashishkumar256/k8s-mcp-server:dev -f build/mcp-servers/k8s/Dockerfile build/mcp-servers/k8s
docker build -t ashishkumar256/orchestrator-agent:dev -f build/orchestrator-agent/Dockerfile build/orchestrator-agent
docker push ashishkumar256/k8s-mcp-server:dev
docker push ashishkumar256/orchestrator-agent:dev
```

Deploy only Kubernetes MCP and the standalone Orchestrator Agent chart:

```bash
helm dependency build charts/mcp-servers
helm upgrade --install mcp-servers charts/mcp-servers --namespace ai --create-namespace
helm upgrade --install orchestrator-agent charts/orchestrator-agent --namespace ai --set-string credentials.groqApiKey="$GROQ_API_KEY"
```

- Kubernetes MCP NodePort: `30701` (service port `8001`, container port `8000`).
- Orchestrator Agent NodePort: `30900`.
- Orchestrator readiness checks the Groq key and discovers/validates the Kubernetes MCP tool catalogue.
- WebSocket: `ws://localhost:30900/ws/chat`.
- GitHub MCP chart is disabled by default.
- RAG is optional and disabled by default. It is deployed independently; the Orchestrator Agent does not install or manage the RAG stack.

The commands are documented but have not been executed here. Build, push, Helm lint/render, and cluster deployment remain to be verified.

## Tests and acceptance criteria

Run unit/contract tests from each source directory after installing its requirements and pytest:

```bash
cd build/orchestrator-agent
python -m pip install -r requirements.txt pytest
pytest -q
python -m compileall -q app

cd ../mcp-servers/k8s
python -m pip install -r requirements.txt pytest
pytest -q
python -m compileall -q server.py
```

Then validate the charts:

```bash
helm lint charts/mcp-servers
helm lint charts/orchestrator-agent
helm template mcp-servers charts/mcp-servers --namespace ai
helm template orchestrator-agent charts/orchestrator-agent --namespace ai
```

End-to-end acceptance sequence:

1. Start the two services and connect using `websocat ws://localhost:30900/ws/chat`.
2. Check `middleware` using `get_ns`; verify the concise response.
3. List StorageClasses only when the requested class is unknown.
4. Inspect a named Deployment and StatefulSet.
5. Verify StatefulSet-owned Pods and inspect their statuses.
6. Fetch logs/events for a specifically named Pod directly.
7. Deploy Nginx with one replica and verify its readiness.
8. Deploy PostgreSQL with persistent storage; verify StatefulSet → Pod → PVC status.
9. Cause or reproduce a failure and verify the LLM chooses diagnostics/recovery from the actual error.
10. Verify approval, rejection, no rejected-action retry, and no HTTP mutation without approval.
11. Create a Service for an existing StatefulSet in a follow-up turn; confirm the original manifest selector and `serviceName` are reused without asking the user again, and verify the Service endpoints.
12. Confirm a mutation request that receives only a clarifying question and performs no mutation is reported as incomplete, never completed.
13. For a mutation request whose first model decision only calls a successful read-only prerequisite (for example, `get_ns`), confirm the orchestrator continues the same request and obtains the required mutation approval rather than ending the turn as incomplete.
14. Confirm a state-change request cannot be considered fulfilled by a task plan or prerequisite read alone; it must execute the requested mutation and verify the resulting state, or clearly stop for clarification, rejection, or a concrete execution blocker.
15. Ask for a missing namespace when checking a named workload without namespace; the turn must end as `awaiting_user_input`, not `completed`. Keep the WebSocket open, accept the namespace in the next user message, resume the original status request from conversation history, and return the actual workload status.
16. Confirm a clarification reply is not treated as a new unrelated request and the same missing-detail question is not repeated.
17. Confirm the UI shows a **TASKS** card before each planned tool batch, uses **INPUT** for clarification prompts, and retains **AGENT RESPONSE** for final responses.
18. Submit a multi-document manifest and confirm each resource receives a separate approval card and API operation; rejecting one resource must stop later documents.
19. Confirm every create operation requires approval, including dedicated `create_*` MCP tools and resources submitted through `apply_manifest`.
13. Confirm responses stay targeted and bounded.

## Optional RAG integration

RAG is an independent service. The Orchestrator Agent supports a common HTTP contract, so the RAG service may be deployed in the same Kubernetes cluster, hosted externally, or omitted entirely. The Orchestrator chart never deploys RAG as a dependency.

Configure `charts/orchestrator-agent/values.yaml`:

```yaml
features:
  rag:
    enabled: false
rag:
  baseUrl: ""
  timeoutSeconds: 30
  topK: 5
```

- Disabled: no RAG client is created and no retrieval request or readiness probe is made.
- In-cluster: set `rag.baseUrl` to the RAG Service DNS URL, for example `http://rag-retrieval:8000`.
- External: set `rag.baseUrl` to the externally reachable HTTPS endpoint.
- Enabled RAG must implement `GET /health/ready` and `POST /ask` with `question`, `top_k`, `include_chunks`, and `generate_answer`; the response supplies `sources[].text` and optional source metadata.
- Retrieval failures are surfaced; the agent does not silently continue without context. Retrieved chunks are reference context only and never override live MCP results or safety rules.

Examples:

```bash
# No RAG (default)
helm upgrade --install orchestrator-agent charts/orchestrator-agent -n ai \
  --set-string credentials.groqApiKey="$GROQ_API_KEY" \
  --set features.rag.enabled=false

# In-cluster RAG
helm upgrade --install orchestrator-agent charts/orchestrator-agent -n ai \
  --set-string credentials.groqApiKey="$GROQ_API_KEY" \
  --set features.rag.enabled=true \
  --set-string rag.baseUrl=http://rag-retrieval:8000

# External RAG
helm upgrade --install orchestrator-agent charts/orchestrator-agent -n ai \
  --set-string credentials.groqApiKey="$GROQ_API_KEY" \
  --set features.rag.enabled=true \
  --set-string rag.baseUrl=https://rag.example.com
```
- **GitHub MCP:** re-enable later as an optional tool provider, discovered and selected only when relevant.
- Additional MCP servers should use the same discovery, schema validation, planning, approval, execution, error and result contracts. The orchestrator must not need a rewrite for each server.

## Development rules

- Work on `dev` unless explicitly instructed otherwise.
- Update this README in the same change whenever architecture, interfaces, status, commands, configuration or acceptance criteria change.
- Make coherent milestone commits; do not accumulate speculative patches.
- Never claim tests, builds, pushes or deployments passed unless they were actually executed.
- Preserve `dev` and its history.


## WebSocket Chat Client

The `chatbot` service is a lightweight, configurable browser WebSocket client. It is an independent API consumer: it does not call Groq, connect to MCP servers, or execute Kubernetes operations. The browser connects directly to a WebSocket endpoint entered in the UI. Nginx only serves the static frontend and health endpoint; it does not proxy Agent traffic.

The client currently implements the Orchestrator's existing text-frame contract:
- Send user messages as JSON with a `message` field.
- Display `[Tasks]` as a task list before executing each currently known task batch.
- Display `[Status]`, `[Action:]`, `[Agent]`, `[Input]`, and `[Final:]` text frames. Clarification requests use **INPUT**; final agent responses use **AGENT RESPONSE**.
- Display the approval payload and prompt, then send raw `y` or `n`. Each resource in a multi-document manifest receives its own approval card and is applied separately. Rejecting one resource stops the remaining resources in that manifest.
- Every non-read-only MCP operation, including dedicated `create_*` operations, requires explicit interactive approval.
- Keep the WebSocket open after a request completes so the same connection can carry further requests.
- Allow the user to connect to and disconnect from a configurable `ws://` or `wss://` endpoint.

This makes the endpoint configurable, but does not make every possible WebSocket protocol interchangeable. A different Agent provider must expose a compatible message contract or have a small adapter that translates its protocol. The UI cannot add approval, resume, or session-recovery capabilities that the upstream API does not provide.

### Build

Run the following from the repository root:

```bash
docker build -t ashishkumar256/chatbot:dev ./build/chatbot
docker push ashishkumar256/chatbot:dev
```

### Deploy

The standalone Helm chart exposes the static UI on NodePort `30901`:

```bash
helm upgrade --install chatbot ./charts/chatbot \
  --namespace ai --create-namespace \
  --set image.repository=ashishkumar256/chatbot \
  --set image.tag=dev_v2
```

Open `http://localhost:30901`. In the Agent WebSocket endpoint field, enter an address reachable from the browser, for example `ws://localhost:30900/ws/chat` when using the current local Orchestrator NodePort. For a remotely hosted Agent, enter its externally reachable `wss://` endpoint.

Important networking distinction: browser JavaScript cannot resolve Kubernetes-only service DNS names. If the Agent is only reachable inside the cluster, expose it through an appropriate ingress, gateway, load balancer, or a separately owned backend adapter. The UI no longer contains an Agent-specific Nginx reverse-proxy route.

### Protocol boundary

The UI and Agent are independently deployable, but they still need an agreed API contract. The current UI expects the message format listed above. For another team's Agent API, agree on request framing, response/event types, approval semantics, authentication, heartbeat behavior, reconnect/session recovery, and error handling. Prefer structured JSON events with request/session IDs for a new contract rather than relying on text prefixes.
