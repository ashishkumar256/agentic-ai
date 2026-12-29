# Agentic AI Platform

A Kubernetes-hosted agent platform built around the principle:

**LLM decides; workflow controls; MCP executes; RAG informs.**

## Repository layout

- `src/ai-agent/`: AI Agent application source.
- `build/`: Docker build contexts.
- `charts/common/`: shared services such as Valkey.
- `charts/mcp-servers/`: Kubernetes and GitHub MCP server umbrella chart.
- `charts/rag/charts/`: existing RAG umbrella chart and its components.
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

NodePorts must be checked against the target cluster before installation. Kubernetes defaults to the 30000–32767 range.

## Credentials

Create the Secrets in the namespace where the corresponding Helm releases will run. Do not place token values in Helm values files or commit them to Git.

```bash
kubectl create secret generic github-mcp-server-credentials \
  --namespace ai --from-literal=githubToken="$GITHUB_TOKEN"

kubectl create secret generic rag-groq-credentials \
  --namespace ai --from-literal=GROQ_API_KEY="$GROQ_API_KEY"

kubectl create secret generic ai-agent-credentials \
  --namespace ai --from-literal=GROQ_API_KEY="$GROQ_API_KEY"
```

The GitHub MCP, RAG retrieval, and AI Agent charts consume these pre-created Secrets through `secretKeyRef`. Their Helm values contain only Secret names and key names.

## Kubernetes MCP permissions

The Kubernetes MCP chart grants read-only cluster discovery and namespaced workload permissions only for namespaces listed under `rbac.namespaces`. Its initial workload policy deliberately has no delete permission and does not allow reading/listing Secret data. Add permissions or namespaces deliberately as workflows expand.

The default target namespace is `middleware`; ensure it exists before installing the MCP chart. The release namespace may be different from the target workload namespace.

## Install

Install the common stack and RAG stack into the same namespace initially, so the RAG default Redis URL (`redis://rag-cache:6379/0`) resolves through Kubernetes service DNS. If you use different namespaces, override `global.redisUrl` with the Valkey service's fully qualified DNS name.

Build chart dependencies before installing umbrella charts:

```bash
helm dependency build charts/common
helm dependency build charts/mcp-servers
helm dependency build charts/ai-agent
helm dependency build charts/rag/charts
```

The AI Agent subchart is disabled by default until its image is available. The RAG chart uses the common Valkey service by default; set `valkey.enabled=true` in the RAG values only when running RAG without the common stack.
