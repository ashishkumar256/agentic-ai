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


    async def wait_for_workload(self, name: str, arguments: dict[str, Any], on_progress=None,
                                initial_delay_seconds: float | None = None) -> str:
        """Poll one workload through individual MCP reads and stream each result immediately."""
        import asyncio

        tool_schema = self.schemas.get(name)
        if tool_schema is None:
            raise ValueError(f"Tool '{name}' was not discovered from the connected MCP server")
        safe = normalize_arguments(tool_schema, arguments)
        namespace = safe.get("namespace")
        resource_name = safe.get("name")
        interval = safe.get("interval_seconds", 5)
        timeout = safe.get("timeout_seconds", 120)
        if not isinstance(interval, int) or not 1 <= interval <= 30:
            raise ValueError("interval_seconds must be between 1 and 30")
        if not isinstance(timeout, int) or not 1 <= timeout <= 120:
            raise ValueError("timeout_seconds must be between 1 and 120")

        is_statefulset = name == "wait_for_statefulset"
        read_tool = "get_sts" if is_statefulset else "get_deploy"
        kind = "StatefulSet" if is_statefulset else "Deployment"
        started = time.monotonic()
        deadline = started + timeout
        history = []
        total = max(1, (timeout + interval - 1) // interval)

        def decode(raw):
            value = json.loads(raw)
            for _ in range(4):
                if isinstance(value, list) and len(value) == 1:
                    value = value[0]
                if isinstance(value, str):
                    value = json.loads(value)
                    continue
                break
            return value

        # The first poll is scheduled interval_seconds after apply_manifest completes.
        # The caller subtracts time already spent emitting status and planning the waiter.
        # For standalone waiter calls, retain a full initial interval.
        initial_delay = interval if initial_delay_seconds is None else max(0.0, initial_delay_seconds)
        await asyncio.sleep(min(initial_delay, max(0, deadline - time.monotonic())))

        while True:
            raw = await self.call(read_tool, {"name": resource_name, "namespace": namespace})
            snapshot = decode(raw)
            if not isinstance(snapshot, dict) or snapshot.get("ok") is False or snapshot.get("exists") is False:
                elapsed = round(time.monotonic() - started, 2)
                return json.dumps({
                    "status": "NotFound", "ready": False, "terminal": True,
                    "namespace": namespace, "name": resource_name, "kind": kind,
                    "reason": "WorkloadNotFound", "elapsed_seconds": elapsed,
                    "waited_seconds": elapsed, "poll_count": len(history),
                    "poll_history": history, "detail": snapshot,
                }, ensure_ascii=False)

            poll = len(history) + 1
            elapsed = round(time.monotonic() - started, 2)
            desired = snapshot.get("replicas")
            desired = desired if isinstance(desired, int) else 1
            ready = snapshot.get("ready_replicas", 0) or 0
            current = snapshot.get("current_replicas")
            available = snapshot.get("available_replicas")
            updated = snapshot.get("updated_replicas", 0) or 0
            generation = snapshot.get("generation", 0) or 0
            observed = snapshot.get("observed_generation", 0) or 0
            conditions = snapshot.get("conditions") or []
            failure = None
            for condition in conditions:
                ctype = condition.get("type")
                cstatus = str(condition.get("status"))
                reason = condition.get("reason")
                message = str(condition.get("message") or "")
                if ctype == "Progressing" and cstatus == "False" and reason == "ProgressDeadlineExceeded":
                    failure = reason
                    break
                permanent_markers = (
                    "forbidden", "exceeded quota", "limitrange", "maximum memory",
                    "maximum cpu", "not permitted", "not allowed", "invalid",
                    "denied", "immutable",
                )
                if (ctype == "ReplicaFailure" and cstatus == "True" and reason == "FailedCreate"
                        and any(marker in message.lower() for marker in permanent_markers)):
                    failure = reason
                    break

            if is_statefulset:
                partition = snapshot.get("partition", 0) or 0
                strategy = snapshot.get("update_strategy", "RollingUpdate")
                expected_updated = None if strategy == "OnDelete" else max(desired - partition, 0)
                update_ok = strategy == "OnDelete" or updated >= expected_updated
                ready_now = observed >= generation and ready >= desired and (current or 0) >= desired and update_ok
            else:
                partition = None
                expected_updated = desired
                ready_now = (observed >= generation and ready >= desired
                             and (available or 0) >= desired and updated >= desired)

            timed_out = elapsed >= timeout
            decision = "break" if failure or ready_now or timed_out else "continue"
            reason = failure or ("ReplicaCountsSatisfied" if ready_now else ("Timeout" if timed_out else "ReadinessPending"))
            record = {
                "poll": poll, "elapsed_seconds": elapsed,
                "desired_replicas": desired, "ready_replicas": ready,
                "current_replicas": current, "available_replicas": available,
                "updated_replicas": updated, "expected_updated_replicas": expected_updated,
                "generation": generation, "observed_generation": observed,
                "decision": decision, "reason": reason,
            }
            history.append(record)
            details = (
                f"elapsed={elapsed:.2f}s, ready={ready}/{desired}"
                + (f", current={current}/{desired}" if current is not None else "")
                + (f", available={available}/{desired}" if available is not None else "")
                + (f", updated={updated}/{expected_updated}" if expected_updated is not None else f", updated={updated} (OnDelete)")
                + f", generation={observed}/{generation}, decision={decision} ({reason})"
            )
            if on_progress is not None:
                await on_progress({
                    "progress": poll, "total": total, "message": details,
                    "poll_record": record,
                })

            result = {
                "kind": kind, "name": resource_name, "namespace": namespace,
                "desired_replicas": desired, "ready_replicas": ready,
                "current_replicas": current, "available_replicas": available,
                "updated_replicas": updated, "expected_updated_replicas": expected_updated,
                "generation": generation, "observed_generation": observed,
                "conditions": conditions, "poll_count": poll,
                "interval_seconds": interval, "timeout_seconds": timeout,
                "elapsed_seconds": elapsed, "waited_seconds": elapsed,
                "poll_history": history,
            }
            if failure:
                result.update({"status": "Failed", "ready": False, "terminal": True, "reason": failure})
                return json.dumps(result, ensure_ascii=False)
            if ready_now:
                result.update({"status": "Ready", "ready": True, "terminal": True, "reason": f"{kind}Ready"})
                return json.dumps(result, ensure_ascii=False)
            if timed_out:
                result.update({"status": "TimedOut", "ready": False, "terminal": True, "reason": f"{kind}ReadinessTimeout"})
                return json.dumps(result, ensure_ascii=False)
            await asyncio.sleep(min(interval, max(0, deadline - time.monotonic())))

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
