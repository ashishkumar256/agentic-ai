import asyncio
import json
import logging
import yaml
from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, Field
from app.agent import Agent
from app.config import settings
from app.mcp_client import MCPConnection

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("orchestrator-agent")
agent = Agent() if settings.groq_api_key else None

class RunRequest(BaseModel):
    message: str = Field(min_length=1, max_length=settings.max_message_chars)

app = FastAPI(title="Orchestrator Agent", version="2.0.0")


def _trim_history(history: list[dict], max_messages: int) -> list[dict]:
    """Trim only at user-turn boundaries so assistant tool_calls keep their tool results."""
    if len(history) <= max_messages:
        return history
    starts = [i for i, item in enumerate(history) if item.get("role") == "user"]
    while len(history) > max_messages and len(starts) > 1:
        history = history[starts[1]:]
        starts = [i for i, item in enumerate(history) if item.get("role") == "user"]
    return history


@app.get("/health/live")
async def live():
    return {"status": "ok", "service": "orchestrator-agent"}

@app.get("/health/ready")
async def ready():
    if not settings.groq_api_key:
        raise HTTPException(503, "GROQ_API_KEY is not configured")
    if settings.rag_enabled:
        if agent.rag is None:
            raise HTTPException(503, "RAG is enabled but RAG_URL is not configured")
        try:
            await agent.rag.check_ready()
        except Exception as exc:
            raise HTTPException(503, "RAG service is unavailable or not ready") from exc
    try:
        async with MCPConnection() as mcp:
            return {"status":"ready","mcp":"connected","discovered_tools":len(mcp.tools),
                    "rag":"connected" if settings.rag_enabled else "disabled"}
    except Exception as exc:
        logger.exception("service_unavailable service=kubernetes-mcp operation=readiness_check endpoint_host=%s error_type=%s", settings.kubernetes_mcp_url.split("://")[-1].split("/")[0], type(exc).__name__)
        raise HTTPException(503, "Kubernetes MCP is unavailable or its tool schemas are invalid") from exc

@app.post("/v1/agent/run")
async def run(request: RunRequest):
    if not settings.groq_api_key:
        raise HTTPException(503, "GROQ_API_KEY is not configured")
    try:
        async with MCPConnection() as mcp:
            answer, executions, _ = await agent.run(request.message, mcp)
        incomplete=answer.startswith(("Stopped because", "Execution incomplete:")) or any(not x["success"] for x in executions)
        return {"status": "incomplete" if incomplete else "completed",
                "answer": answer, "tool_executions": executions}
    except Exception as exc:
        logger.exception("agent_request_failed service=orchestrator-agent operation=http_agent_run error_type=%s reason=%s", type(exc).__name__, str(exc))
        raise HTTPException(502, f"Agent execution failed: {type(exc).__name__}: {exc}") from exc

