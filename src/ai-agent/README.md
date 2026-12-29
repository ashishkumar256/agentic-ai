# AI Agent application

This directory is reserved for the AI Agent application source.

The first implementation will provide the orchestration API and workflow runtime:
- request parsing and structured task planning
- RAG retrieval as an internal knowledge source
- Kubernetes and GitHub MCP client integrations
- validation, bounded retries, and execution evidence
- readiness/liveness endpoints used by the Helm chart

No application framework or runtime dependencies are selected in this scaffold yet. The chart is disabled by default until the application image is built and published.
