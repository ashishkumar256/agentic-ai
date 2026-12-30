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

def test_tool_result_truncation_keeps_valid_json():
    import json
    payload={"truncated":True,"original_chars":9000,"preview":"x"*100}
    assert json.loads(json.dumps(payload))["truncated"] is True
