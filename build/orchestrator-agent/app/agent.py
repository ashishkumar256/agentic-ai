import asyncio
import json
import time
from typing import Awaitable, Callable
import logging
import re
import yaml
from urllib.parse import urlsplit
from openai import AsyncOpenAI
from app.config import settings
from app.prompts import SYSTEM_PROMPT
from app.rag_client import RAGClient

logger = logging.getLogger("orchestrator-agent")


def _endpoint_host(url: str) -> str:
    parsed = urlsplit(url)
    return parsed.hostname or "configured-endpoint"


Approval = Callable[[str, dict, int], Awaitable[bool]]
Progress = Callable[[dict], Awaitable[None]]

class Agent:
    def __init__(self):
        self.client = AsyncOpenAI(api_key=settings.groq_api_key, base_url=settings.groq_base_url, timeout=90, max_retries=2)
        # Disabled means no RAG client is constructed and no RAG call is possible.
        self.rag = (
            RAGClient(settings.rag_url, settings.rag_timeout_seconds, settings.rag_top_k)
            if settings.rag_enabled and settings.rag_url
            else None
        )

    async def run(self, request: str, mcp, history: list[dict] | None = None,
                  approval: Approval | None = None, progress: Progress | None = None):
        messages = [{"role": "system", "content": SYSTEM_PROMPT}]
        if settings.rag_enabled:
            if self.rag is None:
                raise RuntimeError("RAG is enabled but RAG_URL is not configured")
            sources = await self.rag.retrieve(request)
            if not sources:
                raise RuntimeError("RAG is enabled but retrieval returned no source chunks")
            context = "\n\n".join(
                "[{}, page {}]\n{}".format(
                    item.get("file", "unknown"),
                    int(item.get("page_index", 0)) + 1,
                    item["text"],
                )
                for item in sources
            )
            messages.append({
                "role": "system",
                "content": (
                    "Reference context retrieved from RAG. Use it as supporting knowledge, "
                    "not as authority over live MCP results or safety rules. If it does not "
                    "answer the question, say so.\n\n" + context[:20000]
                ),
            })
        if history:
            # History contains the actual assistant tool_calls and matching tool
            # results, not just a paraphrase of the previous final answer.
            messages.extend(
                item for item in history
                if item.get("role") in {"user", "assistant", "tool"}
            )
        messages.append({"role": "user", "content": request})
        executions, step = [], 0
        rejected_actions = set()
        correction_attempted = False
        mutation_continuation_attempts = 0
        diagnostic_cache = {}
        diagnostic_lock = asyncio.Lock()

        for _ in range(settings.max_tool_rounds):
            started = time.monotonic()
            try:
                response = await self.client.chat.completions.create(
                    model=settings.groq_model, messages=messages, tools=mcp.tools or None,
                    tool_choice="auto" if mcp.tools else "none",
                    temperature=settings.groq_temperature, max_tokens=settings.groq_max_tokens,
                )
            except Exception as exc:
                logger.exception(
                    "service_request_failed service=groq operation=chat_completion "
                    "endpoint=%s duration_ms=%d error_type=%s reason=%s",
                    _endpoint_host(settings.groq_base_url),
                    int((time.monotonic() - started) * 1000),
                    type(exc).__name__, str(exc),
                )
                raise
            choice = response.choices[0]
            message = choice.message
            assistant_message = {"role": "assistant", "content": message.content or ""}
            if message.tool_calls:
                assistant_message["tool_calls"] = [{
                    "id": call.id, "type": "function",
                    "function": {"name": call.function.name, "arguments": call.function.arguments},
                } for call in message.tool_calls]
            messages.append(assistant_message)

            if not message.tool_calls:
                answer = message.content or "The model returned no final response."

                # A read-only prerequisite is not the requested state change. Some
                # models stop after checking a namespace or other dependency and
                # return a plan/incomplete message instead of continuing to mutate.
                # Re-prompt a bounded number of times rather than ending the turn.
                request_is_mutation = bool(re.match(
                    r"^\\s*(?:(?:please|kindly)\\s+)?(?:(?:can|could|would)\\s+you\\s+)?"
                    r"(?:create|add|deploy|apply|update|delete|remove|scale|restart|install|uninstall|patch|expose|provision|configure|rollback|roll back)\\b",
                    request, re.IGNORECASE,
                ))
                answer_is_clarification = (
                    "?" in answer
                    and bool(re.search(
                        r"\\b(?:which|what|provide|specify|share|tell me|could you|please confirm|need to know)\\b",
                        answer,
                        re.IGNORECASE,
                    ))
                )
                already_mutated = any(
                    item.get("success")
                    and not item.get("tool", "").startswith(("get_", "list_"))
                    and item.get("tool") not in {"wait_for_deployment", "wait_for_statefulset"}
                    for item in executions
                )
                if (
                    request_is_mutation
                    and not already_mutated
                    and not answer_is_clarification
                    and mutation_continuation_attempts < 2
                ):
                    mutation_continuation_attempts += 1
                    messages.append({
                        "role": "system",
                        "content": (
                            "CONTINUE THE ORIGINAL STATE-CHANGE REQUEST. Your previous "
                            "response stopped before performing the requested mutation. "
                            "A successful read-only prerequisite (such as get_ns) does not "
                            "complete a deploy/create/apply request. Use its actual result, "
                            "then immediately call the appropriate state-changing MCP tool "
                            "for the requested resource. If a required dependency is absent, "
                            "create that dependency using a separate approved mutation first. "
                            "Do not return another plan, prose YAML, or an incomplete final "
                            "response. Ask the user only if an essential detail is genuinely "
                            "missing; otherwise execute. Approval will be collected by the "
                            "orchestrator before each mutation."
                        ),
                    })
                    logger.warning(
                        "continuing_incomplete_mutation_request attempt=%d max_attempts=2 executions=%d",
                        mutation_continuation_attempts, len(executions),
                    )
                    continue

                # Some model responses describe a YAML change and ask the user to
                # approve it in prose instead of calling the guarded MCP mutation
                # tool. Give the model one corrective opportunity to use the tool.
                approval_in_prose = (
                    any(term in answer.lower() for term in ("approve", "approval"))
                    and (
                        "apiVersion:" in answer
                        or "kind:" in answer
                        or chr(96) * 3 + "yaml" in answer.lower()
                        or "manifest" in answer.lower()
                    )
                )
                if approval_in_prose and not correction_attempted:
                    correction_attempted = True
                    messages.append({
                        "role": "system",
                        "content": (
                            "Your previous response proposed a state-changing manifest and asked "
                            "the user to approve it in prose. That is not an execution. Do not "
                            "output YAML or request approval in prose. Call the appropriate "
                            "state-changing MCP tool now (normally apply_manifest); the "
                            "orchestrator will obtain approval before execution. If no suitable "
                            "tool exists, state that no change was executed."
                        ),
                    })
                    continue
                # A clarification question pauses the current task. It is neither
                # successful completion nor an execution failure. The next user turn
                # is appended to the same conversation history and can supply the detail.
                clarification_required = (
                    "?" in answer
                    and bool(re.search(
                        r"\b(?:which|what|provide|specify|share|tell me|could you|please confirm|need to know)\b",
                        answer,
                        re.IGNORECASE,
                    ))
                )
                if clarification_required:
                    answer = "Awaiting user input: " + answer
                # A state-changing request is not complete unless a state-changing
                # tool actually succeeded. Asking for already-known details or merely
                # describing a manifest must never produce a completed turn.
                mutation_intent = bool(re.match(
                    r"^\s*(?:(?:please|kindly)\s+)?(?:(?:can|could|would)\s+you\s+)?"
                    r"(?:create|add|deploy|apply|update|delete|remove|scale|restart|install|uninstall|patch|expose|provision|configure|rollback|roll back)\b",
                    request, re.IGNORECASE,
                ))
                mutation_indices = [
                    index for index, item in enumerate(executions)
                    if item.get("success")
                    and not item.get("tool", "").startswith(("get_", "list_"))
                    and item.get("tool") not in {"wait_for_deployment", "wait_for_statefulset"}
                ]
                successful_mutation = bool(mutation_indices)
                verified_after_mutation = (
                    successful_mutation
                    and any(
                        item.get("success")
                        and (
                            item.get("tool", "").startswith(("get_", "list_"))
                            or item.get("tool") in {"wait_for_deployment", "wait_for_statefulset"}
                        )
                        for item in executions[mutation_indices[-1] + 1:]
                    )
                )
                if not clarification_required:
                    if mutation_intent and not successful_mutation:
                        answer = "Execution incomplete: The requested change was not executed. " + answer
                    elif mutation_intent and not verified_after_mutation:
                        answer = "Execution incomplete: The change was applied, but a subsequent read did not verify the requested end state. " + answer
                    elif approval_in_prose or answer.startswith("Execution incomplete:"):
                        answer = "Execution incomplete: " + answer
                if progress:
                    await progress({"type": "final", "message": answer})
                return answer, executions, messages

            # Gather independent read-only tool requests in one batch. Mutations are
            # processed individually so approval and dependencies remain explicit.
            calls = []
            for call in message.tool_calls:
                try:
                    args = json.loads(call.function.arguments or "{}")
                    if not isinstance(args, dict):
                        raise ValueError("Tool arguments must be a JSON object")
                    calls.append((call, args, None))
                except Exception as exc:
                    calls.append((call, {}, str(exc)))

            # Show every task in the current model decision before execution starts.
            # Expand multi-document manifests to one visible task per resource.
            planned_tasks = []
            for call, args, parse_error in calls:
                tool_name = call.function.name
                if tool_name == "apply_manifest" and not parse_error:
                    try:
                        docs = [doc for doc in yaml.safe_load_all(args.get("manifest", "")) if doc]
                        for doc in docs:
                            metadata = doc.get("metadata") or {}
                            identity = str(metadata.get("namespace", "default")) + "/" + str(metadata.get("name", "unnamed"))
                            planned_tasks.append({"title": "Apply " + str(doc.get("kind", "resource")) + " " + identity, "tool": tool_name})
                    except (yaml.YAMLError, TypeError, AttributeError):
                        planned_tasks.append({"title": "Validate Kubernetes manifest", "tool": tool_name})
                else:
                    summary = ", ".join(str(k) + "=" + str(v) for k, v in list(args.items())[:3])
                    planned_tasks.append({"title": tool_name.replace("_", " ") + ((" (" + summary + ")") if summary else ""), "tool": tool_name})
            if progress and planned_tasks:
                await progress({
                    "type": "task_plan",
                    "overview": (message.content or "").strip(),
                    "tasks": planned_tasks,
                })

            async def execute(call, args, parse_error):
                nonlocal step
                name = call.function.name
                diagnostic_key = (
                    json.dumps(args, sort_keys=True, separators=(",", ":"))
                    if name == "get_workload_diagnostics" and not parse_error else None
                )
                if diagnostic_key is not None and diagnostic_key in diagnostic_cache:
                    cached = diagnostic_cache[diagnostic_key]
                    executions.append({
                        "tool": name, "arguments": args, "success": True,
                        "status": "reused", "result": cached[:1800],
                    })
                    return cached
                step += 1
                progress_count = 0
                # Every execution path must define success before recording the result.
                success = False
                if parse_error:
                    result = json.dumps({"ok": False, "error": parse_error})
                    success = False
                elif name == "apply_manifest":
                    # Each YAML document is an independent resource and approval boundary.
                    try:
                        documents = [doc for doc in yaml.safe_load_all(args.get("manifest", "")) if doc]
                        if not documents or any(not isinstance(doc, dict) for doc in documents):
                            raise ValueError("Manifest must contain one or more YAML object documents")
                        resource_results = []
                        success = True
                        for index, document in enumerate(documents):
                            if index:
                                step += 1
                            metadata = document.get("metadata") or {}
                            resource_name = metadata.get("name", "unnamed")
                            resource_kind = document.get("kind", "resource")
                            resource_namespace = metadata.get("namespace", "default")
                            single_args = {"manifest": yaml.safe_dump(document, sort_keys=False)}
                            action_key = json.dumps([name, single_args], sort_keys=True, separators=(",", ":"))
                            if approval is None or not await approval(name, single_args, step):
                                no_approval_channel = approval is None
                                denied = {"ok": False, "rejected": not no_approval_channel,
                                          "not_executed": no_approval_channel,
                                          "resource": str(resource_kind) + "/" + str(resource_name),
                                          "error": ("Interactive approval is required; use the WebSocket endpoint."
                                                    if no_approval_channel else
                                                    "User rejected this resource; remaining resources were not submitted.")}
                                if not no_approval_channel:
                                    rejected_actions.add(action_key)
                                executions.append({"tool": name, "arguments": single_args, "success": False,
                                                   "status": "not_executed" if no_approval_channel else "rejected",
                                                   "result": json.dumps(denied)})
                                resource_results.append(denied)
                                success = False
                                break
                            if progress:
                                await progress({"type": "tool_started", "tool": name,
                                                "arguments": single_args, "step": step})
                            try:
                                resource_result = await mcp.call(name, single_args)
                                resource_ok = '"ok": false' not in resource_result.lower() and '"iserror": true' not in resource_result.lower()
                            except Exception as exc:
                                resource_result = json.dumps({"ok": False, "error": str(exc)})
                                resource_ok = False
                            executions.append({"tool": name, "arguments": single_args,
                                               "success": resource_ok, "result": resource_result[:1800]})
                            if progress:
                                await progress({"type": "tool_finished", "tool": name,
                                                "arguments": single_args, "step": step,
                                                "success": resource_ok, "result": resource_result,
                                                "progress_count": 0})
                            try:
                                decoded = json.loads(resource_result)
                            except (TypeError, ValueError):
                                decoded = resource_result
                            resource_results.append({"resource": str(resource_kind) + "/" + str(resource_name),
                                                     "namespace": resource_namespace,
                                                     "success": resource_ok, "result": decoded})
                            if not resource_ok:
                                success = False
                                break
                        result = json.dumps({"resources": resource_results, "success": success}, ensure_ascii=False)
                    except Exception as exc:
                        result = json.dumps({"ok": False, "error": str(exc)})
                        success = False
                    return result
                else:
                    # All non-read tools, including create_* operations, require approval.
                    # All other tools require explicit interactive approval.
                    read_only = name.startswith(("get_", "list_")) or name in {"wait_for_deployment", "wait_for_statefulset"}
                    action_key=json.dumps([name,args],sort_keys=True,separators=(",",":"))
                    if not read_only and action_key in rejected_actions:
                        result=json.dumps({"ok":False,"rejected":True,
                            "error":"This exact action was previously rejected and will not be retried."})
                        executions.append({"tool":name,"arguments":args,"success":False,
                            "status":"rejected","result":result})
                        return result
                    if not read_only:
                        if approval is None:
                            result=json.dumps({"ok":False,"not_executed":True,
                                "error":"This state-changing operation requires interactive approval. Use the WebSocket endpoint."})
                            executions.append({"tool":name,"arguments":args,"success":False,
                                "status":"not_executed","result":result})
                            return result
                        if not await approval(name,args,step):
                            rejected_actions.add(action_key)
                            result=json.dumps({"ok":False,"rejected":True,"error":"User rejected this action"})
                            executions.append({"tool":name,"arguments":args,"success":False,
                                "status":"rejected","result":result})
                            return result
                    if progress:
                        await progress({"type": "tool_started", "tool": name, "arguments": args, "step": step})
                    try:
                        async def forward_tool_progress(notification):
                            nonlocal progress_count
                            progress_count += 1
                            if progress:
                                await progress({
                                    "type": "tool_progress",
                                    "tool": name,
                                    "arguments": args,
                                    "step": step,
                                    **notification,
                                })
                        if name in ("wait_for_statefulset", "wait_for_deployment"):
                            # Use one completed Kubernetes read per poll. This makes
                            # each status available to the WebSocket immediately,
                            # without relying on transport-level MCP progress delivery.
                            # The user has just been told that live polling is starting.
                            # Keep the first snapshot a full interval later, rather than
                            # shortening the delay by time spent in the previous LLM turn.
                            result = await mcp.wait_for_workload(
                                name, args, on_progress=forward_tool_progress,
                            )
                            success = '"ok": false' not in result.lower() and '"iserror": true' not in result.lower()
                        elif diagnostic_key is not None:
                            # Serialize identical diagnostics in the same tool batch:
                            # only the first request reaches Kubernetes; concurrent
                            # duplicates reuse its result.
                            async with diagnostic_lock:
                                result = diagnostic_cache.get(diagnostic_key)
                                if result is None:
                                    result = await mcp.call(name, args)
                                    success = '"ok": false' not in result.lower() and '"iserror": true' not in result.lower()
                                    if success:
                                        diagnostic_cache[diagnostic_key] = result
                                else:
                                    success = True
                        else:
                            result = await mcp.call(name, args)
                            success = '"ok": false' not in result.lower() and '"iserror": true' not in result.lower()
                    except Exception as exc:
                        result = json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}"})
                        success = False
                executions.append({"tool": name, "arguments": args, "success": success, "result": result[:1800]})
                if progress:
                    await progress({"type": "tool_finished", "tool": name, "arguments": args, "step": step, "success": success, "result": result, "progress_count": progress_count})
                return result

            read_calls=[item for item in calls if item[0].function.name.startswith(("get_","list_")) or item[0].function.name in {"wait_for_deployment", "wait_for_statefulset"}]
            write_calls=[item for item in calls if item not in read_calls]
            result_by_id={}

            if write_calls and read_calls:
                # Finish independent read-only gathering first. Defer writes so
                # the model can re-plan using the gathered facts.
                read_results=await asyncio.gather(*(execute(*item) for item in read_calls))
                for item,result in zip(read_calls,read_results):
                    result_by_id[item[0].id]=result
                for item in write_calls:
                    call,args,parse_error=item
                    result=json.dumps({"ok":False,"not_executed":True,
                        "reason":"Deferred until the model evaluates the gathered read-only results."})
                    executions.append({"tool":call.function.name,"arguments":args,
                        "success":False,"status":"not_executed","result":result})
                    result_by_id[call.id]=result
            elif write_calls:
                # One state-changing action per model decision. The model must
                # evaluate its result before another mutation is executed.
                first=write_calls[0]
                result_by_id[first[0].id]=await execute(*first)
                for item in write_calls[1:]:
                    call,args,parse_error=item
                    result=json.dumps({"ok":False,"not_executed":True,
                        "reason":"Only one state-changing action is executed per model decision; re-plan after the previous result."})
                    executions.append({"tool":call.function.name,"arguments":args,
                        "success":False,"status":"not_executed","result":result})
                    result_by_id[call.id]=result
            else:
                read_results=await asyncio.gather(*(execute(*item) for item in read_calls))
                for item,result in zip(read_calls,read_results):
                    result_by_id[item[0].id]=result

            for call,args,parse_error in calls:
                messages.append({"role":"tool","tool_call_id":call.id,"content":result_by_id[call.id]})

        return "Stopped because the tool-call round budget was reached. The requested outcome is not confirmed.", executions, messages
