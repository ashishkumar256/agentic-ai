from pydantic import BaseModel, Field


class AgentRunRequest(BaseModel):
    request: str = Field(min_length=3, max_length=12000)


class ToolExecution(BaseModel):
    server: str
    tool: str
    arguments: dict
    success: bool
    result: str


class AgentRunResponse(BaseModel):
    status: str
    answer: str
    tool_executions: list[ToolExecution]
