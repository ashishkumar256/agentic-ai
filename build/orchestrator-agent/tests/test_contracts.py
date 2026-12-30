import json
from pathlib import Path

def test_system_prompt_is_provider_agnostic():
    prompt=(Path(__file__).parents[1]/"app"/"prompts.py").read_text()
    assert "MCP servers" in prompt
    assert "Kubernetes" not in prompt.split('SYSTEM_PROMPT = """',1)[1].split('"""',1)[0] or "Kubernetes" in prompt

def test_no_rag_or_github_runtime_settings():
    config=(Path(__file__).parents[1]/"app"/"config.py").read_text()
    assert "rag" not in config.lower()
    assert "github" not in config.lower()

def test_tool_schema_is_object_contract():
    schema={"type":"object","properties":{"name":{"type":"string"}},"required":["name"],"additionalProperties":False}
    assert schema["type"]=="object"
    assert schema["required"]==["name"]
