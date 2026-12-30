# GitHub MCP Server

This is the standalone child chart used by the `mcp-servers` umbrella chart.

## Install independently

```bash
helm upgrade --install github-mcp-server . \
  --namespace ai --create-namespace \
  --set-string credentials.githubToken="$GITHUB_TOKEN"
```

The chart creates a Kubernetes Secret and exposes the token to the container as `GITHUB_TOKEN`.

The default Service is NodePort `30702` on Service port `8082`.
