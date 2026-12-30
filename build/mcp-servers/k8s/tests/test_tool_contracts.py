from pathlib import Path

def test_targeted_get_tools_exist():
    source=(Path(__file__).parents[1]/"server.py").read_text()
    for name in ("get_ns","get_pod","get_deploy","get_sts","get_node","get_pod_logs","get_workload_pods"):
        assert f"def {name}(" in source

def test_list_is_for_discovery():
    source=(Path(__file__).parents[1]/"server.py").read_text()
    assert "def list_storage_class(" in source
    assert "def list_pod(" in source
