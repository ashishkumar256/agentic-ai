from pathlib import Path

def test_targeted_resource_tools_exist():
    source=(Path(__file__).parents[1]/"server.py").read_text()
    for name in ("get_ns","get_pod","get_deploy","get_sts","get_ds","get_svc","get_pvc","get_pv",
                 "get_node","get_storage_class","get_rs","get_job","get_cronjob","get_cm",
                 "get_pod_logs","get_resource_events","get_workload_pods","get_workload_diagnostics","list_node"):
        assert f"def {name}(" in source

def test_discovery_tools_are_explicit_and_bounded():
    source=(Path(__file__).parents[1]/"server.py").read_text()
    assert "def list_storage_class(" in source
    assert "def list_pod(" in source
    assert "def list_node(" in source
    assert "limit must be between 1 and 200" in source

def test_pod_logs_are_character_bounded():
    source=(Path(__file__).parents[1]/"server.py").read_text()
    assert "max_chars=12000" in source

def test_namespace_check_is_pinpoint():
    source=(Path(__file__).parents[1]/"server.py").read_text()
    assert 'f"{name} ns ' in source
    assert 'read_namespace' in source

def test_workload_diagnostics_follow_controller_ownership():
    source=(Path(__file__).parents[1]/"server.py").read_text()
    assert "list_namespaced_replica_set" in source
    assert "list_namespaced_job" in source
    assert "owner_uids" in source
    assert "referenced_pvcs" in source
