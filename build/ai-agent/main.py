from fastapi import FastAPI, HTTPException

from app.agent.engine import AgentEngine
from app.config import settings
from app.models import AgentRunRequest, AgentRunResponse

app = FastAPI(title="Agentic AI API", version="0.1.0")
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
        answer, executions = await engine.run(request.request)
        status = "completed" if not answer.startswith("Stopped because") else "incomplete"
        return AgentRunResponse(status=status, answer=answer, tool_executions=executions)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Agent execution failed: {type(exc).__name__}: {exc}") from exc
