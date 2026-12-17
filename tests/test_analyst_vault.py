"""Offline checks for the analyst's vault contract. No models or external servers."""

from __future__ import annotations

from contextlib import closing
from datetime import datetime, timedelta
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from typing import Any
import unittest

from examples.analyst_vault import generate
from second_brain.mcp_server import SecondBrainMCPServer
from tools import build_package


ROOT = Path(__file__).resolve().parents[1]


class AnalystVaultTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve() / "Training vault"
        self.ids = generate(self.root)
        self.areas = self.ids["directions"]
        self.envs = self.ids["environments"]
        self.server = SecondBrainMCPServer(self.root)
        self.addCleanup(self.server.close)

    def call(self, tool: str, *, error: bool = False, **args: Any) -> dict[str, Any]:
        response = self.server.call_tool(tool, args)
        self.assertEqual(response["isError"], error, response)
        if error:
            return response
        result = response["structuredContent"]
        size = len(json.dumps(result, ensure_ascii=False, separators=(",", ":")).encode())
        limit = {"vault_search": 8500, "read_lines": 9000}.get(tool, 9000)
        self.assertLessEqual(size, args.get("max_chars", limit), (tool, size))
        return result

    def snapshot(self) -> dict[Path, bytes]:
        return {p: p.read_bytes() for folder in ("Directions", "Projects", "Notes", "Settings/State")
                for p in (self.root / folder).rglob("*") if p.is_file()}

    def candidates(self, match: str, **filters: str) -> set[str]:
        found = set()
        offset = 0
        while True:
            page = self.call("record_get", type="note", match=match, limit=1, offset=offset, **filters)
            for item in page["items"]:
                card = self.call("record_get", id=item["id"])
                if "environment/v1" in card["aliases"] and match in card["aliases"]:
                    found.add(card["id"])
            if not page["truncated"]:
                return found
            self.assertTrue(page["items"])
            offset += len(page["items"])

    def test_select_environment_by_exact_marker_direction_and_id_across_pages(self) -> None:
        self.call("record_write", action="create", type="note", title="Future",
                  aliases=["environment/v10", "Compare"])
        before = self.snapshot()
        self.assertEqual(self.candidates("environment/v1"), set(self.envs.values()))
        for direction, key in (("it", "shop-lab"), ("personal", "trip-lab"), ("perfumery", "scent-lab")):
            with self.subTest(key=key):
                self.assertEqual(self.candidates("environment/v1", direction=self.areas[direction]), {self.envs[key]})
                self.assertEqual(self.candidates(key), {self.envs[key]})
                self.assertTrue(self.call("record_get", id=self.envs[key])["revision"])
        for alias in ("Сверка", "Compare"):
            self.assertEqual(self.candidates(alias), {self.envs["trip-lab"], self.envs["scent-lab"]})
            self.assertEqual(self.candidates(alias, direction=self.areas["personal"]), {self.envs["trip-lab"]})
        self.assertEqual(self.snapshot(), before)

    def test_shop_has_a_sourced_rule_and_no_embedded_measurement(self) -> None:
        before = self.snapshot()
        shop = self.call("record_get", id=self.envs["shop-lab"])["body"]
        for key in ("shop-lab", "metrics-lab", "shop-prom", "orders-latency", "logs-lab",
                    "shop-loki", "code-lab", "shop/orders", "request_id", "commit_sha"):
            self.assertIn(key, shop)
        for alias in ("Маяк", "Beacon"):
            project = self.call("record_get", type="project", match=alias)["items"][0]
            self.assertIn(project["id"], shop)
            event = self.call("plan_read", action="project_updates", id=project["id"])["events"][0]
            source = event["sources"][0]
            self.assertEqual(source["quote"], event["text"])
            # Full sources carry both forms. The verifier accepts one form per citation.
            citations = [{key: source[key] for key in fields} for fields in (
                ("path", "line", "quote"), ("id", "line", "ref", "quote"),
            )]
            self.assertTrue(self.call("vault_inspect", action="verify_citations", citations=citations)["allVerified"])
            self.assertIn("POST /orders", event["text"])
        other = self.call("record_get", type="project", match="Orbit")["items"][0]
        self.assertNotIn(other["id"], shop)
        self.assertEqual(self.call("vault_search", query="p95", history="include")["totalMatching"], 0)
        for links in (True, False):
            self.assertEqual(self.call("vault_inspect", action="check", links=links)["status"], "ok")
        self.assertEqual(self.snapshot(), before)

    def excerpts(self, query: str, area: str) -> list[str]:
        params = dict(query=query, direction=self.areas[area], history="include",
                      hits_per_file=5, match_mode="all", max_chars=1200)
        hits = []
        offset = 0
        while True:
            page = self.call("vault_search", **params, offset=offset)
            hits.extend(page["items"])
            if not page["truncated"]:
                self.assertEqual(len(hits), page["totalMatching"])
                break
            self.assertGreater(page["nextOffset"], offset)
            offset = page["nextOffset"]
        self.assertTrue(hits)
        items = [{"path": row["path"], "start": row["start"], "end": row["end"]} for row in hits]
        read = self.call("read_lines", items=items, numbered=False)
        self.assertEqual(read["errors"], 0)
        self.assertEqual(len(read["items"]), len(items))
        sources = [{"path": row["path"], "line": row["start"], "quote": row["text"]} for row in read["items"]]
        self.assertTrue(self.call("vault_inspect", action="verify_citations", citations=sources)["allVerified"])
        return [s["quote"] for s in sources]

    def test_local_comparisons_keep_distinct_bookings_zones_and_observation_intervals(self) -> None:
        before = self.snapshot()
        for query in ("Бронь TR42", "Booking TR42"):
            hits = self.excerpts(query, "personal")
            self.assertTrue(any(row.startswith("TR24 · Рейс R8") for row in hits))
            letters = [row for row in hits if row.startswith("TR42 · Рейс R7 · ")]
            self.assertEqual(len(letters), 2)
            times = {}
            for text in letters:
                prefix, time = text.rstrip(".").split(" · Отправление ")
                stamp = time.replace(" UTC", "") if "+" in time else time.replace(" UTC", "+00:00")
                times[prefix[-1]] = datetime.fromisoformat(stamp)
            self.assertEqual(times["2"] - times["1"], timedelta(hours=1))
        for query in ("Журнал проб F03", "Cedar journal"):
            journal = [row for row in self.excerpts(query, "perfumery") if row.startswith("F03 · ")]
            self.assertEqual(len(journal), 2)
            self.assertEqual([row.split(" · ")[1] for row in journal if "24 часа" in row], ["SD1"])
            self.assertEqual([row.split(" · ")[1] for row in journal if "2 часа" in row], ["SD2"])
        self.assertEqual(self.snapshot(), before)

    def test_save_separately_and_recheck_after_conflicting_manual_edit(self) -> None:
        project = self.call("record_get", type="project", match="Маяк")["items"][0]
        pid = project["id"]
        revision = self.call("record_get", id=pid, brief=True)["revision"]
        quote = "2026-12-10 14:02 UTC · Учебный замер POST /orders на интервале 14:00–14:01 UTC."
        action = dict(action="write", field="event", actor="ai", text="Есть замер времени ответа.",
                      id=pid, revision=revision, date="2026-12-10")
        url = "https://example.invalid/panel"
        self.call("project_updates", **action, sources=[{"path": url, "line": 1, "quote": quote}], error=True)
        args = dict(action="create", type="note", direction=self.areas["it"], title="Учебный замер",
                    request_id="sample/observations/001", body=f"{quote}\n{url}\n")
        receipt = self.call("record_write", **args)
        self.assertEqual(self.call("record_write", **args), receipt)
        note = self.call("record_get", id=receipt["id"])
        line = note["body_start"]
        reread = self.call("read_lines", path=note["path"], start=line, end=line, numbered=False)
        self.assertEqual(reread["text"], quote)
        action["sources"] = [{"path": note["path"], "line": line, "quote": quote}]
        self.call("project_updates", **{**action, "date": "2026-12-11"}, error=True)
        change = self.call("record_write", action="edit", id=pid, revision=revision, status="Ручная правка")
        self.call("project_updates", **action, error=True)
        self.assertEqual(self.call("record_get", id=receipt["id"])["revision"], receipt["revision"])
        self.assertEqual(self.call("plan_read", action="project_updates", id=pid)["total"], 1)
        fresh = self.call("record_get", id=pid, brief=True)
        self.assertEqual(fresh["revision"], change["revision"])
        action["revision"] = fresh["revision"]
        for _ in range(2):
            saved = self.call("project_updates", **action)
            self.assertEqual(saved["total"], 2)
            self.assertTrue(saved["events"][0]["sources"][0]["available"])
        with closing(SecondBrainMCPServer(self.root)) as other:
            result = other.call_tool("plan_read", {"action": "project_updates", "id": pid})
            self.assertEqual(result["structuredContent"]["events"][0]["sources"][0]["path"], receipt["path"])
        self.assertEqual(self.call("record_get", id=pid, brief=True)["status"], "Ручная правка")

    def test_update_installs_analysis_and_environment_skills_and_preserves_owned_edits(self) -> None:
        before = self.snapshot()
        manifest = self.root / ".agents/second-brain-manifest.json"
        previous = json.loads(manifest.read_text(encoding="utf-8"))
        self.assertEqual(set(previous["files"]), set(build_package.inventory()))
        installed = {}
        for key in build_package.inventory():
            if not key.startswith((".agents/skills/brain-analyze/", ".agents/skills/brain-environment/",
                                   ".agents/skills/brain-gateway/")):
                continue
            path = self.root / key
            installed[path] = path.read_bytes()
            del previous["files"][key]
            path.unlink()
        for name in ("brain-ask", "brain-record"):
            key = f".agents/skills/{name}/SKILL.md"
            path = self.root / key
            installed[path] = path.read_bytes()
            path.write_bytes(b"earlier package\n")
            previous["files"][key] = hashlib.sha256(path.read_bytes()).hexdigest()
        manifest.write_text(json.dumps(previous), encoding="utf-8")
        self.call("vault_check", action="install_skills")
        for path, content in installed.items():
            self.assertEqual(path.read_bytes(), content)
        self.assertEqual(self.call("vault_check", action="install_skills")["filesChanged"], 0)
        for relative in ("brain-gateway/references/rules.md", "brain-analyze/SKILL.md", "brain-environment/scripts/environment.py"):
            skill = self.root / ".agents/skills" / relative
            local = skill.read_bytes() + b"\n# Local policy.\n"
            skill.write_bytes(local)
            self.call("vault_check", action="install_skills", error=True)
            self.assertEqual(skill.read_bytes(), local)
            skill.write_bytes(installed[skill])
        self.assertEqual(self.snapshot(), before)

    def test_generator_cli_works_outside_checkout_and_refuses_existing_destination(self) -> None:
        dest = self.root.parent / "Second sample"
        command = [sys.executable, str(ROOT / "examples/analyst_vault.py"), str(dest)]
        result = subprocess.run(command, cwd=dest.parent, check=True, text=True, capture_output=True)
        data = json.loads(result.stdout)
        self.assertEqual(data["vault"], str(dest))
        self.assertEqual(set(data["environments"]), set(self.envs))
        self.assertTrue((dest / ".agents/skills/brain-analyze/references/incident.md").is_file())
        before = self.snapshot()
        with self.assertRaises(FileExistsError):
            generate(self.root)
        self.assertEqual(self.snapshot(), before)
