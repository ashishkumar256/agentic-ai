# AI Agent (Python)

The AI Agent uses FastAPI for HTTP and WebSocket APIs, **LangGraph for workflow orchestration**, Groq for reasoning, the official MCP Python SDK for Kubernetes/GitHub tool calls, and RAG retrieval for runbook context.

## Architecture

```text
Terminal / API client
        |
        v
AI Agent (FastAPI + LangGraph + Groq)
        |                  |
        v                  v
   RAG retrieval       MCP Gateway
                           |
                    Active MCP servers
                    (Kubernetes / GitHub)
```

- **Groq LLM** interprets the request and selects tools.
- **LangGraph** controls workflow order, state transitions and the bounded tool loop.
- **RAG** supplies runbook context; it does not execute operations.
- **MCP** exposes only the servers enabled through Helm values and executes selected tools.
- The agent records tool execution evidence and does not claim success without tool confirmation.

## Active MCP server configuration

Control which MCP servers the agent connects to using `config.activeMcpServers` in `charts/orchestrator-agent/values.yaml`.

The default configuration enables Kubernetes only:

```yaml
config:
  activeMcpServers:
    - kubernetes
```

Enable both Kubernetes and GitHub when needed:

```yaml
config:
  activeMcpServers:
    - kubernetes
    - github
```

You can also override the list during deployment:

```bash
helm upgrade --install orchestrator-agent ./charts/orchestrator-agent \
  --namespace ai \
  --set-json 'config.activeMcpServers=["kubernetes"]'
```

Supported names are `kubernetes` and `github`. The gateway connects to and discovers tools only from the listed servers. An unknown name, duplicate name, or empty list fails fast with a clear configuration error. URLs for each server remain independently configurable through `config.kubernetesMcpUrl` and `config.githubMcpUrl`.

## Interactive WebSocket terminal

The WebSocket endpoint provides an interactive terminal workflow similar to the reference MCP AI Agent. It maintains conversation history for the lifetime of one WebSocket connection. A reconnect starts a fresh conversation.

Connect directly from the local Kubernetes NodePort:

```bash
websocat ws://localhost:30900/ws/chat
```

Send one JSON request at a time:

```json
{"message":"Inspect the cluster and list available StorageClasses."}
```

For operations requiring approval, the server sends a readable action summary, safe tool arguments, and an approval prompt:

```text
[Action: 1] Review the requested apply_manifest operation.
[Tool: kubernetes__apply_manifest, Arguments: {"resources":[...]}]
Approve this action? [y/n]:
```

Reply directly on the same WebSocket connection:

```text
y
```

The agent then executes the MCP tool and streams the result:

```text
[Action: 1, Status: completed, Result: "..."]
[Agent] ...
[Final: All Request(s) have been executed.]
```

Reply `n` to reject an action. A rejected tool is not executed or retried; the rejection is returned to the LLM so it can explain the outcome or continue safely. The next user message can refer to earlier messages in the same connection.

Every MCP tool requires explicit approval except the passive diagnostic/readiness tools `get_pod_events`, `get_pod_logs`, and `wait_for_deployment_ready`. Approval previews redact credential-like fields and summarize Kubernetes manifests rather than displaying manifest contents.

## HTTP API

The stateless `POST /v1/agent/run` endpoint remains available for requests that do not need interactive tool approval. Tools requiring approval are not executed through this endpoint; use `/ws/chat` for interactive operations.

## Local development

Python 3.11+ is required.

From the repository root:

```bash
cd build/orchestrator-agent
python -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
export GROQ_API_KEY="..."
export GROQ_MODEL="openai/gpt-oss-120b"
export ACTIVE_MCP_SERVERS='["kubernetes"]'
export KUBERNETES_MCP_URL="http://localhost:30701/mcp"
export GITHUB_MCP_URL="http://localhost:30702/mcp"
export RAG_BASE_URL="http://localhost:30800"
uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
```

Build the container from the repository root:

```bash
docker build -f build/orchestrator-agent/Dockerfile -t ashishkumar256/orchestrator-agent:dev build/orchestrator-agent
```

## Current implementation scope

Implemented:
- HTTP health and agent-run endpoints.
- Stateful WebSocket conversation endpoint at `/ws/chat`.
- Interactive per-tool approval over the same WebSocket connection.
- Step-by-step MCP tool progress and result messages.
- LangGraph workflow for RAG retrieval, Groq reasoning, bounded MCP tool execution and final response.
- Configurable MCP server selection through Helm values.
- MCP Streamable HTTP client for Kubernetes and GitHub.
- Tool execution evidence in the HTTP response and WebSocket workflow.

The LangGraph graph is compiled in-process without a persistent checkpointer. Conversation history is held in memory for the lifetime of the WebSocket connection; reconnecting or restarting the pod does not recover it.

## Security

The Kubernetes MCP server has broad permissions in this development POC. The agent is highly privileged. Keep the API on a trusted network and do not expose it publicly without authentication and network restrictions. Approval is an execution safeguard, not a substitute for RBAC or API authentication.
