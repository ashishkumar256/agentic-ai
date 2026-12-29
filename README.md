# Agentic AI Platform

A Kubernetes-hosted agent platform built around the principle:

**LLM decides; workflow controls; MCP executes; RAG informs.**

## Repository layout

- `src/ai-agent/`: AI Agent application source.
- `build/`: Docker build contexts.
- `charts/common/`: shared services such as Valkey.
- `charts/mcp-servers/`: Kubernetes and GitHub MCP server umbrella chart.
- `charts/rag/charts/`: RAG umbrella chart and its components.
- `charts/ai-agent/`: AI Agent umbrella chart and API subchart.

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

The GitHub MCP and RAG retrieval charts create Kubernetes Secrets from credentials passed at install/upgrade time. Do not put tokens in committed values files.

Example (use environment variables populated securely in your shell):

```bash
helm upgrade --install mcp-servers charts/mcp-servers \
  --namespace ai --create-namespace \
  --set-string github-mcp-server.credentials.githubToken="$GITHUB_TOKEN"

helm upgrade --install rag charts/rag/charts \
  --namespace ai \
  --set-string rag-retrieval.credentials.groqApiKey="$GROQ_API_KEY"
```

When enabling the AI Agent chart, pass its Groq key in the same way:

```bash
helm upgrade --install ai-agent charts/ai-agent \
  --namespace ai \
  --set agent-api.enabled=true \
  --set-string agent-api.credentials.groqApiKey="$GROQ_API_KEY"
```

**Credential handling note:** Helm stores release configuration, including values supplied with `--set-string`, in its release records. Treat access to Helm release Secrets and shell history/process arguments as sensitive. For stronger secret isolation, create Kubernetes Secrets out-of-band and use an existing-Secret reference in a later hardening pass.

## Kubernetes MCP permissions

For this learning/Poc phase, Kubernetes MCP is intentionally bound to the built-in `cluster-admin` ClusterRole. This gives the agent cluster-wide permissions to inspect, create, update, patch, and delete resources while deployment and recovery workflows are being developed.

This is highly privileged. Run it only in a trusted development cluster. Replace it with workflow-specific least-privilege Roles/ClusterRoles before using it in a shared or production cluster.

## Install order

Install the common stack and RAG stack in the same namespace initially. RAG expects the common Valkey Service at `rag-cache:6379`.

```bash
helm dependency build charts/common
helm dependency build charts/mcp-servers
helm dependency build charts/ai-agent
helm dependency build charts/rag/charts

helm upgrade --install common charts/common --namespace ai --create-namespace
```

Install MCP and RAG using the credential examples above. The AI Agent subchart is scaffolded but disabled by default until its application image is available. Its chart defines the intended NodePort and service endpoints without selecting an application framework or pretending a runtime exists.

The RAG chart's embedded Valkey is disabled by default. Enable `valkey.enabled=true` only when running RAG without the common stack.
