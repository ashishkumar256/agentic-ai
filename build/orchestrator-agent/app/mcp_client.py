import copy
import json
import logging
import time
from datetime import timedelta
from urllib.parse import urlsplit
from contextlib import AsyncExitStack
from typing import Any
from jsonschema import Draft202012Validator, SchemaError
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client
from app.config import settings

logger = logging.getLogger("orchestrator-agent")


def _endpoint_host(url: str) -> str:
    parsed = urlsplit(url)
    return parsed.hostname or "configured-endpoint"

def _allows_null(schema: dict) -> bool:
    if schema.get("nullable") is True:
        return True
    value_type=schema.get("type")
    if value_type == "null" or (isinstance(value_type,list) and "null" in value_type):
        return True
    for key in ("anyOf","oneOf"):
        if any(_allows_null(part) for part in schema.get(key,[]) if isinstance(part,dict)):
            return True
    return False

def normalize_arguments(schema: dict, arguments: dict[str, Any]) -> dict[str, Any]:
    """Drop explicit nulls for optional non-nullable properties, then validate the contract."""
    if not isinstance(arguments,dict):
        raise ValueError("Tool arguments must be a JSON object")
    normalized=dict(arguments)
    properties=schema.get("properties",{})
    required=set(schema.get("required",[]))
    for key,value in list(normalized.items()):
        prop=properties.get(key)
        if value is None and isinstance(prop,dict) and key not in required and not _allows_null(prop):
            normalized.pop(key)
    Draft202012Validator(schema).validate(normalized)
    return normalized

def _groq_schema(schema: dict) -> dict:
    """Remove presentation/default metadata recursively; retain the validation contract."""
    result=copy.deepcopy(schema)
    def clean(value):
        if isinstance(value,dict):
            for key in ("$schema","$id","title","default","examples"):
                value.pop(key,None)
            for child in value.values():
                clean(child)
        elif isinstance(value,list):
            for child in value:
                clean(child)
    clean(result)
    return result

def bounded_json(payload: Any, limit: int) -> str:
    rendered=json.dumps(payload,ensure_ascii=False,default=str)
    if len(rendered)<=limit:
        return rendered
    if limit<256:
        raise ValueError("Tool result character budget must be at least 256")
    return json.dumps({"truncated":True,"original_chars":len(rendered),
                       "preview":rendered[:limit//4]},ensure_ascii=False)

class MCPConnection:
    def __init__(self):
        self.stack=AsyncExitStack()
        self.session=None
        self.tools=[]
        self.schemas={}

    async def __aenter__(self):
        await self.stack.__aenter__()
        started = time.monotonic()
        try:
            read_stream,write_stream,_=await self.stack.enter_async_context(
                streamablehttp_client(settings.kubernetes_mcp_url,timeout=timedelta(seconds=settings.mcp_timeout_seconds))
            )
            self.session=await self.stack.enter_async_context(ClientSession(read_stream,write_stream))
            await self.session.initialize()
            discovered=await self.session.list_tools()
        except Exception as exc:
            logger.exception(
                "service_request_failed service=kubernetes-mcp operation=connect_and_discover_tools "
                "endpoint=%s timeout_seconds=%d duration_ms=%d error_type=%s reason=%s",
                _endpoint_host(settings.kubernetes_mcp_url), settings.mcp_timeout_seconds,
                int((time.monotonic() - started) * 1000), type(exc).__name__, str(exc),
            )
            await self.stack.aclose()
            raise
        for tool in discovered.tools:
            schema=tool.inputSchema or {"type":"object","properties":{}}
            if not isinstance(schema,dict) or schema.get("type")!="object":
                raise ValueError(f"MCP tool {tool.name} must expose an object input schema")
            try:
                Draft202012Validator.check_schema(schema)
            except SchemaError as exc:
                raise ValueError(f"MCP tool {tool.name} has an invalid input schema: {exc.message}") from exc
            self.schemas[tool.name]=schema
            self.tools.append({
                "type":"function",
                "function":{
                    "name":tool.name,
                    "description":(tool.description or "Kubernetes operation")[:1200],
                    "parameters":_groq_schema(schema),
                },
            })
        return self

    async def __aexit__(self,exc_type,exc,tb):
        await self.stack.aclose()

    async def call(self,name:str,arguments:dict[str,Any],on_progress=None)->str:
        schema=self.schemas.get(name)
        if schema is None:
            raise ValueError(f"Tool '{name}' was not discovered from the connected MCP server")
        safe_arguments=normalize_arguments(schema,arguments)
        started = time.monotonic()
        try:
            is_waiter = name in ("wait_for_statefulset", "wait_for_deployment")
            read_timeout = settings.mcp_waiter_timeout_seconds if is_waiter else None
            if on_progress is not None:
                async def handle_progress(progress_value, total, message):
                    await on_progress({
                        "progress": progress_value,
                        "total": total,
                        "message": message,
                    })
                result=await self.session.call_tool(
                    name, safe_arguments, read_timeout_seconds=timedelta(seconds=read_timeout) if read_timeout else None,
                    progress_callback=handle_progress,
                )
            else:
                result=await self.session.call_tool(
                    name, safe_arguments, read_timeout_seconds=timedelta(seconds=read_timeout) if read_timeout else None
                )
        except Exception as exc:
            logger.exception(
                "service_request_failed service=kubernetes-mcp operation=call_tool "
                "tool=%s endpoint=%s timeout_seconds=%d duration_ms=%d error_type=%s reason=%s",
                name, _endpoint_host(settings.kubernetes_mcp_url), read_timeout or settings.mcp_timeout_seconds,
                int((time.monotonic() - started) * 1000), type(exc).__name__, str(exc),
            )
            raise
        structured=getattr(result,"structuredContent",None)
        payload=structured if structured is not None else [
            getattr(item,"text",str(item)) for item in result.content
        ]
        if getattr(result,"isError",False):
            return bounded_json({"ok":False,"error":payload},settings.max_tool_result_chars)
        return bounded_json(payload,settings.max_tool_result_chars)
