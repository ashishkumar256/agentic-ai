from app.mcp_client import normalize_arguments

def test_optional_null_is_omitted_when_not_nullable():
    schema={"type":"object","properties":{"name":{"type":"string"},"container":{"type":"string","default":""}},"required":["name"]}
    assert normalize_arguments(schema,{"name":"pod-a","container":None}) == {"name":"pod-a"}

def test_required_null_is_rejected():
    schema={"type":"object","properties":{"name":{"type":"string"}},"required":["name"]}
    try:
        normalize_arguments(schema,{"name":None})
    except Exception:
        return
    raise AssertionError("required null should fail validation")

def test_nullable_optional_value_is_preserved():
    schema={"type":"object","properties":{"value":{"type":["string","null"]}}}
    assert normalize_arguments(schema,{"value":None}) == {"value":None}

def test_tool_result_truncation_keeps_valid_json_and_respects_budget():
    import json
    from app.mcp_client import bounded_json
    result=bounded_json({"logs":"x"*5000},1000)
    parsed=json.loads(result)
    assert parsed["truncated"] is True
    assert parsed["original_chars"] > 1000
    assert len(result) <= 1000


def test_endpoint_host_does_not_include_credentials_or_path():
    from app.mcp_client import _endpoint_host
    assert _endpoint_host("http://user:secret@k8s-mcp-server:8001/mcp") == "k8s-mcp-server"


def test_workload_waiter_emits_each_completed_read_before_next_poll(monkeypatch):
    import asyncio
    import json
    from app.mcp_client import MCPConnection

    connection=object.__new__(MCPConnection)
    connection.schemas={
        "wait_for_statefulset":{
            "type":"object",
            "properties":{
                "name":{"type":"string"},
                "namespace":{"type":"string"},
                "interval_seconds":{"type":"integer"},
                "timeout_seconds":{"type":"integer"},
            },
            "required":["name","namespace"],
        }
    }
    snapshots=iter([
        {"kind":"StatefulSet","replicas":2,"ready_replicas":0,"current_replicas":1,
         "updated_replicas":1,"generation":1,"observed_generation":1,
         "partition":0,"update_strategy":"RollingUpdate","conditions":[]},
        {"kind":"StatefulSet","replicas":2,"ready_replicas":2,"current_replicas":2,
         "updated_replicas":2,"generation":1,"observed_generation":1,
         "partition":0,"update_strategy":"RollingUpdate","conditions":[]},
    ])

    async def fake_call(tool, arguments):
        assert tool == "get_sts"
        return json.dumps(next(snapshots))

    async def no_wait(_seconds):
        return None

    connection.call=fake_call
    monkeypatch.setattr(asyncio, "sleep", no_wait)
    progress=[]

    async def on_progress(event):
        progress.append(event)

    result=asyncio.run(connection.wait_for_workload(
        "wait_for_statefulset",
        {"name":"postgres","namespace":"middleware","interval_seconds":1,"timeout_seconds":5},
        on_progress,
    ))
    payload=json.loads(result)
    assert payload["status"] == "Ready"
    assert payload["poll_count"] == 2
    assert [item["progress"] for item in progress] == [1, 2]
    assert "ready=0/2" in progress[0]["message"]
    assert "ready=2/2" in progress[1]["message"]
