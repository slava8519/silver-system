"""One private, single-node kind cluster on an existing shop Compose network."""
from __future__ import annotations

from hashlib import sha256
from ipaddress import IPv4Address
import json
import os
import re
import subprocess
import tempfile
from typing import Any

if __package__:
    from .runtime import Lab, execute, read, write
else:
    from runtime import Lab, execute, read, write


# Published with kind v0.33.0. The regular Compose lab never pulls this image.
NODE_IMAGE = "kindest/node:v1.36.4@sha256:099e049362a1526b2db71494e1947aae99bd16290d7c895f2b7ea312e3cbfaed"
CLUSTER_LABEL = "io.x-k8s.kind.cluster"


class Cluster:
    def __init__(self, lab: Lab) -> None:
        self.lab = lab
        self.name = lab.project
        self.network = self.name + "_default"
        self.container = self.name + "-control-plane"
        self.config = lab.path / "kubeconfig"
        self.receipt = lab.path / "kind.json"
        self.env = dict(os.environ, KUBECONFIG=str(self.config), KIND_EXPERIMENTAL_PROVIDER="docker",
                        KIND_EXPERIMENTAL_DOCKER_NETWORK=self.network)
        self.env.pop("KUBERNETES_MASTER", None)
        self.env.pop("KUBECTL_EXTERNAL_DIFF", None)

    def _network(self) -> None:
        owner = execute(["docker", "network", "inspect", self.network, "--format",
                         '{{index .Labels "com.docker.compose.project"}}'])
        if owner != self.name:
            raise RuntimeError("The Docker network does not belong to this lab")

    def _ip(self, container: str) -> str:
        value = execute(["docker", "inspect", "--format",
                         '{{(index .NetworkSettings.Networks "' + self.network + '").IPAddress}}', container])
        return str(IPv4Address(value))

    def service_ip(self, name: str) -> str:
        """IPv4 address of a single Compose service, for traffic from the pods."""
        if not re.fullmatch(r"[a-z][a-z0-9-]*", name):
            raise ValueError("Invalid Compose service")
        self._network()
        container = self.lab.dc("ps", "-q", name)
        if not re.fullmatch(r"[0-9a-f]{12,64}", container):
            raise RuntimeError(f"Expected one running {name} service")
        return self._ip(container)

    def _exists(self) -> bool:
        """Never adopt an unrelated cluster, even if its kind name matches."""
        if self.config.is_symlink() or self.receipt.is_symlink():
            raise ValueError("Cluster state must not be a symlink")
        nodes = execute(["docker", "ps", "-a", "--filter", f"label={CLUSTER_LABEL}={self.name}",
                         "--format", "{{.Names}}"]).splitlines()
        if not nodes:
            return False
        if nodes != [self.container] or not self.receipt.is_file():
            raise RuntimeError("Unrecognised kind cluster")
        self._network()
        info = read(self.receipt)
        # kind delete targets every Docker container matching its cluster label.
        spec = execute(["docker", "inspect", "--format",
                        '{{.Id}} {{.Config.Image}} {{index .Config.Labels "io.x-k8s.kind.role"}} '
                        '{{.HostConfig.NetworkMode}}', self.container]).split()
        if (len(spec) != 4 or spec[1:] != [NODE_IMAGE, "control-plane", self.network]
                or info.get("project") != self.name or info.get("id", spec[0]) != spec[0]):
            raise RuntimeError("The kind node has a different owner, network or image")
        return True

    def _require_node(self) -> None:
        if not self._exists():
            raise RuntimeError("The delivery cluster is down")

    def _kind(self, *args: str) -> str:
        return execute(["kind", *args, "--name", self.name], env=self.env, timeout=600)

    def create(self) -> None:
        """Retain a healthy cluster on repeated up and recover its local config."""
        if not self._exists():
            self._network()
            write(self.receipt, {"project": self.name})
            self.config.unlink(missing_ok=True)
            self._kind("create", "cluster", "--kubeconfig", str(self.config),
                       "--image", NODE_IMAGE, "--wait", "120s")
            self._require_node()
        else:
            if execute(["docker", "inspect", "--format", "{{.State.Running}}", self.container]) != "true":
                execute(["docker", "start", self.container])
            config = self._kind("get", "kubeconfig")
            self.config.unlink(missing_ok=True)
            with self.config.open("x") as stream:
                os.fchmod(stream.fileno(), 0o600)
                stream.write(config + "\n")
        self.config.chmod(0o600)
        write(self.receipt, dict(project=self.name, id=execute(["docker", "inspect", "--format", "{{.Id}}",
                                                               self.container]),
                                 config=sha256(self.config.read_bytes()).hexdigest()))
        self.kube("wait", "--for=condition=Ready", "node/" + self.container, "--timeout=120s")
        self.kube("rollout", "status", "-n", "kube-system", "deployment/coredns", "--timeout=120s")

    def delete(self) -> None:
        """Run before Compose down. An absent cluster needs no kind installation."""
        if self._exists():
            # The cluster is selected by a verified Docker label. Do not have
            # kind merge or edit any kubeconfig received from outside the lab.
            self.config.unlink(missing_ok=True)
            self._kind("delete", "cluster", "--kubeconfig", str(self.config))
            if self._exists():
                raise RuntimeError("The kind node was not removed")
        if self.receipt.is_file():
            self.config.unlink(missing_ok=True)
            self.receipt.unlink()

    def node_ip(self) -> str:
        """Address for NodePort clients on the lab's own Compose network."""
        self._require_node()
        return self._ip(self.container)

    def node(self, *args: str, data: bytes | None = None) -> str:
        self._require_node()
        return execute(["docker", "exec", "-i", self.container, *args], data=data)

    def kube(self, *args: str, data: bytes | None = None) -> str:
        self._require_node()
        if (not self.config.is_file() or
                read(self.receipt).get("config") != sha256(self.config.read_bytes()).hexdigest()):
            raise RuntimeError("Missing or altered local kubeconfig. Repeat up.")
        for arg in args:
            if arg == "--":
                break
            if arg.split("=")[0] in ("--context", "--cluster", "--server", "-s", "--kubeconfig", "--user"):
                raise ValueError("The Kubernetes client is restricted to this lab")
        command = ["kubectl", "--kubeconfig", str(self.config), "--context", "kind-" + self.name,
                   "--cache-dir", str(self.lab.path / "kubectl-cache"), *args]
        try:
            return execute(command, data=data, env=self.env)
        except (RuntimeError, subprocess.TimeoutExpired):
            if data is not None or "apply" in args:
                # Validation errors may include a complete Secret from stdin.
                raise RuntimeError("kubectl rejected input or timed out. Response hidden.") from None
            raise

    def apply(self, manifests: list[dict[str, Any]]) -> None:
        if manifests:
            body = dict(apiVersion="v1", kind="List", items=manifests)
            self.kube("apply", "-f", "-", data=json.dumps(body).encode())

    def load(self, image: str) -> str:
        """Load a local tag or a pre-pulled digest and return its Pod image name.

        kind load --all-platforms can fail when Docker holds only the native
        architecture of a multi-platform image. Export exactly the node platform.
        """
        self._require_node()
        arch = execute(["docker", "version", "--format", "{{.Server.Arch}}"])
        platform = "linux/" + arch
        destination = image
        index = []
        if "@" in image:
            ref, digest = image.rsplit("@sha256:", 1)
            if not re.fullmatch(r"[0-9a-f]{64}", digest):
                raise ValueError("Expected a SHA-256 image digest")
            component = ref.split("/")[-1].split(":")[0]
            destination = f"docker.io/{self.name}/{component}:{digest}"
            index = ["--index-name", destination]
        elif not re.fullmatch(r"[a-z0-9][a-z0-9./_-]*:[A-Za-z0-9_.-]+", image):
            raise ValueError("Expected a local tagged image or pinned digest")
        # A temporary file bounds memory and keeps both child errors observable.
        with tempfile.TemporaryFile(dir=self.lab.path) as archive:
            save = ["docker", "image", "save", "--platform=" + platform, image]
            load = ["docker", "exec", "-i", self.container, "ctr", "--namespace=k8s.io",
                    "images", "import", "--platform=" + platform, *index, "-"]
            subprocess.run(save, stdout=archive, check=True, timeout=300)
            archive.seek(0)
            subprocess.run(load, stdin=archive, stdout=subprocess.DEVNULL, check=True, timeout=300)
        return destination
