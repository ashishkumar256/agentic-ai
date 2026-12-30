import json
import logging
from contextlib import asynccontextmanager
from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, Field
from app.agent import Agent
from app.config import settings
from app.mcp_client import MCPConnection

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("orchestrator-agent")
agent = Agent() if settings.groq_api_key else None

class RunRequest(BaseModel):
    message: str = Field(min_length=1, max_length=12000)

@asynccontextmanager
async def lifespan(app: FastAPI):
    yield

app = FastAPI(title="Orchestrator Agent", version="2.0.0", lifespan=lifespan)

@app.get("/health/live")
async def live():
    return {"status": "ok", "service": "orchestrator-agent"}

@app.get("/health/ready")
async def ready():
    if not settings.groq_api_key:
        raise HTTPException(503, "GROQ_API_KEY is not configured")
    return {"status": "ready", "mcp": "configured"}

@app.post("/v1/agent/run")
async def run(request: RunRequest):
    if not settings.groq_api_key:
        raise HTTPException(503, "GROQ_API_KEY is not configured")
    try:
        async with MCPConnection() as mcp:
            answer, executions, _ = await agent.run(request.message, mcp)
        return {"status": "completed" if all(x["success"] for x in executions) else "incomplete",
                "answer": answer, "tool_executions": executions}
    except Exception as exc:
        logger.exception("Agent request failed")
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
        pending = asyncio.get_running_loop().create_future()
        await ws.send_text(f"[Action: {step}] Review {tool}")
        await ws.send_text("[Tool: " + tool + ", Arguments: " + json.dumps(args, ensure_ascii=False) + "]")
        await ws.send_text("Approve this action? [y/n]:")
        return await pending

    async def progress(event):
        if event["type"] == "tool_started":
            await ws.send_text(f"[Status] Executing {event['tool']}...")
        elif event["type"] == "tool_finished":
            await ws.send_text(f"[Action: {event['step']}, Status: {'completed' if event['success'] else 'failed'}, Result: {event['result']}]")
        elif event["type"] == "final":
            await ws.send_text("[Agent] " + event["message"])

    import asyncio
    try:
        while True:
            raw = await ws.receive_text()
            if pending is not None and not pending.done():
                vote = raw.strip().lower()
                if vote in {"y", "yes"}:
                    pending.set_result(True)
                    pending = None
                    continue
                if vote in {"n", "no"}:
                    pending.set_result(False)
                    pending = None
                    continue
                await ws.send_text("Please reply y or n.")
                continue
            try:
                payload = json.loads(raw)
                request = payload.get("message") if isinstance(payload, dict) else None
                if not isinstance(request, str) or not request.strip():
                    raise ValueError('Send JSON: {"message":"..."}')
            except Exception as exc:
                await ws.send_json({"error": str(exc)})
                continue
            try:
                async with MCPConnection() as mcp:
                    answer, executions, updated = await agent.run(request, mcp, history, approve, progress)
                # Keep bounded user/assistant history only; tool transcripts are
                # run-local so large logs do not accumulate between turns.
                history = (history + [{"role":"user","content":request},{"role":"assistant","content":answer}])[-settings.max_history_messages:]
                await ws.send_text("[Final: Request processing completed.]")
            except WebSocketDisconnect:
                raise
            except Exception as exc:
                logger.exception("WebSocket request failed")
                await ws.send_json({"error": f"{type(exc).__name__}: {exc}"})
    except WebSocketDisconnect:
        logger.info("WebSocket disconnected")
