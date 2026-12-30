import json
import logging

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect

from app.agent.engine import AUTO_APPROVE_TOOLS, SYSTEM_PROMPT, AgentEngine
from app.config import settings
from app.models import AgentRunRequest, AgentRunResponse

logging.basicConfig(level="INFO")
logger = logging.getLogger("orchestrator-agent")

app = FastAPI(title="Agentic AI API", version="0.2.0")
engine = AgentEngine()


@app.get("/health/live")
async def health_live():
    return {"status": "ok", "service": settings.app_name}


@app.get("/health/ready")
async def health_ready():
    if not settings.groq_api_key:
        raise HTTPException(status_code=503, detail="GROQ_API_KEY is not configured")
    return {"status": "ready", "service": settings.app_name}


@app.post("/v1/agent/run", response_model=AgentRunResponse)
async def run_agent(request: AgentRunRequest):
    try:
        # Mutating tools are denied on this stateless endpoint because it cannot
        # collect an interactive approval. Use /ws/chat for tool execution.
        answer, executions = await engine.run(request.request)
        status = "completed" if not answer.startswith("Stopped because") else "incomplete"
        return AgentRunResponse(status=status, answer=answer, tool_executions=executions)
    except Exception as exc:
        logger.exception("Agent HTTP request failed")
        raise HTTPException(status_code=502, detail=f"Agent execution failed: {type(exc).__name__}: {exc}") from exc


@app.websocket("/ws/chat")
async def websocket_chat(websocket: WebSocket):
    """Interactive, stateful terminal chat; conversation history lasts for this socket."""
    await websocket.accept()

    if not settings.groq_api_key:
        await websocket.send_json({"error": "GROQ_API_KEY is not configured"})
        await websocket.close(code=1011)
        return

    conversation: list[dict] = [{"role": "system", "content": SYSTEM_PROMPT}]

    approval_pending = False

    async def request_approval(qualified_tool: str, safe_arguments: dict, step: int) -> bool:
        nonlocal approval_pending
        approval_pending = True
        await websocket.send_text(f"[Action: {step}] Review the requested {qualified_tool} operation.")
        await websocket.send_text(
            "[Tool: " + qualified_tool + ", Arguments: "
            + json.dumps(safe_arguments, ensure_ascii=False, default=str) + "]"
        )
        await websocket.send_text("Approve this action? [y/n]:")

        try:
            while True:
                response = (await websocket.receive_text()).strip().lower()
                if response in {"y", "yes"}:
                    await websocket.send_text("[Status] Approval received. Executing the requested MCP tool...")
                    return True
                if response in {"n", "no"}:
                    await websocket.send_text("[Status] Rejection received. The MCP tool will not be executed.")
                    return False
                await websocket.send_text("Please reply with y or n.")
        finally:
            approval_pending = False

    async def send_progress(event: dict) -> None:
        event_type = event.get("type")
        if event_type == "step_started":
            if event.get("tool") not in AUTO_APPROVE_TOOLS:
                # The approval callback prints the action and tool preview.
                return
            await websocket.send_text(
                f"[Action: {event.get('step')}] "
                f"[Tool: {event.get('server')}__{event.get('tool')}, Arguments: "
                + json.dumps(event.get("arguments", {}), ensure_ascii=False, default=str) + "]"
            )
        elif event_type in {"step_completed", "step_failed"}:
            status = "completed" if event_type == "step_completed" else "failed"
            await websocket.send_text(
                f"[Action: {event.get('step')}, Status: {status}, Result: "
                + json.dumps(event.get("result", ""), ensure_ascii=False, default=str) + "]"
            )
        elif event_type == "final_response":
            await websocket.send_text("[Agent] " + str(event.get("response", "")))
        elif event_type == "status":
            await websocket.send_text("[Status] " + str(event.get("message", "")))

    try:
        while True:
            raw_payload = await websocket.receive_text()
            if not raw_payload.strip():
                continue
            if raw_payload.strip().lower() in {"y", "yes", "n", "no"}:
                await websocket.send_text(
                    "No approval is currently pending. Send a JSON request: "
                    '{"message":"your request"}'
                )
                continue
            try:
                payload = json.loads(raw_payload)
            except json.JSONDecodeError:
                await websocket.send_json({"error": 'Invalid JSON. Send {"message":"your request"}.'})
                continue
            if not isinstance(payload, dict):
                await websocket.send_json({"error": 'Send a JSON object containing a "message" field.'})
                continue

            user_message = payload.get("message")
            if not isinstance(user_message, str) or not user_message.strip():
                await websocket.send_json({"error": 'The "message" field must be a non-empty string.'})
                continue
            if len(user_message) > 12000:
                await websocket.send_json({"error": "Message is too long; maximum is 12000 characters."})
                continue

            try:
                answer, executions = await engine.run(
                    user_message,
                    messages=conversation,
                    approval_handler=request_approval,
                    progress_handler=send_progress,
                )
                failed = [execution for execution in executions if not execution.success]
                if failed:
                    await websocket.send_text(
                        f"[Final: Request completed with {len(failed)} action(s) not executed or failed. "
                        "Review the tool results before considering the request complete.]"
                    )
                else:
                    await websocket.send_text("[Final: Request processing completed.]")
            except WebSocketDisconnect:
                raise
            except Exception as exc:
                logger.exception("WebSocket agent turn failed")
                await websocket.send_json({
                    "error": f"Agent execution failed: {type(exc).__name__}: {exc}"
                })
    except WebSocketDisconnect:
        logger.info("WebSocket client disconnected")
