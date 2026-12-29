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

Create Kubernetes Secrets before installing charts. GitHub and Groq credentials are read from existing Secrets; Helm values must contain only Secret names and key names, never token values.

## Kubernetes MCP permissions

The Kubernetes MCP chart grants read-only cluster discovery and namespaced workload permissions only for namespaces listed under `rbac.namespaces`. Add permissions or namespaces deliberately as workflows expand.

## Install

Build chart dependencies before installing umbrella charts:

```bash
helm dependency build charts/common
helm dependency build charts/mcp-servers
helm dependency build charts/ai-agent
helm dependency build charts/rag/charts
```

The AI Agent subchart is disabled by default until its image is available. The RAG chart uses the common Valkey service by default; set `valkey.enabled=true` in the RAG values only when running RAG without the common stack.
