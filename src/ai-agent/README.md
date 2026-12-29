# AI Agent (Python)

The AI Agent is implemented in Python. It uses FastAPI for the HTTP API, Groq's OpenAI-compatible chat-completions API for reasoning, the official MCP Python SDK for Kubernetes/GitHub tool calls, and the existing RAG retrieval API for runbook context.

## Local development

Python 3.11+ is required.

```bash
cd src/ai-agent
python -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
export GROQ_API_KEY="..."
export GROQ_MODEL="openai/gpt-oss-120b"
export KUBERNETES_MCP_URL="http://localhost:30701/mcp"
export GITHUB_MCP_URL="http://localhost:30702/mcp"
export RAG_BASE_URL="http://localhost:30800"
uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
```

Build the container from the repository root (the Dockerfile is kept under `build/`):

```bash
docker build -f build/ai-agent/Dockerfile -t ashishkumar256/ai-agent:dev .
```

Submit a request to `POST /v1/agent/run`:

```json
{"request":"Inspect the cluster and report available StorageClasses."}
```

The agent retrieves runbook chunks first, then exposes configured MCP tools to Groq. Tool calls are executed by the MCP servers, not by the LLM itself. The response includes a tool execution trace.

## Current implementation scope

Implemented:
- FastAPI request and health endpoints.
- Groq chat-completions client with function/tool calling.
- MCP Streamable HTTP client for Kubernetes and GitHub servers.
- RAG retrieval through the existing `POST /ask` endpoint, requesting chunks without a second LLM answer.
- Bounded tool-call iterations and execution evidence.

Not implemented yet:
- Dedicated Kubernetes deployment/troubleshooting workflow state machines.
- Manifest generation and schema/server-side validation.
- Approval policies and destructive-operation gates.
- GitHub commit/push workflow.
- Automated integration and end-to-end tests.

These will be added as explicit Python workflow modules, rather than hiding the complete orchestration inside one large prompt.

## Configuration

All runtime configuration is environment-based. In Kubernetes, the Groq key is read from the Secret mounted through the AI Agent Helm chart. MCP and RAG URLs default to in-cluster Service DNS; override them through Helm values when necessary.

The current MCP adapter expects Streamable HTTP endpoints at the configured URLs. Confirm that both deployed MCP servers expose this transport at `/mcp`; if the POC servers use SSE or another route, configure/adapt the transport before deployment.

## Security

The Kubernetes MCP server currently has cluster-admin permissions in this development POC. The agent is therefore highly privileged. Run it only in a trusted development cluster and do not expose its API publicly without authentication and network restrictions.
