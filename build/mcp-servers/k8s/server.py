import logging
from typing import Any, Literal
from kubernetes import client, config
from kubernetes.client.exceptions import ApiException
from kubernetes.config.config_exception import ConfigException
from kubernetes.dynamic import DynamicClient
from mcp.server.fastmcp import FastMCP, Context
from mcp.server.fastmcp.server import Settings
from mcp.server.transport_security import TransportSecuritySettings

# Resolve FastMCP's lifespan forward reference before settings are initialized.
Settings.model_rebuild()

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("kubernetes-mcp")

try:
    config.load_incluster_config()
    log.info("Loaded in-cluster Kubernetes configuration")
except ConfigException:
    config.load_kube_config()
    log.info("Loaded local kubeconfig")

api_client = client.ApiClient()
core = client.CoreV1Api(api_client)
apps = client.AppsV1Api(api_client)
storage = client.StorageV1Api(api_client)
dynamic = DynamicClient(api_client)

mcp = FastMCP(
    "Kubernetes MCP Server",
    host="0.0.0.0",
    port=8000,
    stateless_http=True,
    json_response=True,
    transport_security=TransportSecuritySettings(allowed_hosts=[
        "k8s-mcp-server", "k8s-mcp-server:8000", "k8s-mcp-server:8001",
        "localhost", "localhost:8000", "127.0.0.1", "127.0.0.1:8000",
    ]),
)

def _out(data: Any) -> dict:
    return data.to_dict() if hasattr(data, "to_dict") else data

def _not_found(kind: str, name: str, namespace: str | None = None) -> dict:
    scope = f" in namespace {namespace}" if namespace else ""
    return {"exists": False, "kind": kind, "name": name, "message": f"{kind} {name}{scope} does not exist"}

# Condition matrix: only explicitly terminal condition combinations stop polling.
DEPLOYMENT_CONDITION_POLLING_MATRIX = {
    ("Progressing", "False", "ProgressDeadlineExceeded"): {"break_polling": True, "status": "Failed", "classification": "ProgressDeadlineExceeded"},
    ("ReplicaFailure", "True", "FailedCreate"): {"break_polling": True, "status": "Failed", "classification": "ReplicaCreationFailed"},
    ("Progressing", "True", "NewReplicaSetCreated"): {"break_polling": False, "status": "Monitoring", "classification": "RolloutInProgress"},
    ("Progressing", "True", "FoundNewReplicaSet"): {"break_polling": False, "status": "Monitoring", "classification": "RolloutInProgress"},
    ("Progressing", "True", "NewReplicaSetAvailable"): {"break_polling": False, "status": "VerifyReplicas", "classification": "RolloutReportedAvailable"},
    ("Available", "False", "MinimumReplicasUnavailable"): {"break_polling": False, "status": "Monitoring", "classification": "ReplicasUnavailable"},
    ("Available", "True", "MinimumReplicasAvailable"): {"break_polling": False, "status": "VerifyReplicas", "classification": "AvailabilityReported"},
}

def _deployment_condition_decision(conditions) -> dict:
    serialized = [_out(condition) for condition in (conditions or [])]
    for condition in serialized:
        key = (condition.get("type"), str(condition.get("status")), condition.get("reason"))
        decision = DEPLOYMENT_CONDITION_POLLING_MATRIX.get(key)
        if decision and decision["break_polling"]:
            return {**decision, "condition_type": key[0], "condition_status": key[1],
                    "condition_reason": key[2], "conditions": serialized}
    return {"break_polling": False, "status": "Monitoring", "classification": "NoTerminalCondition",
            "condition_type": None, "condition_status": None, "condition_reason": None,
            "conditions": serialized}

def _get(api, method: str, name: str, namespace: str | None = None):
    try:
        fn = getattr(api, method)
        return fn(name=name, namespace=namespace) if namespace is not None else fn(name=name)
    except ApiException as exc:
        if exc.status == 404:
            return None
        raise

@mcp.tool()
def get_ns(name: str) -> dict:
    """Check one named namespace and return only '<name> ns exists' or '<name> ns does not exist'."""
    obj = _get(core, "read_namespace", name)
    return {"name": name, "exists": obj is not None, "message": f"{name} ns {'exists' if obj else 'does not exist'}"}

@mcp.tool()
def get_pod(name: str, namespace: str) -> dict:
    """Get one named Pod's status, containers, restarts, node and controller/owner chain."""
    pod = _get(core, "read_namespaced_pod", name, namespace)
    if pod is None:
        return _not_found("Pod", name, namespace)
    owners=[]
    for owner in (pod.metadata.owner_references or []):
        item={"kind":owner.kind,"name":owner.name}
        if owner.kind=="ReplicaSet":
            rs=_get(apps,"read_namespaced_replica_set",owner.name,namespace)
            if rs:
                item["owners"]=[{"kind":x.kind,"name":x.name} for x in (rs.metadata.owner_references or [])]
        elif owner.kind=="Job":
            from kubernetes.client import BatchV1Api
            job=_get(BatchV1Api(api_client),"read_namespaced_job",owner.name,namespace)
            if job:
                item["owners"]=[{"kind":x.kind,"name":x.name} for x in (job.metadata.owner_references or [])]
        owners.append(item)
    status = pod.status
    return {"kind":"Pod","name":name,"namespace":namespace,"phase":status.phase,
            "pod_ip":status.pod_ip,"node":pod.spec.node_name,"owners":owners,
            "containers":[{"name":s.name,"ready":s.ready,"restarts":s.restart_count,
                           "state":_out(s.state),"last_state":_out(s.last_state)}
                          for s in (status.container_statuses or [])]}

