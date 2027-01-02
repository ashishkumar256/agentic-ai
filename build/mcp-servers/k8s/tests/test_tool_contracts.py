from pathlib import Path

def test_targeted_resource_tools_exist():
    source=(Path(__file__).parents[1]/"server.py").read_text()
    for name in ("get_ns","get_pod","get_deploy","get_sts","get_ds","get_svc","get_pvc","get_pv",
                 "get_node","get_storage_class","get_rs","get_job","get_cronjob","get_cm",
                 "get_pod_logs","get_resource_events","get_workload_pods","get_workload_diagnostics","wait_for_deployment","wait_for_statefulset","list_node"):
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


def test_deployment_condition_matrix_has_terminal_and_nonterminal_cases():
    source=(Path(__file__).parents[1]/"server.py").read_text()
    assert '("Progressing", "False", "ProgressDeadlineExceeded")' in source
    assert '("ReplicaFailure", "True", "FailedCreate")' in source
    assert '("Available", "False", "MinimumReplicasUnavailable")' in source
    assert '"break_polling": True' in source
    assert '"break_polling": False' in source


def test_wait_for_deployment_is_bounded_and_checks_current_replica_target():
    source=(Path(__file__).parents[1]/"server.py").read_text()
    assert "timeout_seconds: int = 120" in source
    assert "interval_seconds: int = 5" in source
    assert "observed >= generation" in source
    assert "ready >= desired and available >= desired and updated >= desired" in source


def test_resource_events_require_an_explicit_resource_identity():
    source=(Path(__file__).parents[1]/"server.py").read_text()
    assert "def get_resource_events(resource_kind: str, resource_name: str, namespace: str | None = None)" in source
    assert "event_scope" in source
    assert "exact_resource_only" in source
    assert "namespace is required for namespaced resource" in source
    assert "list_event_for_all_namespaces" in source
    assert "involvedObject.kind={resource_kind},involvedObject.name={resource_name}" in source


def test_statefulset_waiter_checks_generation_and_replica_readiness():
    source=(Path(__file__).parents[1]/"server.py").read_text()
    assert "def wait_for_statefulset(" in source
    assert "observed >= generation" in source
    assert "ready >= desired" in source
    assert "current >= desired" in source
    assert "expected_updated" in source
    assert 'strategy_type != "OnDelete"' in source


def test_statefulset_waiter_breaks_for_terminal_conditions_and_returns_failure_context():
    source=(Path(__file__).parents[1]/"server.py").read_text()
    assert "def _statefulset_condition_decision(" in source
    assert 'condition_type == "Progressing" and condition_status == "False" and reason == "ProgressDeadlineExceeded"' in source
    assert 'condition_type == "ReplicaFailure" and condition_status == "True" and reason == "FailedCreate"' in source
    assert '"PermanentReplicaCreationFailure"' in source
    assert '"failure_condition"' in source
    assert '"statefulset_events"' in source


def test_statefulset_waiter_does_not_treat_transient_conditions_as_terminal():
    source=(Path(__file__).parents[1]/"server.py").read_text()
    decision=source.split("def _statefulset_condition_decision(",1)[1].split("@mcp.tool()",1)[0]
    assert '"break_polling": False' in decision
    assert 'permanent_markers' in decision
    assert '"TimedOut"' in source


def test_waiters_emit_real_mcp_progress_for_each_poll():
    source=(Path(__file__).parents[1]/"server.py").read_text()
    for name in ("wait_for_deployment","wait_for_statefulset"):
        block=source.split(f"async def {name}(",1)[1].split("@mcp.tool()",1)[0]
        assert "ctx: Context" in block
        assert "await ctx.report_progress(" in block
        assert "progress=poll_count" in block
        assert "await asyncio.sleep(" in block


def test_waiters_return_elapsed_wait_duration():
    source=(Path(__file__).parents[1]/"server.py").read_text()
    for name in ("wait_for_deployment","wait_for_statefulset"):
        block=source.split(f"async def {name}(",1)[1].split("@mcp.tool()",1)[0]
        assert '"waited_seconds"' in block
        assert '"elapsed_seconds"' in block

def test_waiters_record_each_poll_for_ui_fallback():
    source=(Path(__file__).parents[1]/"server.py").read_text()
    for name in ("wait_for_deployment","wait_for_statefulset"):
        block=source.split(f"async def {name}(",1)[1].split("@mcp.tool()",1)[0]
        assert "poll_history = []" in block
        assert "poll_history.append(poll_record)" in block
        assert '"poll_history": poll_history' in block
        assert '"decision": "break"' in block
        assert '"decision": "continue"' in block
        assert "elapsed=" in block

def test_single_workload_reads_expose_fields_needed_for_live_orchestrator_polling():
    source=(Path(__file__).parents[1]/"server.py").read_text()
    deployment=source.split("def get_deploy(",1)[1].split("@mcp.tool()",1)[0]
    statefulset=source.split("def get_sts(",1)[1].split("@mcp.tool()",1)[0]
    for block in (deployment,statefulset):
        assert '"generation":obj.metadata.generation or 0' in block
        assert '"observed_generation":s.observed_generation or 0' in block
        assert '"conditions":[_out(x) for x in (s.conditions or [])]' in block
