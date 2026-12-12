"""Private Kubernetes workloads and service discovery for the delivery lab."""
from __future__ import annotations

import json
import secrets
import time
from typing import Any

if __package__:
    from .cluster import Cluster
    from .runtime import Lab, request, utc, write
else:
    from cluster import Cluster
    from runtime import Lab, request, utc, write

NS = "delivery"
ROLES = ("master-api", "shops", "products", "assembly", "courier")
PORTS = {name: 30080 + idx for idx, name in enumerate(ROLES)}
STORES = {"redis": 6379, "postgres": 5432}


def monitoring(lab: Lab) -> None:
    jobs = [dict(job_name=role, static_configs=[dict(targets=[f"{lab.project}-control-plane:{port}"])])
            for role, port in PORTS.items()]
    path = lab.path / "delivery-prom.json"
    write(path, {"global": {"scrape_interval": "3s", "scrape_timeout": "2s"}, "scrape_configs": jobs})
    path.chmod(0o644)


def resource(kind: str, name: str, **fields: Any) -> dict[str, Any]:
    version = "apps/v1" if kind == "Deployment" else "v1"
    return dict(apiVersion=version, kind=kind, metadata=dict(namespace=NS, name=name), **fields)


def service(name: str) -> dict[str, Any]:
    port = STORES.get(name, 8080)
    endpoint = dict(port=port, targetPort=port)
    if name in PORTS:
        endpoint["nodePort"] = PORTS[name]
    return resource("Service", name, spec=dict(selector=dict(app=name), ports=[endpoint],
                                               type="NodePort" if name in PORTS else "ClusterIP"))


def credential(key: str, env: str) -> dict[str, Any]:
    return dict(name=env, valueFrom=dict(secretKeyRef=dict(name="stores", key=key)))


def deployment(name: str, container: dict[str, Any], replicas: int = 1, **extra: Any) -> dict[str, Any]:
    labels = dict(app=name)
    pod = dict(automountServiceAccountToken=False, enableServiceLinks=False, terminationGracePeriodSeconds=15,
               containers=[dict(name=name, imagePullPolicy="Never", **container)], **extra)
    spec = dict(replicas=replicas, selector=dict(matchLabels=labels),
                template=dict(metadata=dict(labels=labels), spec=pod))
    if name in STORES:
        spec["strategy"] = dict(type="Recreate")
    return resource("Deployment", name, spec=spec)


def storage(name: str, image: str) -> list[dict[str, Any]]:
    volume = resource("PersistentVolumeClaim", name, spec=dict(accessModes=["ReadWriteOnce"],
                                                               resources=dict(requests=dict(storage="512Mi"))))
    if name == "redis":
        path = "/data"
        container = dict(image=image, args=["redis-server", "--appendonly", "yes", "--requirepass", "$(REDIS_PASSWORD)"],
                         env=[credential("redis", "REDIS_PASSWORD")])
    else:
        path = "/var/lib/postgresql/data"
        container = dict(image=image, env=[credential("postgres", "POSTGRES_PASSWORD"),
                                           dict(name="POSTGRES_USER", value="shop"),
                                           dict(name="POSTGRES_DB", value="shop"),
                                           dict(name="PGDATA", value=path + "/pgdata")])
    container.update(volumeMounts=[dict(name="store", mountPath=path)],
                     readinessProbe=dict(tcpSocket=dict(port=STORES[name]), periodSeconds=2))
    volumes = [dict(name="store", persistentVolumeClaim=dict(claimName=name))]
    return [volume, service(name), deployment(name, container, volumes=volumes)]