@mcp.tool()
def get_deploy(name: str, namespace: str) -> dict:
    """Get one named Deployment's rollout status and replica counts. Does not list other Deployments."""
    obj = _get(apps,"read_namespaced_deployment",name,namespace)
    if obj is None: return _not_found("Deployment",name,namespace)
    s=obj.status
    return {"kind":"Deployment","name":name,"namespace":namespace,"replicas":obj.spec.replicas,
            "generation":obj.metadata.generation or 0,"observed_generation":s.observed_generation or 0,
            "ready_replicas":s.ready_replicas or 0,"available_replicas":s.available_replicas or 0,
            "updated_replicas":s.updated_replicas or 0,"conditions":[_out(x) for x in (s.conditions or [])]}

@mcp.tool()
async def wait_for_deployment(name: str, namespace: str, ctx: Context, interval_seconds: int = 5, timeout_seconds: int = 120) -> dict:
    """Wait for Deployment readiness and stream each real replica-status poll to the MCP client."""
    import asyncio
    import time
    if not 1 <= interval_seconds <= 30:
        return {"ok": False, "error": "interval_seconds must be between 1 and 30"}
    if not 1 <= timeout_seconds <= 120:
        return {"ok": False, "error": "timeout_seconds must be between 1 and 120"}
    started = time.monotonic()
    deadline = started + timeout_seconds
    poll_count = 0
    poll_history = []
    while True:
        deployment = _get(apps, "read_namespaced_deployment", name, namespace)
        if deployment is None:
            waited = round(time.monotonic() - started, 2)
            return {"status": "NotFound", "ready": False, "terminal": True,
                    "namespace": namespace, "deployment": name, "reason": "DeploymentNotFound",
                    "elapsed_seconds": waited, "waited_seconds": waited}
        poll_count += 1
        spec, status = deployment.spec, deployment.status
        desired = spec.replicas if spec.replicas is not None else 1
        generation, observed = deployment.metadata.generation or 0, status.observed_generation or 0
        ready, available, updated = status.ready_replicas or 0, status.available_replicas or 0, status.updated_replicas or 0
        decision = _deployment_condition_decision(status.conditions)
        will_be_ready = (observed >= generation and ready >= desired and available >= desired and updated >= desired)
        elapsed = round(time.monotonic() - started, 2)
        poll_record = {
            "poll": poll_count, "elapsed_seconds": elapsed,
            "desired_replicas": desired, "ready_replicas": ready,
            "available_replicas": available, "updated_replicas": updated,
            "generation": generation, "observed_generation": observed,
            "decision": "break" if decision["break_polling"] or will_be_ready or elapsed >= timeout_seconds else "continue",
            "reason": decision.get("condition_reason") if decision["break_polling"] else ("ReplicaCountsSatisfied" if will_be_ready else ("Timeout" if elapsed >= timeout_seconds else "ReadinessPending")),
        }
        poll_history.append(poll_record)
        result = {
            "namespace": namespace, "deployment": name, "desired_replicas": desired,
            "ready_replicas": ready, "available_replicas": available, "updated_replicas": updated,
            "generation": generation, "observed_generation": observed,
            "conditions": decision["conditions"], "poll_count": poll_count,
            "elapsed_seconds": elapsed,
            "waited_seconds": elapsed,
            "poll_history": poll_history,
        }
        if ctx is not None:
            await ctx.report_progress(
                progress=poll_count,
                total=max(1, (timeout_seconds + interval_seconds - 1) // interval_seconds + 1),
                message=(f"elapsed={elapsed:.2f}s, ready={ready}/{desired}, available={available}/{desired}, "
                         f"updated={updated}/{desired}, generation={observed}/{generation}, "
                         f"decision={poll_record['decision']} ({poll_record['reason']})"),
            )
        if decision["break_polling"]:
            events = core.list_namespaced_event(namespace,
                field_selector=f"involvedObject.kind=Deployment,involvedObject.name={name}", limit=20)
            result.update({"status": "Failed", "ready": False, "terminal": True,
                "reason": decision["condition_reason"], "failure_classification": decision["classification"],
                "polling_decision": {k: decision[k] for k in ("break_polling", "condition_type", "condition_status", "condition_reason")},
                "deployment_events": [{"type": e.type, "reason": e.reason, "message": e.message, "count": e.count} for e in events.items]})
            return result
        if will_be_ready:
            result.update({"status": "Ready", "ready": True, "terminal": True, "reason": "DeploymentReady",
                "polling_decision": {"break_polling": True, "condition_type": None, "condition_status": None, "condition_reason": "ReplicaCountsSatisfied"}})
            return result
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            result.update({"status": "TimedOut", "ready": False, "terminal": True, "reason": "DeploymentReadinessTimeout",
                "polling_decision": {"break_polling": True, "condition_type": None, "condition_status": None, "condition_reason": "Timeout"}})
            return result
        await asyncio.sleep(min(interval_seconds, remaining))


def _statefulset_condition_decision(conditions) -> dict:
    serialized = [_out(condition) for condition in (conditions or [])]
    for condition in serialized:
        condition_type = condition.get("type")
        condition_status = str(condition.get("status"))
        reason = condition.get("reason")
        message = str(condition.get("message") or "")
        if condition_type == "Progressing" and condition_status == "False" and reason == "ProgressDeadlineExceeded":
            return {"break_polling": True, "classification": "ProgressDeadlineExceeded",
                    "condition_type": condition_type, "condition_status": condition_status,
                    "condition_reason": reason, "condition_message": message, "conditions": serialized}
        if condition_type == "ReplicaFailure" and condition_status == "True" and reason == "FailedCreate":
            lower_message = message.lower()
            permanent_markers = ("forbidden", "exceeded quota", "limitrange", "maximum memory",
                                 "maximum cpu", "not permitted", "not allowed", "invalid",
                                 "denied", "immutable")
            if any(marker in lower_message for marker in permanent_markers):
                return {"break_polling": True, "classification": "PermanentReplicaCreationFailure",
                        "condition_type": condition_type, "condition_status": condition_status,
                        "condition_reason": reason, "condition_message": message, "conditions": serialized}
    return {"break_polling": False, "classification": "Monitoring",
            "condition_type": None, "condition_status": None,
            "condition_reason": None, "condition_message": None, "conditions": serialized}


@mcp.tool()
async def wait_for_statefulset(name: str, namespace: str, ctx: Context, interval_seconds: int = 5, timeout_seconds: int = 120) -> dict:
    """Wait for StatefulSet readiness and stream each real replica-status poll to the MCP client."""
    import asyncio
    import time
    if not 1 <= interval_seconds <= 30:
        return {"ok": False, "error": "interval_seconds must be between 1 and 30"}
    if not 1 <= timeout_seconds <= 120:
        return {"ok": False, "error": "timeout_seconds must be between 1 and 120"}
    started = time.monotonic()
    deadline = started + timeout_seconds
    poll_count = 0
    poll_history = []
    while True:
        sts = _get(apps, "read_namespaced_stateful_set", name, namespace)
        if sts is None:
            waited = round(time.monotonic() - started, 2)
            return {"status": "NotFound", "ready": False, "terminal": True,
                    "namespace": namespace, "statefulset": name, "reason": "StatefulSetNotFound",
                    "elapsed_seconds": waited, "waited_seconds": waited}
        poll_count += 1
        spec, status = sts.spec, sts.status
        desired = spec.replicas if spec.replicas is not None else 1
        generation = sts.metadata.generation or 0
        observed = status.observed_generation or 0
        ready = status.ready_replicas or 0
        current = status.current_replicas or 0
        updated = status.updated_replicas or 0
        strategy = spec.update_strategy
        strategy_type = strategy.type if strategy and strategy.type else "RollingUpdate"
        rolling = strategy.rolling_update if strategy else None
        partition = (rolling.partition or 0) if rolling else 0
        expected_updated = max(desired - partition, 0)
        updated_check_required = strategy_type != "OnDelete"
        decision = _statefulset_condition_decision(getattr(status, "conditions", None))
        will_be_ready = (observed >= generation and ready >= desired and current >= desired
                         and (not updated_check_required or updated >= expected_updated))
        elapsed = round(time.monotonic() - started, 2)
        poll_record = {
            "poll": poll_count, "elapsed_seconds": elapsed,
            "desired_replicas": desired, "ready_replicas": ready,
            "current_replicas": current, "updated_replicas": updated,
            "expected_updated_replicas": expected_updated if updated_check_required else None,
            "generation": generation, "observed_generation": observed,
            "decision": "break" if decision["break_polling"] or will_be_ready or elapsed >= timeout_seconds else "continue",
            "reason": decision["condition_reason"] if decision["break_polling"] else ("ReplicaCountsSatisfied" if will_be_ready else ("Timeout" if elapsed >= timeout_seconds else "ReadinessPending")),
        }
        poll_history.append(poll_record)
        result = {
            "namespace": namespace, "statefulset": name, "desired_replicas": desired,
            "ready_replicas": ready, "current_replicas": current, "updated_replicas": updated,
            "expected_updated_replicas": expected_updated if updated_check_required else None,
            "update_strategy": strategy_type, "partition": partition,
            "generation": generation, "observed_generation": observed,
            "conditions": decision["conditions"],
            "polling_decision": {"break_polling": decision["break_polling"],
                "condition_type": decision["condition_type"], "condition_status": decision["condition_status"],
                "condition_reason": decision["condition_reason"]},
            "poll_count": poll_count, "interval_seconds": interval_seconds,
            "timeout_seconds": timeout_seconds,
            "elapsed_seconds": elapsed,
            "waited_seconds": elapsed,
            "poll_history": poll_history,
        }
        if ctx is not None:
            await ctx.report_progress(
                progress=poll_count,
                total=max(1, (timeout_seconds + interval_seconds - 1) // interval_seconds + 1),
                message=(f"elapsed={elapsed:.2f}s, ready={ready}/{desired}, current={current}/{desired}, "
                         f"updated={updated}/{expected_updated if updated_check_required else desired}, "
                         f"generation={observed}/{generation}, decision={poll_record['decision']} ({poll_record['reason']})"),
            )
        if decision["break_polling"]:
            try:
                events = core.list_namespaced_event(namespace,
                    field_selector=f"involvedObject.kind=StatefulSet,involvedObject.name={name}", limit=20)
                result["statefulset_events"] = [
                    {"type": e.type, "reason": e.reason, "message": e.message, "count": e.count}
                    for e in events.items
                ]
            except ApiException as exc:
                result["events_error"] = f"{exc.status}: {exc.reason}"
            result.update({"status": "Failed", "ready": False, "terminal": True,
                "reason": decision["condition_reason"], "failure_classification": decision["classification"],
                "failure_condition": {"type": decision["condition_type"], "status": decision["condition_status"],
                                      "reason": decision["condition_reason"], "message": decision["condition_message"]}})
            return result
        ready_enough = will_be_ready
        if ready_enough:
            result.update({"status": "Ready", "ready": True, "terminal": True,
                           "reason": "StatefulSetReady",
                           "polling_decision": {"break_polling": True, "condition_reason": "ReplicaCountsSatisfied"}})
            return result
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            result.update({"status": "TimedOut", "ready": False, "terminal": True,
                           "reason": "StatefulSetReadinessTimeout",
                           "polling_decision": {"break_polling": True, "condition_reason": "Timeout"}})
            return result
        await asyncio.sleep(min(interval_seconds, remaining))


@mcp.tool()
def get_sts(name: str, namespace: str) -> dict:
    """Get one named StatefulSet's rollout status and replica counts. Does not list other StatefulSets."""
    obj=_get(apps,"read_namespaced_stateful_set",name,namespace)
    if obj is None: return _not_found("StatefulSet",name,namespace)
    s=obj.status
    strategy=obj.spec.update_strategy
    rolling=strategy.rolling_update if strategy else None
    partition=(rolling.partition or 0) if rolling else 0
    container_ports=[
        {"container":container.name,"name":port.name,"port":port.container_port,
         "protocol":port.protocol or "TCP"}
        for container in (obj.spec.template.spec.containers or [])
        for port in (container.ports or [])
    ]
    return {"kind":"StatefulSet","name":name,"namespace":namespace,"replicas":obj.spec.replicas,
            "service_name":obj.spec.service_name,
            "selector":obj.spec.selector.match_labels or {},
            "container_ports":container_ports,
            "generation":obj.metadata.generation or 0,"observed_generation":s.observed_generation or 0,
            "partition":partition,"update_strategy":strategy.type if strategy and strategy.type else "RollingUpdate",
            "ready_replicas":s.ready_replicas or 0,"current_replicas":s.current_replicas or 0,
            "updated_replicas":s.updated_replicas or 0,"available_replicas":getattr(s,"available_replicas",0) or 0,
            "conditions":[_out(x) for x in (s.conditions or [])]}

@mcp.tool()
def get_ds(name: str, namespace: str) -> dict:
    """Get one named DaemonSet's rollout status and desired/current/ready counts."""
    obj=_get(apps,"read_namespaced_daemon_set",name,namespace)
    if obj is None: return _not_found("DaemonSet",name,namespace)
    s=obj.status
    return {"kind":"DaemonSet","name":name,"namespace":namespace,"desired":s.desired_number_scheduled,
            "current":s.current_number_scheduled,"ready":s.number_ready,"updated":s.updated_number_scheduled}

@mcp.tool()
def get_svc(name: str, namespace: str) -> dict:
    """Get one named Service's type, cluster IP, ports, selector and ready/not-ready endpoint addresses."""
    obj=_get(core,"read_namespaced_service",name,namespace)
    if obj is None: return _not_found("Service",name,namespace)
    endpoint_obj=_get(core,"read_namespaced_endpoints",name,namespace)
    ready_endpoints=[]
    not_ready_endpoints=[]
    if endpoint_obj is not None:
        for subset in (endpoint_obj.subsets or []):
            for address in (subset.addresses or []):
                ready_endpoints.append({
                    "ip":address.ip,
                    "pod":address.target_ref.name if address.target_ref else None,
                })
            for address in (subset.not_ready_addresses or []):
                not_ready_endpoints.append({
                    "ip":address.ip,
                    "pod":address.target_ref.name if address.target_ref else None,
                })
    return {"kind":"Service","name":name,"namespace":namespace,"type":obj.spec.type,
            "cluster_ip":obj.spec.cluster_ip,"ports":[_out(p) for p in (obj.spec.ports or [])],
            "selector":obj.spec.selector or {},
            "ready_endpoints":ready_endpoints,"not_ready_endpoints":not_ready_endpoints}

@mcp.tool()
def get_pvc(name: str, namespace: str) -> dict:
    """Get one named PersistentVolumeClaim and its binding and capacity status."""
    obj=_get(core,"read_namespaced_persistent_volume_claim",name,namespace)
    if obj is None: return _not_found("PersistentVolumeClaim",name,namespace)
    return {"kind":"PersistentVolumeClaim","name":name,"namespace":namespace,"phase":obj.status.phase,
            "storage_class":obj.spec.storage_class_name,"volume":obj.spec.volume_name,
            "requested":obj.spec.resources.requests.get("storage") if obj.spec.resources and obj.spec.resources.requests else None,
            "capacity":obj.status.capacity}

@mcp.tool()
def get_node(name: str) -> dict:
    """Get one named Node's readiness, unschedulable state, capacity and allocatable resources."""
    obj=_get(core,"read_node",name)
    if obj is None: return _not_found("Node",name)
    conditions=[{"type":c.type,"status":c.status,"reason":c.reason,"message":c.message} for c in (obj.status.conditions or [])]
    return {"kind":"Node","name":name,"unschedulable":obj.spec.unschedulable,
            "conditions":conditions,"capacity":obj.status.capacity,"allocatable":obj.status.allocatable}

@mcp.tool()
def get_storage_class(name: str) -> dict:
    """Get one named StorageClass. Use list_storage_class only when no StorageClass identity is known."""
    try:
        obj=storage.read_storage_class(name)
    except ApiException as exc:
        if exc.status == 404: return _not_found("StorageClass",name)
        raise
    return {"kind":"StorageClass","name":name,"provisioner":obj.provisioner,
            "reclaim_policy":obj.reclaim_policy,"volume_binding_mode":obj.volume_binding_mode,
            "parameters":obj.parameters or {}}

@mcp.tool()
def get_pv(name: str) -> dict:
    """Get one named PersistentVolume's phase, capacity, access modes, claim reference and StorageClass."""
    obj=_get(core,"read_persistent_volume",name)
    if obj is None: return _not_found("PersistentVolume",name)
    return {"kind":"PersistentVolume","name":name,"phase":obj.status.phase,
            "capacity":obj.spec.capacity,"access_modes":obj.spec.access_modes,
            "storage_class":obj.spec.storage_class_name,
            "claim_ref":_out(obj.spec.claim_ref) if obj.spec.claim_ref else None}

@mcp.tool()
def get_rs(name: str, namespace: str) -> dict:
    """Get one named ReplicaSet's desired, current, ready and available replica counts."""
    obj=_get(apps,"read_namespaced_replica_set",name,namespace)
    if obj is None: return _not_found("ReplicaSet",name,namespace)
    s=obj.status
    return {"kind":"ReplicaSet","name":name,"namespace":namespace,"replicas":obj.spec.replicas,
            "ready_replicas":s.ready_replicas or 0,"available_replicas":s.available_replicas or 0,
            "owners":[{"kind":o.kind,"name":o.name} for o in (obj.metadata.owner_references or [])]}

@mcp.tool()
def get_job(name: str, namespace: str) -> dict:
    """Get one named Job's completion state, counters, conditions and owner references."""
    from kubernetes.client import BatchV1Api
    obj=_get(BatchV1Api(api_client),"read_namespaced_job",name,namespace)
    if obj is None: return _not_found("Job",name,namespace)
    s=obj.status
    return {"kind":"Job","name":name,"namespace":namespace,"active":s.active or 0,
            "succeeded":s.succeeded or 0,"failed":s.failed or 0,
            "conditions":[_out(c) for c in (s.conditions or [])],
            "owners":[{"kind":o.kind,"name":o.name} for o in (obj.metadata.owner_references or [])]}

@mcp.tool()
def get_cronjob(name: str, namespace: str) -> dict:
    """Get one named CronJob's schedule, suspend state and last schedule time."""
    from kubernetes.client import BatchV1Api
    obj=_get(BatchV1Api(api_client),"read_namespaced_cron_job",name,namespace)
    if obj is None: return _not_found("CronJob",name,namespace)
    return {"kind":"CronJob","name":name,"namespace":namespace,"schedule":obj.spec.schedule,
            "suspend":obj.spec.suspend,"last_schedule_time":str(obj.status.last_schedule_time) if obj.status.last_schedule_time else None,
            "active_jobs":[_out(x) for x in (obj.status.active or [])]}

@mcp.tool()
def get_cm(name: str, namespace: str) -> dict:
    """Get metadata and key names for one ConfigMap without returning its values."""
    obj=_get(core,"read_namespaced_config_map",name,namespace)
    if obj is None: return _not_found("ConfigMap",name,namespace)
    return {"kind":"ConfigMap","name":name,"namespace":namespace,
            "keys":sorted(list((obj.data or {}).keys()) + list((obj.binary_data or {}).keys()))}

@mcp.tool()
def list_storage_class() -> list[dict]:
    """List StorageClasses only when no specific StorageClass identity is known or available."""
    result=storage.list_storage_class()
    return [{"name":x.metadata.name,"provisioner":x.provisioner,"default":(x.metadata.annotations or {}).get("storageclass.kubernetes.io/is-default-class") == "true",
             "reclaim_policy":x.reclaim_policy,"volume_binding_mode":x.volume_binding_mode} for x in result.items]

@mcp.tool()
def get_workload_pods(kind: Literal["Deployment", "StatefulSet", "DaemonSet", "Job", "CronJob"], name: str, namespace: str) -> dict:
    """Find Pods controlled by one named Deployment, StatefulSet, DaemonSet, Job, or CronJob. Follows owner-reference UIDs and returns only matching Pods."""
    from kubernetes.client import BatchV1Api
    batch=BatchV1Api(api_client)
    allowed={"Deployment","StatefulSet","DaemonSet","Job","CronJob"}
    if kind not in allowed: return {"ok":False,"error":f"kind must be one of {sorted(allowed)}"}
    if kind=="Deployment":
        parent=_get(apps,"read_namespaced_deployment",name,namespace)
    elif kind=="StatefulSet":
        parent=_get(apps,"read_namespaced_stateful_set",name,namespace)
    elif kind=="DaemonSet":
        parent=_get(apps,"read_namespaced_daemon_set",name,namespace)
    elif kind=="Job":
        parent=_get(batch,"read_namespaced_job",name,namespace)
    else:
        parent=_get(batch,"read_namespaced_cron_job",name,namespace)
    if parent is None: return _not_found(kind,name,namespace)

    owner_uids={parent.metadata.uid}
    if kind=="Deployment":
        for rs in apps.list_namespaced_replica_set(namespace,limit=500).items:
            if any(o.uid==parent.metadata.uid for o in (rs.metadata.owner_references or [])):
                owner_uids.add(rs.metadata.uid)
    elif kind=="CronJob":
        for job in batch.list_namespaced_job(namespace,limit=500).items:
            if any(o.uid==parent.metadata.uid for o in (job.metadata.owner_references or [])):
                owner_uids.add(job.metadata.uid)

    pods=core.list_namespaced_pod(namespace,limit=500).items
    matches=[]
    for pod in pods:
        if any(o.uid in owner_uids for o in (pod.metadata.owner_references or [])):
            st=pod.status
            matches.append({"name":pod.metadata.name,"phase":st.phase,"node":pod.spec.node_name,
                "owners":[{"kind":o.kind,"name":o.name} for o in (pod.metadata.owner_references or [])],
                "containers":[{"name":c.name,"ready":c.ready,"restarts":c.restart_count,
                               "state":_out(c.state),"last_state":_out(c.last_state)} for c in (st.container_statuses or [])]})
    return {"workload":{"kind":kind,"name":name,"namespace":namespace},"pod_count":len(matches),"pods":matches}

@mcp.tool()
def get_workload_diagnostics(kind: Literal["Deployment", "StatefulSet", "DaemonSet", "Job", "CronJob"], name: str, namespace: str, tail_lines: int = 60) -> dict:
    """Inspect one named workload and gather only its owned Pods, Pod status, related Events, referenced PVC status, and bounded logs for unhealthy Pods. Supports Deployment, StatefulSet, DaemonSet, Job and CronJob."""
    from kubernetes.client import BatchV1Api
    batch=BatchV1Api(api_client)
    if kind not in {"Deployment","StatefulSet","DaemonSet","Job","CronJob"}:
        return {"ok":False,"error":"kind must be Deployment, StatefulSet, DaemonSet, Job or CronJob"}
    if not 1 <= tail_lines <= 200:
        return {"ok":False,"error":"tail_lines must be between 1 and 200"}

    if kind=="Deployment":
        parent=_get(apps,"read_namespaced_deployment",name,namespace)
        status={"replicas":parent.spec.replicas,"ready_replicas":parent.status.ready_replicas or 0,
                "available_replicas":parent.status.available_replicas or 0} if parent else None
    elif kind=="StatefulSet":
        parent=_get(apps,"read_namespaced_stateful_set",name,namespace)
        status={"replicas":parent.spec.replicas,"ready_replicas":parent.status.ready_replicas or 0,
                "current_replicas":parent.status.current_replicas or 0} if parent else None
    elif kind=="DaemonSet":
        parent=_get(apps,"read_namespaced_daemon_set",name,namespace)
        status={"desired":parent.status.desired_number_scheduled,"ready":parent.status.number_ready,
                "current":parent.status.current_number_scheduled} if parent else None
    elif kind=="Job":
        parent=_get(batch,"read_namespaced_job",name,namespace)
        status={"active":parent.status.active or 0,"succeeded":parent.status.succeeded or 0,
                "failed":parent.status.failed or 0} if parent else None
    else:
        parent=_get(batch,"read_namespaced_cron_job",name,namespace)
        status={"schedule":parent.spec.schedule,"suspend":parent.spec.suspend,
                "last_schedule_time":str(parent.status.last_schedule_time) if parent.status.last_schedule_time else None} if parent else None
    if parent is None:
        return _not_found(kind,name,namespace)

    owner_uids={parent.metadata.uid}
    if kind=="Deployment":
        for rs in apps.list_namespaced_replica_set(namespace,limit=500).items:
            if any(o.uid==parent.metadata.uid for o in (rs.metadata.owner_references or [])):
                owner_uids.add(rs.metadata.uid)
    elif kind=="CronJob":
        for job in batch.list_namespaced_job(namespace,limit=500).items:
            if any(o.uid==parent.metadata.uid for o in (job.metadata.owner_references or [])):
                owner_uids.add(job.metadata.uid)

    pods=core.list_namespaced_pod(namespace,limit=500).items
    related=[p for p in pods if any(o.uid in owner_uids for o in (p.metadata.owner_references or []))]
    pod_results=[]
    pvc_results={}
    for pod in related:
        st=pod.status
        containers=[{"name":c.name,"ready":c.ready,"restarts":c.restart_count,
                     "state":_out(c.state),"last_state":_out(c.last_state)}
                    for c in (st.container_statuses or [])]
        unhealthy=st.phase!="Running" or any(not c["ready"] or c["restarts"]>0 for c in containers)
        event_result=core.list_namespaced_event(namespace,
            field_selector=f"involvedObject.kind=Pod,involvedObject.name={pod.metadata.name}",limit=10)
        events=[{"type":e.type,"reason":e.reason,"message":e.message,"count":e.count}
                for e in event_result.items]
        pod_item={"name":pod.metadata.name,"phase":st.phase,"node":pod.spec.node_name,
                  "owners":[{"kind":o.kind,"name":o.name} for o in (pod.metadata.owner_references or [])],
                  "containers":containers,"events":events}
        if unhealthy and pod.spec.containers:
            selected=next((c.name for c in pod.spec.containers),None)
            try:
                logs=core.read_namespaced_pod_log(name=pod.metadata.name,namespace=namespace,
                    container=selected,tail_lines=tail_lines,timestamps=True,
                    previous=any(c["restarts"]>0 for c in containers))
                pod_item["diagnostic_logs"]=logs[-4000:]
                pod_item["logs_truncated"]=len(logs)>4000
            except ApiException as exc:
                pod_item["diagnostic_logs_error"]=f"{exc.status}: {exc.reason}"
        for volume in (pod.spec.volumes or []):
            claim=volume.persistent_volume_claim
            if claim and claim.claim_name not in pvc_results:
                pvc=_get(core,"read_namespaced_persistent_volume_claim",claim.claim_name,namespace)
                pvc_results[claim.claim_name]=(
                    {"name":claim.claim_name,"phase":pvc.status.phase,
                     "storage_class":pvc.spec.storage_class_name,"volume":pvc.spec.volume_name,
                     "requested":pvc.spec.resources.requests.get("storage") if pvc.spec.resources and pvc.spec.resources.requests else None}
                    if pvc else _not_found("PersistentVolumeClaim",claim.claim_name,namespace)
                )
        pod_results.append(pod_item)

    workload_events=core.list_namespaced_event(namespace,
        field_selector=f"involvedObject.kind={kind},involvedObject.name={name}",limit=10)
    events=[{"type":e.type,"reason":e.reason,"message":e.message,"count":e.count}
            for e in workload_events.items]
    return {"workload":{"kind":kind,"name":name,"namespace":namespace,"status":status,"events":events},
            "pod_count":len(pod_results),"pods":pod_results,"referenced_pvcs":list(pvc_results.values())}

@mcp.tool()
def get_pod_logs(name: str, namespace: str, container: str = "", tail_lines: int = 100, previous: bool = False) -> dict:
    """Get logs for one specifically named Pod. Optionally select container, bounded tail lines (1-1000), or previous terminated container."""
    if tail_lines < 1 or tail_lines > 1000: return {"ok":False,"error":"tail_lines must be between 1 and 1000"}
    pod=_get(core,"read_namespaced_pod",name,namespace)
    if pod is None: return _not_found("Pod",name,namespace)
    selected_container=container or (pod.spec.containers[0].name if pod.spec.containers else "")
    kwargs={"name":name,"namespace":namespace,"tail_lines":tail_lines,"timestamps":True,"previous":previous}
    if selected_container: kwargs["container"]=selected_container
    try: logs=core.read_namespaced_pod_log(**kwargs)
    except ApiException as exc: return {"ok":False,"error":f"Unable to fetch logs: {exc.reason}","status":exc.status}
    max_chars=12000
    truncated=len(logs)>max_chars
    if truncated: logs=logs[-max_chars:]
    return {"pod":name,"namespace":namespace,"container":selected_container or None,"previous":previous,"truncated":truncated,"logs":logs}

@mcp.tool()
def get_resource_events(resource_kind: str, resource_name: str, namespace: str | None = None) -> dict:
    """Get Events for exactly one Kubernetes object. For namespaced resources, provide namespace. For cluster-scoped resources (Node, PersistentVolume, StorageClass, Namespace), omit namespace. Never aggregates related objects."""
    cluster_scoped = {"Node", "PersistentVolume", "StorageClass", "Namespace", "CustomResourceDefinition"}
    if resource_kind not in cluster_scoped and not namespace:
        return {"ok": False, "error": f"namespace is required for namespaced resource {resource_kind}",
                "resource": {"kind": resource_kind, "name": resource_name, "namespace": None}}
    try:
        selector = f"involvedObject.kind={resource_kind},involvedObject.name={resource_name}"
        if namespace:
            events = core.list_namespaced_event(namespace, field_selector=selector, limit=50)
        else:
            events = core.list_event_for_all_namespaces(field_selector=selector, limit=50)
        return {
            "resource": {"kind": resource_kind, "name": resource_name, "namespace": namespace},
            "event_scope": "exact_resource_only",
            "events": [
                {"type":e.type,"reason":e.reason,"message":e.message,"count":e.count,
                 "event_namespace":e.metadata.namespace,
                 "last_timestamp":str(e.last_timestamp or e.event_time or e.metadata.creation_timestamp)}
                for e in events.items
            ],
        }
    except ApiException as exc:
        return {"ok":False,"resource":{"kind":resource_kind,"name":resource_name,"namespace":namespace},
                "error":f"Unable to fetch Events for {resource_kind}/{resource_name}: {exc.reason}","status":exc.status}

@mcp.tool()
def list_node(label_selector: str = "", limit: int = 50) -> dict:
    """Discover Nodes only when a Node name is unknown. Supports a Kubernetes label selector and a bounded result count (1-200)."""
    if not 1 <= limit <= 200: return {"ok":False,"error":"limit must be between 1 and 200"}
    result=core.list_node(label_selector=label_selector or None,limit=limit)
    return {"nodes":[{"name":n.metadata.name,"labels":n.metadata.labels or {},
        "ready":next((c.status=="True" for c in (n.status.conditions or []) if c.type=="Ready"),False),
        "unschedulable":n.spec.unschedulable} for n in result.items],
        "continue":bool(result.metadata._continue)}

@mcp.tool()
def list_pod(namespace: str, label_selector: str = "", field_selector: str = "", limit: int = 50) -> dict:
    """Discover Pods only when the Pod name is unknown. Namespace is required; use selectors to narrow results. Maximum 200 results."""
    if not 1 <= limit <= 200: return {"ok":False,"error":"limit must be between 1 and 200"}
    result=core.list_namespaced_pod(namespace, label_selector=label_selector or None, field_selector=field_selector or None, limit=limit)
    return {"namespace":namespace,"pods":[{"name":p.metadata.name,"phase":p.status.phase,"node":p.spec.node_name,"owners":[{"kind":o.kind,"name":o.name} for o in (p.metadata.owner_references or [])]} for p in result.items],"continue":bool(result.metadata._continue)}

@mcp.tool()
def apply_manifest(manifest: str) -> dict:
    """Validate and apply one or more Kubernetes YAML/JSON documents using server-side apply. This changes cluster state and requires user approval."""
    import yaml
    from kubernetes.dynamic.exceptions import ResourceNotFoundError
    docs=[d for d in yaml.safe_load_all(manifest) if d]
    if not docs: return {"ok":False,"error":"Manifest contains no Kubernetes resources"}
    applied=[]
    for doc in docs:
        if not isinstance(doc,dict) or not doc.get("apiVersion") or not doc.get("kind") or not doc.get("metadata",{}).get("name"):
            return {"ok":False,"error":"Every manifest document requires apiVersion, kind, and metadata.name"}
    for doc in docs:
        try:
            resource=dynamic.resources.get(api_version=doc["apiVersion"],kind=doc["kind"])
            namespace=doc.get("metadata",{}).get("namespace")
            kwargs={"body":doc,"field_manager":"orchestrator-agent","force":False}
            if resource.namespaced:
                if not namespace: return {"ok":False,"error":f"{doc['kind']}/{doc['metadata']['name']} requires metadata.namespace"}
                result=resource.server_side_apply(name=doc["metadata"]["name"],namespace=namespace,**kwargs)
            else:
                result=resource.server_side_apply(name=doc["metadata"]["name"],**kwargs)
            applied.append({"kind":doc["kind"],"name":doc["metadata"]["name"],"namespace":namespace,"result":"applied"})
        except Exception as exc:
            return {"ok":False,"applied":applied,"failed":{"kind":doc.get("kind"),"name":doc.get("metadata",{}).get("name"),"error":f"{type(exc).__name__}: {exc}"}}
    return {"ok":True,"applied":applied}

if __name__ == "__main__":
    mcp.run(transport="streamable-http")
