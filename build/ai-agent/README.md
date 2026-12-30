# AI Agent (Python)

The AI Agent is implemented in Python. It uses FastAPI for the HTTP API, **LangGraph for workflow orchestration**, Groq's OpenAI-compatible chat-completions API for reasoning, the official MCP Python SDK for Kubernetes/GitHub tool calls, and the existing RAG retrieval API for runbook context.

## Architecture

The orchestration graph currently follows this path:

```text
START
  |
Retrieve RAG context
  |
Call Groq LLM with discovered MCP tools
  |
  +---- LLM requests tools ----> Execute MCP tools ----+
  |                                                    |
  +<---------------------------------------------------+
  |
  +---- No tool call / iteration limit
  |
Finalize response
  |
 END
```

- **Groq LLM** interprets the request and selects tools when needed.
- **LangGraph** controls workflow order, state transitions and the bounded tool loop.
- **RAG** supplies runbook context; it does not execute operations.
- **MCP** exposes Kubernetes and GitHub operations and executes selected tools.
- The workflow records tool execution evidence; the LLM must not claim success without tool confirmation.

MCP connections and tool definitions are initialized for each request. The graph is currently compiled in-process without a persistent checkpointer. Durable conversation/workflow recovery, human approval gates and dedicated infrastructure workflows are planned follow-up work.

## Local development

Python 3.11+ is required.

From the repository root:

```bash
cd build/ai-agent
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

The source files live directly in this directory. The Dockerfile assembles them into the `app` Python package expected by the imports.

Build the container from the repository root:

```bash
docker build -f build/ai-agent/Dockerfile -t ashishkumar256/ai-agent:dev build/ai-agent
```

Submit a request to `POST /v1/agent/run`:

```json
{"request":"Inspect the cluster and report available StorageClasses."}
```

## Current implementation scope

Implemented:
- FastAPI request and health endpoints.
- LangGraph workflow for RAG retrieval, LLM reasoning, bounded MCP tool execution and final response.
- Groq chat-completions client with function/tool calling.
- MCP Streamable HTTP client for Kubernetes and GitHub servers.
- RAG retrieval through the existing `POST /ask` endpoint, requesting chunks without a second LLM answer.
- Tool execution evidence in the API response.

Not implemented yet:
- Dedicated Kubernetes deployment/troubleshooting workflow state machines.
- Manifest generation and schema/server-side validation.
- Approval policies and destructive-operation gates.
- Persistent graph checkpointer and restart recovery.
- GitHub commit/push workflow.
- Automated integration and end-to-end tests.

These will be added as explicit workflow nodes and subgraphs, rather than hiding the complete orchestration inside one large prompt.

## Configuration

All runtime configuration is environment-based. In Kubernetes, the Groq key is read from the Secret mounted through the AI Agent Helm chart. MCP and RAG URLs default to in-cluster Service DNS; override them through Helm values when necessary.

The current MCP adapter expects Streamable HTTP endpoints at the configured URLs. Confirm that both deployed MCP servers expose this transport at `/mcp`; if the POC servers use SSE or another route, configure/adapt the transport before deployment.

## Security

The Kubernetes MCP server currently has cluster-admin permissions in this development POC. The agent is therefore highly privileged. Run it only in a trusted development cluster and do not expose its API publicly without authentication and network restrictions.
