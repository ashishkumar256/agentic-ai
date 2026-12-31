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
