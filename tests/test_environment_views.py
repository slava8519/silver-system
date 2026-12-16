"""Public HTTP views of the same ordinary Markdown notes read by the analyst."""
from __future__ import annotations

from http.client import HTTPConnection
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from threading import Thread
from typing import Any
from unittest import TestCase
from unittest.mock import patch
from urllib.parse import unquote, urlencode

from examples.analyst_vault import generate
from second_brain.core import storage
from second_brain.core.citations import line_ref
from second_brain.interfaces.web.webserver import server
from second_brain.mcp_server import SecondBrainMCPServer
from second_brain.okr.api import KeyResults
from second_brain.planning.api import GanttGroups, Planning
from second_brain.search import search_index
from second_brain.vault.api import find_references


class EnvironmentViewTests(TestCase):
    def setUp(self) -> None:
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve() / "Training"
        ids = generate(self.root, with_analyses=True)
        self.areas = ids["directions"]
        self.envs = ids["environments"]
        self.mcp = SecondBrainMCPServer(self.root)
        self.addCleanup(self.mcp.close)
        self.service = server(self.root, port=0, language="ru")
        worker = Thread(target=self.service.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        worker.start()
        self.addCleanup(worker.join, 5)
        self.addCleanup(self.service.server_close)
        self.addCleanup(self.service.shutdown)

    def api(self, endpoint: str, *, data: dict[str, Any] | None = None, status: int = 200,
            **query: str) -> dict[str, Any]:
        client = HTTPConnection("127.0.0.1", self.service.server_port, timeout=5)
        try:
            client.request("GET" if data is None else "POST", "/api/" + endpoint + "?" + urlencode(query),
                           body=None if data is None else json.dumps(data), headers={"Content-Type": "application/json", "Origin": f"http://127.0.0.1:{self.service.server_port}",
                                                                                     "X-Brain-Vault": self.service.vault_binding})
            response = client.getresponse()
            result: dict[str, Any] = json.load(response)
            self.assertEqual(response.status, status, result)
            return result
        finally:
            client.close()

    def create(self, title: str, body: str, *, marker: str = "environment/v1", **fields: Any) -> dict[str, Any]:
        return self.api("records/create", status=201, data={"title": title, "type": "note", "aliases": [marker],
                                                          "body": body, **fields})

    def test_examples_are_backward_compatible_and_catalogue_never_expands_bodies(self) -> None:
        navigation = self.mcp.call_tool("vault_inspect", {"action": "check", "links": True})["structuredContent"]
        self.assertEqual((navigation["scope"], navigation["status"]), ("links", "ok"))
        with patch.object(storage, "read_record", side_effect=AssertionError("catalogue read a body")):
            listing = self.api("workspace")["records"]
        self.assertFalse(any("body" in item or "environment" in item for item in listing))
        for area, key in zip(("it", "personal", "perfumery"), ("shop-lab", "trip-lab", "scent-lab")):
            with self.subTest(key=key):
                identifier = self.envs[key]
                direction = self.api("record", id=self.areas[area], view="current")
                self.assertIn(identifier, {row["id"] for row in direction["environments"]})
                card = self.api("record", id=identifier)
                view = card["environment"]
                self.assertTrue(view["sections"]["scope"])
                self.assertTrue(view["sections"]["sources"])
                self.assertFalse(view["warnings"])
                self.assertEqual(self.api("record", path=card["path"])["environment"], view)
                mcp_card = self.mcp.call_tool("record_get", {"id": identifier})["structuredContent"]
                self.assertNotIn("environment", mcp_card)
                self.assertEqual(mcp_card["revision"], card["revision"])
                self.assertEqual(mcp_card["body"], card["body"])
                self.assertLess(len(json.dumps(mcp_card, ensure_ascii=False).encode()), 4096)
                saved, = view["analyses"]
                mapped, = self.api("map", action="group", id=identifier, group="notes")["items"]
                self.assertEqual(mapped["id"], saved["id"])
                self.assertIn("- environment: " + identifier, self.api("map/source", **mapped["source"])["text"])
                detail = self.api("record", id=saved["id"])["analysis"]
                self.assertEqual(detail["environment"]["id"], identifier)
                evidence = detail["sections"]["evidence"]
                citations = re.findall(r"\(([^()\s]+\.md)#L(\d+)@([0-9a-f]{64})\)", evidence)
                self.assertTrue(citations)
                for name, line, revision in citations:
                    doc = self.api("record", path="Notes/" + unquote(name))
                    self.assertEqual(doc["revision"], revision)
                    self.assertGreaterEqual(int(line), doc["body_start"])
                    self.assertTrue(doc["raw"].splitlines()[int(line) - 1])
        project = next(item for item in listing if item["type"] == "project" and "Маяк" in item["aliases"])
        legacy = self.create("Original shop syntax", "## Связи и проверка\n"
                             f"Проект «Маяк» [Ссылка](../Projects/old.md), ID {project['id']}.\n")
        links = self.api("record", id=legacy["id"])["environment"]
        self.assertEqual(links["projectIds"], [project["id"]])
        self.assertEqual(links["projects"][0]["title"], project["title"])

    def test_environment_sources_share_file_lines_with_mcp_and_translate_only_diagnostics(self) -> None:
        rows = [
            "- mcp: metrics", "- logs-lab — события",
            "- context: metrics | Shop | Main | current | 2024-12-01 | Заказы",
            "- context: logs-lab | Shop | Log | candidate | - | Уточнить",
            "- context: metrics | Shop | Missing | current | - | Check date",
            "- context: other | Shop | Orphan | candidate | - | Check source",
            "- context: metrics | Shop | Old | current | 2024-12-01 | Дубль",
            "- context: metrics | Shop | Old | retired | - | Дубль",
        ]
        created = self.create("Shared sources", "## Purpose\nShop\n## Scope\nSample\n## Sources\n" + "\n".join(rows))
        path = self.root / created["path"]
        path.write_bytes(path.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))
        detail = self.api("record", path=created["path"], lang="en")
        view = detail["environment"]
        self.assertEqual(view["sourceKeys"], ["metrics", "logs-lab"])
        self.assertEqual(len(view["warnings"]), 3)
        self.assertNotRegex(" ".join(view["warnings"]), "[А-Яа-я]")
        self.assertEqual([row["purpose"] for row in view["sourceContexts"]], ["Заказы", "Уточнить"])
        for row in view["sourceContexts"]:
            lookup = {"id": created["id"], "source_key": row["source"]}
            result = self.mcp.call_tool("record_get", lookup)["structuredContent"]
            self.assertEqual(result["items"], [row])
            self.assertEqual(result["revision"], detail["revision"])
            self.assertIn(row["purpose"], detail["raw"].splitlines()[row["line"] - 1])
        self.assertNotIn("sourceContexts", json.dumps(self.api("workspace")))

    def test_explicit_bidirectional_many_to_many_links_without_name_or_area_guessing(self) -> None:
        area = self.areas["it"]
        projects = [self.create("Twin", "", type="project", direction=area)["id"] for _ in range(3)]
        first, second, unrelated = projects
        shared = self.create("Shared", f"""## Purpose
Review documents
## Scope
Offline
## Objects
- One
- Two
## Sources
Manual notes
## Matching
By reference
## Links and verification
- project: {first}
- project: {second} [Twin](../Projects/Twin.md)
- project: {first}
~~~
- project: {unrelated}
~~~
<!--
- project: {unrelated}
-->
%%
- project: {unrelated}
%%
### Unrelated example
- project: {unrelated}
## Free text
- project: {unrelated}
""", direction=area)
        another = self.create("Shared", f"## Связи и проверка\n- project: {second}")
        view = self.api("record", id=shared["id"])["environment"]
        self.assertEqual(view["projectIds"], [first, second])
        self.assertEqual([p["id"] for p in view["projects"]], [first, second])
        self.assertEqual(view["sections"]["objects"], "- One\n- Two")
        self.assertNotIn("Free text", view["sections"]["verification"])
        self.assertEqual(view["warnings"], [])
        for project, expected in ((first, {shared["id"]}), (second, {shared["id"], another["id"]}), (unrelated, set())):
            current = self.api("record", id=project, view="current")
            self.assertEqual({row["id"] for row in current["environments"]}, expected)
            self.assertNotIn("body", current)
            self.assertEqual(self.api("record", id=project)["environments"], current["environments"])
        self.assertNotIn(another["id"], {row["id"] for row in self.api("record", id=area)["environments"]})
        self.assertIn(shared["id"], {ref["id"] for ref in find_references(self.root, first)})

    def test_analysis_is_linked_by_a_single_stable_id_and_stays_an_editable_note(self) -> None:
        for index, identifier in enumerate(self.envs.values()):
            with self.subTest(identifier=identifier):
                before = self.api("record", id=identifier)
                body = ("## Question\nCompare\n## Conclusion\nUnknown\n## Evidence\nNo measurements\n"
                        "## Limitations\nOffline\n## Next check\nRead again\n## Links\n"
                        f"- environment: {identifier} [Label](renamed.md)\n## Owner\nKeep this.\n")
                data = {"type": "note", "title": "Analysis", "aliases": ["Mine", "analysis/v1"],
                        "body": body, "requestId": f"analysis/{index}"}
                receipt = self.api("records/create", data=data, status=201)
                self.assertEqual(receipt, self.api("records/create", data=data, status=201))
                note = self.api("record", id=receipt["id"])
                view = note["analysis"]
                self.assertEqual(view["environmentId"], identifier)
                self.assertEqual(view["environment"]["title"], before["title"])
                self.assertEqual(view["sections"]["next"], "Read again")
                self.assertEqual(view["warnings"], [])
                reread = self.api("record", id=identifier)
                self.assertEqual(reread["revision"], before["revision"])
                self.assertIn(note["id"], {row["id"] for row in reread["environment"]["analyses"]})
                self.assertNotIn("Keep this.", json.dumps(reread))
                path = self.root / note["path"]
                with path.open("a", encoding="utf-8") as file:
                    file.write("Another manual line.\n")
                self.api("records/edit", status=409, data={"id": note["id"], "revision": note["revision"],
                                                          "body": body.replace("Compare", "Retry")})
                fresh = self.mcp.call_tool("record_get", {"id": note["id"]})["structuredContent"]
                self.assertEqual(fresh["body"], body + "Another manual line.\n")
                self.assertLess(len(json.dumps(fresh, ensure_ascii=False).encode()), 4096)

    def test_missing_ambiguous_and_invalid_links_warn_without_rewriting_markdown(self) -> None:
        env = self.envs["shop-lab"]
        for aliases in (["environment/v10"], ["ENVIRONMENT/v1"], ["analysis/v10"], ["analysis/v1", "environment/v1"]):
            item = self.create("An ordinary note", f"## Links\n- environment: {env}", aliases=aliases)
            current = self.api("record", id=item["id"])
            self.assertNotIn("environment", current)
            self.assertNotIn("analysis", current)
        for link, unresolved in (
            ("- environment: missing", "missing"),
            (f"- environment: {self.areas['it']}", self.areas["it"]),
            (f"- environment: {env}\n- environment: {env}", None),
            (f"- environment: {env}\n## Links\n- environment: another", None),
            (f"- environment: {env} trailing words", None),
            (f"- environment: {env} [A](a.md) [B](b.md)", None),
            (f"  - environment: {env}", None),
            (f"~~~\n- environment: {env}\n~~~", None),
        ):
            with self.subTest(link=link):
                note = self.create("Analysis", "## Вывод\nСтраница не найдена.\n## Связи\n" + link,
                                   marker="analysis/v1")
                view = self.api("record", id=note["id"], lang="en")["analysis"]
                self.assertIsNone(view["environment"])
                self.assertEqual(view["environmentId"], unresolved)
                self.assertTrue(view["warnings"])
                self.assertTrue(any("environment" in msg for msg in view["warnings"]))
                self.assertNotRegex(" ".join(view["warnings"]), "[А-Яа-я]")
                self.assertEqual(view["sections"]["conclusion"], "Страница не найдена.")
                self.assertNotIn(note["id"], {row["id"] for row in self.api("record", id=env)["environment"]["analyses"]})
        partial = self.create("Incomplete", "## Связи и проверка\n- project: unknown\n- project: bad syntax\n")
        card = self.api("record", id=partial["id"])
        self.assertEqual(card["raw"], partial["raw"])
        self.assertEqual(card["environment"]["projects"], [])
        self.assertTrue(card["environment"]["warnings"])

    def test_links_do_not_guess_when_an_id_is_duplicated(self) -> None:
        target = self.create("Unique name", "## Purpose\nCompare")
        analysis = self.create("Analysis", "## Links\n- environment: " + target["id"], marker="analysis/v1")
        self.assertIn(analysis["id"], {ref["id"] for ref in find_references(self.root, target["id"])})
        path = self.root / target["path"]
        path.with_name("copy.md").write_bytes(path.read_bytes())
        linked = self.api("record", id=analysis["id"])["analysis"]
        self.assertIsNone(linked["environment"])
        self.assertTrue(linked["warnings"])
        opened = self.api("record", path=target["path"])
        self.assertEqual(opened["body"], target["body"])
        self.assertNotIn("environment", opened)
        self.assertTrue(opened["warnings"])
        self.assertFalse(self.api("search", q="Unique name", cards="1")["cards"])

    def test_reverse_links_reuse_header_scan_and_never_read_unmarked_notes(self) -> None:
        project = self.create("Target", "", type="project")
        extra = self.create("Plain", "Manual text", aliases=["environment/v10"])
        mark = self.create("Marked", f"## Связи и проверка\n- project: {project['id']}")
        with patch.object(storage, "iter_markdown_paths", wraps=storage.iter_markdown_paths) as walks, \
                patch.object(storage, "read_record", wraps=storage.read_record) as reads:
            result = self.api("record", id=project["id"], view="current")
        self.assertEqual([row["id"] for row in result["environments"]], [mark["id"]])
        self.assertEqual(walks.call_count, 1)
        opened = [call.args[0] for call in reads.call_args_list]
        self.assertNotIn(self.root / extra["path"], opened)
        self.assertEqual(opened.count(self.root / mark["path"]), 1)

    def test_map_and_lifecycle_share_direct_source_rows_without_extra_scans(self) -> None:
        project = self.create("Archive target", "", type="project", aliases=[])
        declaration = "- project: " + project["id"]
        plain = self.create("Manual note", "## Links and verification\n" + declaration, aliases=[])
        env = self.create("Shared", f"## Links and verification\n{declaration}\n{declaration} [Ref](other.md)\n")
        analysis = self.create("Analysis", "## Связи\n- environment: " + env["id"], marker="analysis/v1")
        with patch.object(storage, "read_header", wraps=storage.read_header) as headers:
            references = find_references(self.root, project["id"])
        self.assertEqual([item["id"] for item in references], [env["id"]])
        opened = [call.args[0] for call in headers.call_args_list]
        self.assertEqual(len(opened), len(set(opened)))

        def related(identifier: str, group: str) -> list[dict[str, Any]]:
            items: list[dict[str, Any]] = self.api("map", action="group", id=identifier, group=group)["items"]
            return items

        with patch.object(storage, "read_record", wraps=storage.read_record) as reads:
            linked_env, = related(project["id"], "notes")
        paths = [call.args[0] for call in reads.call_args_list]
        self.assertEqual(paths.count(self.root / env["path"]), 1)
        self.assertEqual(linked_env["id"], env["id"])
        self.assertEqual(linked_env["noteRole"], "environment")
        self.assertNotIn("body", linked_env)
        self.assertEqual(related(plain["id"], "projects"), [])
        linked_project, = related(env["id"], "projects")
        self.assertEqual(linked_project["id"], project["id"])
        self.assertEqual(linked_env["source"], linked_project["source"])
        linked_analysis, = related(env["id"], "notes")
        self.assertEqual(linked_analysis["noteRole"], "analysis")
        self.assertEqual(related(analysis["id"], "notes")[0]["source"], linked_analysis["source"])
        for owner, row, expected in ((env, linked_env, declaration),
                                     (analysis, linked_analysis, "- environment: " + env["id"])):
            self.assertEqual(row["source"]["line"], owner["body_start"] + 1)
            self.assertEqual(self.api("map/source", **row["source"])["text"], expected)
        self.api("records/edit", data={"id": env["id"], "revision": env["revision"], "aliases": ["environment/v10"]})
        self.api("map/source", status=409, **linked_env["source"])
        self.assertFalse(related(project["id"], "notes"))
        self.assertFalse(find_references(self.root, project["id"]))
        self.assertTrue(related(analysis["id"], "notes")[0]["missing"])
        self.assertFalse(related(env["id"], "notes"))

    def test_palette_preserves_plan_group_and_standalone_task_destinations(self) -> None:
        work = Planning(self.root)
        project = storage.read_record(storage.create(self.root, "project", "Релиз", direction=self.areas["it"]))
        member = work.create_task("Проверить сборку", project=project["id"])
        task = work.create_task("Внеплановая экспертиза", direction=self.areas["it"])
        with (self.root / task["path"]).open("a", encoding="utf-8") as file:
            file.write("\nРучная проверка экспертизы <!-- указатель -->\n")
        plan = work.create_plan("План квартала")
        work.add_task(plan["id"], member["id"])
        goal = KeyResults(self.root).create_objective("Стабильная поставка", plan_id=plan["id"], direction=self.areas["it"])
        groups = GanttGroups(self.root)
        group = groups.detail(plan["id"], "group", "outside")
        groups.edit(plan["id"], "group", "outside", {"field": "brief", "text": "Резервирование слота",
                                                     "revision": group["revision"], "actor": "manual"})
        def find(query: str, scope: str) -> dict[str, Any]:
            return self.api("search", q=query, cards="1", scope=scope)["items"][0]

        obj = find("Стабильная поставка", "objective")
        self.assertEqual((obj["id"], obj["planId"]), (goal["id"], plan["id"]))
        row = find("Резервирование слота", "plan")
        self.assertEqual((row["type"], row["planId"], row["groupKey"]), ("gantt_group", plan["id"], "outside"))
        solo = find("Ручная проверка экспертизы", "task")
        self.assertEqual(solo["id"], task["id"])
        raw = (self.root / task["path"]).read_text(encoding="utf-8").splitlines()
        self.assertIn("<!--", raw[solo["start"] - 1])
        self.assertEqual(solo["ref"], line_ref(raw[solo["start"] - 1]))

    def test_palette_numbers_are_whole_tokens_in_names_and_aliases(self) -> None:
        wanted = self.create("Этап 2", "Текст", aliases=["Выпуск 2"])
        self.create("Этап 2026", "Текст", aliases=["Выпуск 21"])
        for query in ("Этап 2", "Выпуск 2", "2"):
            result = self.api("search", q=query, cards="1", scope="note")
            names = [row["id"] for row in result["cards"] if row["title"].startswith("Этап ")]
            self.assertEqual(names, [wanted["id"]], query)
        exact = self.create("Предрелиз 3.2", "Текст", aliases=["Подэтап 7"])
        self.create("Предрелиз 3.20", "Текст", aliases=["Подэтап 71"])
        for query in ("релиз 3.2", "этап 7"):
            result = self.api("search", q=query, cards="1", scope="note")
            self.assertEqual([row["id"] for row in result["cards"]], [exact["id"]], query)

    def test_palette_structured_queries_match_each_name_independently(self) -> None:
        first = self.create("Вершина", "Other body\n" * 25, aliases=["Ирисовая тропа", "Панорама"])
        second = self.create("Склон", "Other body", aliases=["Ирисовая тропа", "Долина"])
        for query, expected in (
            ('"Вершина"', [first]),
            ("Вершине", [first]),
            ('"Ирисовая тропа"', [first, second]),
            ("Вершина OR Долина", [first, second]),
            ("Верш OR Ирисовая", [first, second]),
            ('"тропа Панорама"', []),
            ("Вершина Панорама", []),
        ):
            with self.subTest(query=query):
                result = self.api("search", q=query, cards="1", scope="note")
                self.assertCountEqual([row["id"] for row in result["cards"]], [row["id"] for row in expected])
                self.assertEqual(result["items"], [])

    def test_palette_splits_names_from_real_lines_in_the_same_search_transaction(self) -> None:
        legacy = self.api("search", q="Сверка")
        self.assertNotIn("cards", legacy)
        with patch.object(search_index, "unified_current", wraps=search_index.unified_current) as transactions, \
                patch.object(storage, "read_record", side_effect=AssertionError("unexpected full scan")):
            result = self.api("search", q="Сверка", cards="1")
        self.assertEqual(transactions.call_count, 1)
        self.assertEqual(result["items"], [])
        self.assertEqual({card["id"] for card in result["cards"]}, {self.envs["trip-lab"], self.envs["scent-lab"]})
        self.assertEqual(len({card["directionTitle"] for card in result["cards"]}), 2)
        self.assertTrue(all("environment/v1" in card["aliases"] for card in result["cards"]))
        self.assertLess(len(json.dumps(result, ensure_ascii=False).encode()), 2000)
        self.assertEqual(self.api("search", q="Сверка", cards="1", scope="project")["cards"], [])
        self.assertEqual(self.api("search", q="Сверка", cards="1", scope=",")["cards"], [])
        self.assertEqual(self.api("search", q="", cards="1")["cards"], [])
        person = self.mcp.call_tool("people_manage", {"action": "create", "name": "PalettePerson"})
        self.assertFalse(person["isError"])
        self.assertEqual(self.api("search", q="PalettePerson", cards="1")["cards"], [])
        self.create("Empty", "", aliases=["MyAlias", "alias two", "to"])
        self.assertEqual(self.api("search", q="MyAlias", cards="1")["items"], [])
        self.assertFalse(self.api("search", q="MyAlias alias", cards="1")["cards"])
        self.assertEqual(self.api("search", q="to", cards="1", limit="1")["cards"][0]["title"], "Empty")
        self.create("Later", "", aliases=["MyAlias exact"])
        self.create("MyAlias", "", aliases=[])
        priority = self.api("search", q="MyAlias", cards="1", limit="2")
        self.assertEqual([row["title"] for row in priority["cards"]], ["MyAlias", "Empty"])
        record = self.create("Ёлочка", "A different first line\n- Ёлочка\n")
        split = self.api("search", q="елочка", cards="1")
        self.assertEqual(split["cards"][0]["id"], record["id"])
        self.assertEqual(split["items"][0]["text"], "- Ёлочка")
        self.assertEqual(split["items"][0]["start"], record["body_start"] + 1)
        self.assertEqual(split["items"][0]["revision"], record["revision"])
        project = self.create("Project", "", type="project")
        self.api("project-brief", data={"id": project["id"], "revision": project["revision"], "text": "BriefMatch"})
        hit = self.api("search", q="BriefMatch", cards="1")["items"][0]
        self.assertEqual(hit["revision"], self.api("record", id=project["id"])["revision"])