def application(lab: Lab, name: str, *, version: str = "A", missing: bool = False,
                replicas: int = 1) -> dict[str, Any]:
    params = dict(RUN_ID=lab.project, **lab.data["telemetry"])
    env: list[dict[str, Any]] = []
    if name in ("assembly", "master-api"):
        env.append(credential("redis", "REDIS_PASSWORD"))
    if name == "courier":
        params.update(PGHOST="postgres", PGDATABASE="shop", PGUSER="shop")
        env.append(credential("postgres", "PGPASSWORD"))
    if name == "shops" and missing:
        params["SHOP_MISSING"] = "2"
    env.extend(dict(name=k, value=v) for k, v in params.items())
    security = dict(allowPrivilegeEscalation=False, readOnlyRootFilesystem=True, runAsNonRoot=True,
                    capabilities=dict(drop=["ALL"]), seccompProfile=dict(type="RuntimeDefault"))
    probe = dict(httpGet=dict(path="/ready", port=8080), timeoutSeconds=3, periodSeconds=2)
    return deployment(name, dict(image=lab.data["loaded"][version], args=[name], env=env, securityContext=security,
                                 readinessProbe=probe), replicas)


def wait(cluster: Cluster, name: str) -> None:
    cluster.kube("-n", NS, "rollout", "status", "deployment/" + name, "--timeout=90s")


def configure(cluster: Cluster) -> None:
    lab = cluster.lab
    lab.data["telemetry"] = dict(LOKI_URL=f"http://{cluster.service_ip('loki')}:3100",
                                 TRACE_URL=f"http://{cluster.service_ip('tempo')}:4318")
    lab.data["loaded"] = {tag: cluster.load(lab.image(tag)) for tag in ("A", "B")}
    lab.save()
    cluster.apply([dict(apiVersion="v1", kind="Namespace", metadata=dict(name=NS))])
    if not cluster.kube("-n", NS, "get", "secret", "stores", "--ignore-not-found", "-o", "name"):
        cluster.apply([resource("Secret", "stores", stringData={k: secrets.token_hex(32) for k in STORES})])
    stores = []
    for name in STORES:
        stores.extend(storage(name, cluster.load(lab.data["images"][name.upper() + "_IMAGE"])))
    cluster.apply(stores)
    for name in STORES:
        wait(cluster, name)
    cluster.apply([service(name) for name in ROLES] + [application(lab, name) for name in ROLES])
    for name in ROLES:
        wait(cluster, name)


def change(cluster: Cluster, case: str, active: bool) -> None:
    role = "shops" if case == "mismatch" else "assembly"
    manifest = application(cluster.lab, role, version="B" if active and case == "catalog" else "A",
                           missing=active and case == "mismatch", replicas=0 if active and case == "backlog" else 1)
    cluster.apply([manifest])
    wait(cluster, role)
    if case == "backlog" and active:
        cluster.kube("-n", NS, "wait", "--for=delete", "pods", "-l", "app=assembly", "--timeout=45s")


def inventory(cluster: Cluster) -> list[dict[str, Any]]:
    pods = json.loads(cluster.kube("-n", NS, "get", "pods", "-o", "json"))["items"]
    return [dict(name=p["metadata"]["name"], role=p["metadata"]["labels"]["app"],
                 ready=any(x["type"] == "Ready" and x["status"] == "True" for x in p["status"].get("conditions", [])),
                 image=p["spec"]["containers"][0]["image"]) for p in pods if "deletionTimestamp" not in p["metadata"]]


def deployments(cluster: Cluster) -> list[dict[str, Any]]:
    """Only allowlisted status fields leave Kubernetes. Never copy env, annotations or Secrets."""
    data = json.loads(cluster.kube("-n", NS, "get", "deployments", "-o", "json"))
    return [dict(deployment=d["metadata"]["name"], generation=d["metadata"]["generation"],
                 observed=d["status"].get("observedGeneration"), desired=d["spec"]["replicas"],
                 ready=d["status"].get("readyReplicas", 0), available=d["status"].get("availableReplicas", 0))
            for d in data["items"] if d["metadata"]["name"] in ROLES]


def publish_deployments(cluster: Cluster) -> None:
    labels = dict(environment="shop-lab", service="kube-state", run_id=cluster.lab.project)
    observed = deployments(cluster)
    event = dict(labels, namespace=NS, timestamp=utc(), deployments=observed)
    stream = dict(stream=labels, values=[[str(time.time_ns()), json.dumps(event)]])
    request(cluster.lab.url("loki") + "/loki/api/v1/push", dict(streams=[stream]))
