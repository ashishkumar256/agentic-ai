# Agentic AI Platform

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