@app.websocket("/ws/chat")
async def chat(ws: WebSocket):
    await ws.accept()
    if not settings.groq_api_key:
        await ws.send_json({"error": "GROQ_API_KEY is not configured"})
        await ws.close(code=1011)
        return

    history = []
    pending = None

    async def approve(tool, args, step):
        nonlocal pending
        # Validate Kubernetes YAML before asking the user to approve it.
        # This prevents malformed model-generated manifests from reaching MCP.
        if tool == "apply_manifest":
            manifest = args.get("manifest") if isinstance(args, dict) else None
            if not isinstance(manifest, str) or not manifest.strip():
                raise ValueError("apply_manifest requires a non-empty manifest string")
            try:
                documents = list(yaml.safe_load_all(manifest))
            except yaml.YAMLError as exc:
                raise ValueError(f"Manifest is not valid YAML; no action was submitted for approval: {exc}") from exc
            if not documents or any(not isinstance(document, dict) for document in documents):
                raise ValueError("Manifest must contain one or more YAML object documents")

        pending = asyncio.get_running_loop().create_future()
        await ws.send_text(json.dumps({
            "type": "approval_required",
            "step": step,
            "tool": tool,
            "arguments": args,
        }, ensure_ascii=False))
        await ws.send_text("Approve this action? [y/n]:")
        return await pending

    async def progress(event):
        if event["type"] == "tool_started":
            tool = event["tool"]
            args = event.get("arguments") or {}
            if tool in ("wait_for_statefulset", "wait_for_deployment"):
                kind = "StatefulSet" if tool == "wait_for_statefulset" else "Deployment"
                await ws.send_text(
                    f"[Status] Starting live {kind} polling for "
                    f"{args.get('namespace', 'unknown')}/{args.get('name', 'unknown')}..."
                )
            else:
                await ws.send_text(f"[Status] Executing {tool}...")
        elif event["type"] == "tool_progress":
            tool = event.get("tool")
            args = event.get("arguments") or {}
            kind = "StatefulSet" if tool == "wait_for_statefulset" else "Deployment"
            poll = event.get("progress", "?")
            total = event.get("total")
            poll_label = f"Poll {poll}/{total}" if total is not None else f"Poll {poll}"
            namespace = args.get("namespace", "unknown")
            name = args.get("name", "unknown")
            details = event.get("message") or "Replica status updated"
            await ws.send_text(
                f"[Status] {poll_label} · {kind} {namespace}/{name} · {details}"
            )
        elif event["type"] == "tool_finished":
            status = "completed" if event["success"] else "failed"
            tool = event.get("tool")
            if tool in ("wait_for_statefulset", "wait_for_deployment"):
                # MCP text content may wrap the JSON tool result in a singleton
                # array/string. Unwrap only for the concise completion status;
                # preserve the original result in the Action frame below.
                try:
                    payload = json.loads(event.get("result") or "null")
                    for _ in range(3):
                        if isinstance(payload, list) and len(payload) == 1:
                            payload = payload[0]
                        if isinstance(payload, str):
                            payload = json.loads(payload)
                            continue
                        break
                    if isinstance(payload, dict):
                        kind = "StatefulSet" if tool == "wait_for_statefulset" else "Deployment"
                        args = event.get("arguments") or {}
                        identity = (
                            f"{kind} {args.get('namespace', 'unknown')}/"
                            f"{args.get('name', 'unknown')}"
                        )
                        # Normally each poll arrives live through MCP progress
                        # notifications. If the transport/server did not deliver
                        # any notifications, replay the recorded real poll history
                        # so the UI still shows every check after the waiter returns.
                        poll_history = payload.get("poll_history") or []
                        if event.get("progress_count", 0) == 0:
                            for record in poll_history:
                                poll = record.get("poll", "?")
                                elapsed = record.get("elapsed_seconds", 0)
                                ready = record.get("ready_replicas", 0)
                                desired = record.get("desired_replicas", 0)
                                updated = record.get("updated_replicas", 0)
                                current = record.get("current_replicas")
                                available = record.get("available_replicas")
                                generation = record.get("generation", 0)
                                observed = record.get("observed_generation", 0)
                                counts = f"ready={ready}/{desired}"
                                if current is not None:
                                    counts += f", current={current}/{desired}"
                                if available is not None:
                                    counts += f", available={available}/{desired}"
                                counts += f", updated={updated}"
                                reason = record.get("reason", "ReadinessPending")
                                decision = record.get("decision", "continue")
                                await ws.send_text(
                                    f"[Status] {identity} · Poll {poll} · {elapsed:.2f}s · "
                                    f"{counts} · generation={observed}/{generation} · "
                                    f"decision={decision} ({reason})"
                                )
                        waited = payload.get("waited_seconds", payload.get("elapsed_seconds"))
                        outcome = payload.get("status", "finished")
                        if isinstance(waited, (int, float)):
                            await ws.send_text(
                                f"[Status] {identity} {outcome} after {waited:.2f}s."
                            )
                except (TypeError, ValueError, json.JSONDecodeError):
                    pass
            await ws.send_text(f"[Action: {event['step']}, Status: {status}, Result: {event['result']}]")
        elif event["type"] == "task_plan":
            await ws.send_text("[Tasks] " + json.dumps({
                "overview": event.get("overview", ""),
                "tasks": event.get("tasks", []),
            }, ensure_ascii=False))
        elif event["type"] == "final":
            await ws.send_text("[Agent] " + event["message"])

    try:
        while True:
            raw = await ws.receive_text()
            try:
                payload = json.loads(raw)
                request = payload.get("message") if isinstance(payload, dict) else None
                if not isinstance(request, str) or not request.strip():
                    raise ValueError('Send JSON: {"message":"..."}')
                if len(request) > settings.max_message_chars:
                    raise ValueError(f"Message exceeds {settings.max_message_chars} characters")
            except Exception as exc:
                await ws.send_json({"error": str(exc)})
                continue

            async def execute_turn():
                async with MCPConnection() as mcp:
                    return await agent.run(request, mcp, history, approve, progress)

            task = asyncio.create_task(execute_turn())
            # Keep the socket reader active while the agent is awaiting approval.
            # The agent task and reader are coordinated through the pending Future.
            reader = None
            try:
                while not task.done():
                    reader = asyncio.create_task(ws.receive_text())
                    done, _ = await asyncio.wait({task, reader}, return_when=asyncio.FIRST_COMPLETED)
                    if reader in done:
                        vote = reader.result().strip().lower()
                        if pending is not None and not pending.done():
                            if vote in {"y", "yes"}:
                                pending.set_result(True)
                                pending = None
                            elif vote in {"n", "no"}:
                                pending.set_result(False)
                                pending = None
                            else:
                                await ws.send_text("Please reply y or n.")
                        else:
                            await ws.send_text("No approval is pending; wait for the current request to finish.")
                    else:
                        reader.cancel()
                        try:
                            await reader
                        except asyncio.CancelledError:
                            pass
                answer, executions, turn_messages = await task
                # agent.run returns the complete OpenAI-compatible transcript,
                # including tool_calls and their matching tool results. Keep it
                # for the next user turn instead of saving only user/final text.
                history = _trim_history(
                    [item for item in turn_messages
                     if item.get("role") in {"user", "assistant", "tool"}],
                    settings.max_history_messages,
                )
                failed = sum(1 for item in executions if not item["success"])
                incomplete = (
                    answer.startswith(("Stopped because", "Execution incomplete:"))
                    or failed > 0
                )
                if answer.startswith("Awaiting user input:"):
                    # Clarification is an input request, not an execution outcome.
                    # The next user message resumes the original request from history.
                    await ws.send_text("[Input] " + answer.removeprefix("Awaiting user input:").strip())
                elif answer.startswith("Execution incomplete: The requested change was not executed."):
                    await ws.send_text("[Final: incomplete; requested state change was not executed.]")
                elif answer.startswith("Execution incomplete: The change was applied, but"):
                    await ws.send_text("[Final: incomplete; change applied but end state was not verified.]")
                elif incomplete and not executions:
                    await ws.send_text("[Final: incomplete; requested operation was not executed.]")
                else:
                    status = "incomplete" if incomplete else "completed"
                    await ws.send_text(
                        f"[Final: {status}; {failed} action(s) failed, were rejected, or were not executed.]"
                    )
            except WebSocketDisconnect:
                task.cancel()
                raise
            except Exception as exc:
                logger.exception("agent_request_failed service=orchestrator-agent operation=websocket_agent_turn error_type=%s reason=%s", type(exc).__name__, str(exc))
                await ws.send_json({"error": f"{type(exc).__name__}: {exc}"})
    except WebSocketDisconnect:
        logger.info("WebSocket disconnected")
