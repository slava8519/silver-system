"""Private kind lifecycle checks. No Docker daemon or user's kubeconfig needed."""
from __future__ import annotations

import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from lab.analyst import cluster, runtime


class ClusterTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name).resolve()
        self.external = root / "outside"
        self.external.write_text("external context")
        for change in (patch.dict(os.environ, KUBECONFIG=str(self.external)), patch.object(runtime, "BASE", root)):
            change.start()
            self.addCleanup(change.stop)
        self.lab = runtime.Lab("sample", create=True)
        self.c = cluster.Cluster(self.lab)
        self.commands: list[list[str]] = []
        self.nodes: list[str] = []
        self.owner = self.c.name
        self.uid = "c" * 64
        self.client_error = False
        runner = patch.object(cluster, "execute", self.execute)
        runner.start()
        self.addCleanup(runner.stop)

    def execute(self, args: list[str], **kwargs: object) -> str:
        self.commands.append(args)
        if args[0] in ("kind", "kubectl"):
            env = kwargs["env"]
            assert isinstance(env, dict)
            self.assertEqual(env["KUBECONFIG"], str(self.c.config))
            self.assertEqual(env["KIND_EXPERIMENTAL_DOCKER_NETWORK"], self.c.network)
            self.assertNotIn(str(self.external), args)
        if args[0] == "kind":
            self.assertEqual(args[-2:], ["--name", self.c.name])
            if args[1] == "create":
                self.assertIn(cluster.NODE_IMAGE, args)
                self.nodes = [self.c.container]
                self.c.config.write_text("own context")
            elif args[1] == "get":
                return "new context"
            elif args[1] == "delete":
                self.nodes = []
            return ""
        if args[0] == "kubectl":
            self.assertIn("kind-" + self.c.name, args)
            self.assertIn(str(self.c.config), args)
            if args[-3:] == ["apply", "-f", "-"]:
                self.assertNotIn("private-input", " ".join(args))
                self.assertEqual(json.loads(kwargs["data"])["kind"], "List")
                if self.client_error:
                    raise RuntimeError("private-input")
            return "ok"
        if args[:2] == ["docker", "ps"]:
            self.assertIn("label=" + cluster.CLUSTER_LABEL + "=" + self.c.name, args)
            return "\n".join(self.nodes)
        if args[:3] == ["docker", "network", "inspect"]:
            self.assertEqual(args[3], self.c.network)
            return self.owner
        if args[:2] == ["docker", "inspect"]:
            if args[3] == "{{.Id}}":
                return self.uid
            if args[3] == "{{.State.Running}}":
                return "true"
            if ".IPAddress" in args[3]:
                self.assertIn(self.c.network, args[3])
                return "172.20.0.4"
            return " ".join((self.uid, cluster.NODE_IMAGE, "control-plane", self.c.network))
        if args[:2] == ["docker", "version"]:
            return "arm64"
        raise AssertionError(args)

    def test_repeat_and_delete_touch_only_local_config_and_node(self) -> None:
        self.c.create()
        self.c.create()
        self.assertEqual(self.c.config.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.c.node_ip(), "172.20.0.4")
        with patch.object(self.lab, "dc", return_value="b" * 64):
            self.assertEqual(self.c.service_ip("tempo"), "172.20.0.4")
        self.c.delete()
        self.c.delete()
        self.assertFalse(self.c.receipt.exists())
        self.assertFalse(self.c.config.exists())
        self.assertEqual(self.external.read_text(), "external context")
        self.assertEqual([cmd[1] for cmd in self.commands if cmd[0] == "kind"], ["create", "get", "delete"])

    def test_no_adoption_or_removal_of_unrelated_nodes(self) -> None:
        self.nodes = [self.c.container]
        for operation in (self.c.create, self.c.delete):
            with self.assertRaises(RuntimeError):
                operation()
        self.nodes = []
        self.owner = "someone-else"
        with self.assertRaises(RuntimeError):
            self.c.create()
        self.assertFalse(any(args[0] == "kind" for args in self.commands))
        self.owner = self.c.name
        self.c.create()
        self.nodes.append("other")
        with self.assertRaises(RuntimeError):
            self.c.delete()
        self.nodes.pop()
        self.uid = "d" * 64
        with self.assertRaises(RuntimeError):
            self.c.delete()
        self.assertTrue(self.c.receipt.is_file())
        self.assertFalse(any(args[:2] == ["kind", "delete"] for args in self.commands))

    def test_wrong_context_tampering_and_symlink_are_rejected(self) -> None:
        self.c.create()
        for arg in ("--context=external", "--kubeconfig", "--server", "--cluster=external", "-s"):
            with self.assertRaises(ValueError):
                self.c.kube("get", "pods", arg)
        self.c.config.write_text("foreign")
        with self.assertRaises(RuntimeError):
            self.c.kube("get", "pods")
        self.c.config.unlink()
        self.c.config.symlink_to(self.external)
        with self.assertRaises(ValueError):
            self.c.delete()
        self.assertEqual(self.external.read_text(), "external context")

    def test_apply_does_not_log_a_rejected_secret(self) -> None:
        self.c.create()
        manifest = {"kind": "Secret", "stringData": {"dummy": "private-input"}}
        self.c.apply([manifest])
        self.client_error = True
        with self.assertRaisesRegex(RuntimeError, "hidden") as caught:
            self.c.apply([manifest])
        self.assertNotIn("private-input", str(caught.exception))

    def test_image_import_is_native_and_returns_manifest_reference(self) -> None:
        self.c.create()
        with patch.object(cluster.subprocess, "run") as process:
            tag = self.c.name + "/order:r1"
            self.assertEqual(self.c.load(tag), tag)
            self.assertNotIn("--index-name", process.call_args.args[0])
            digest = "a" * 64
            name = self.c.load("postgres:16@sha256:" + digest)
            self.assertEqual(name, f"docker.io/{self.c.name}/postgres:{digest}")
            self.assertIn(name, process.call_args.args[0])
            for call in process.call_args_list:
                self.assertIn("--platform=linux/arm64", call.args[0])
                self.assertTrue(call.kwargs["check"])
            for bad in ("untagged", "--help", "redis@sha256:abc"):
                with self.assertRaises(ValueError):
                    self.c.load(bad)
