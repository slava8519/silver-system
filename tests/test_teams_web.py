import http.client
import json
from pathlib import Path
import tempfile
import threading
import unittest

from second_brain.core import storage
from second_brain.interfaces.web.webserver import server


class TeamsWebTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = storage.initialize(Path(tmp.name) / "Vault")
        self.httpd = server(self.root, 0, mode="work")
        worker = threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": 0.01})
        worker.start()
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(worker.join)
        self.addCleanup(self.httpd.shutdown)

    def request(self, path, data=None, status=200):
        conn = http.client.HTTPConnection("127.0.0.1", self.httpd.server_port, timeout=5)
        try:
            conn.request("GET" if data is None else "POST", "/api/" + path,
                         body=None if data is None else json.dumps(data), headers={"Content-Type": "application/json", "Origin": f"http://127.0.0.1:{self.httpd.server_port}",
                                                                                   "X-Brain-Vault": self.httpd.vault_binding})
            response = conn.getresponse()
            result = json.loads(response.read())
            self.assertEqual(response.status, status, result)
            return result
        finally:
            conn.close()

    def test_inbox_and_directory_remain_available_with_unrelated_broken_notes(self):
        direction = storage.create(self.root, "direction", "Дом")
        identifier = storage.read_record(direction)["id"]
        # A direction can move between any of the three managed record folders.
        moved = self.root / "Projects" / "area.md"
        moved.write_bytes(direction.read_bytes().replace(b"---\n", b"---\n" + b"# metadata\n" * 300, 1))
        direction.unlink()
        person = self.request("people/create", {"name": "Ира", "requestId": "person"}, 201)
        team = self.request("teams/create", {"name": "Семья", "requestId": "team"}, 201)
        before = self.request("workspace/context?directions=1")
        self.assertEqual(before, {"name": "Vault", "directions": [{"id": identifier, "title": "Дом"}]})

        notes = self.root / "Notes"
        header = '---\ntype: note\nschema_version: 1\nid: note-{}\ntitle: Note\n---\n'
        for n in range(100):
            (notes / f"{n}.md").write_text(header.format(n) + "x" * 2048)
        (notes / "duplicate.md").write_text(header.format(5))
        (notes / "broken.md").write_bytes(b'---\nid: bad\ntype: note\ntitle: "broken\n---\n')
        self.request("workspace", status=400)
        self.assertEqual(self.request("workspace/context"), {"name": "Vault"})
        self.assertEqual(self.request("workspace/context?directions=1"), before)
        self.assertEqual(self.request("inbox/rules")["items"][0]["direction"], identifier)
        self.assertEqual(self.request("people")["items"][0]["id"], person["id"])
        self.assertEqual(self.request("people?direction=" + identifier)["total"], 0)
        self.assertEqual(self.request("person?id=" + person["id"])["name"], "Ира")
        self.assertEqual(self.request("team?id=" + team["id"])["name"], "Семья")
        self.assertIsNone(self.request("people/context")["owner"])
        self.request("inbox/text", {"text": "Новый материал"}, 201)
        self.assertEqual(len(self.request("inbox")["items"]), 1)

    def test_empty_directory_namesakes_two_teams_and_independent_context(self):
        ctx = self.request("people/context")
        self.assertEqual((ctx["owner"], ctx["team"], self.request("teams")["items"]), (None, None, []))
        people = [self.request("people/create", {"name": "Ира", "requestId": key}, 201) for key in ("a", "b")]
        teams = [self.request("teams/create", {"name": name, "requestId": name}, 201) for name in ("A", "B")]
        for url in ("people", "teams"):
            first = self.request(url + "?limit=1")
            second = self.request(url + "?limit=1&offset=1")
            self.assertEqual((first["total"], second["total"]), (2, 2))
            self.assertNotEqual(first["items"][0]["path"], second["items"][0]["path"])
            if url == "people":
                self.assertEqual([p["name"] for p in first["items"] + second["items"]], ["Ира", "Ира"])

        person, other = people
        self.assertEqual(self.request("person?id=" + person["id"])["facts"], [])
        for team in teams:
            self.request("teams/member", {"id": team["id"], "person": person["id"], "present": True,
                                         "revision": team["revision"]})
        self.assertEqual(self.request("person/teams?id=" + person["id"])["total"], 2)
        state = self.request("people/context", {"revision": ctx["revision"], "owner": other["id"]})
        self.assertIsNone(state["team"])
        state = self.request("people/context", {"revision": state["revision"], "team": teams[0]["id"]})
        self.assertEqual([p["id"] for p in state["members"]], [person["id"]])
        self.assertEqual(state["owner"]["id"], other["id"])
        state = self.request("people/context", {"revision": state["revision"], "owner": None})
        self.assertEqual((state["owner"], state["team"]["id"]), (None, teams[0]["id"]))
        state = self.request("people/context", {"revision": state["revision"], "team": None})
        self.assertEqual(state["members"], [])
        first = self.request("team?id=" + teams[0]["id"])
        after = self.request("teams/member", {"id": first["id"], "person": person["id"], "present": False,
                                              "revision": first["revision"]})
        self.assertEqual(after["members"], [])
        remaining, = self.request("person/teams?id=" + person["id"])["items"]
        self.assertEqual(remaining["id"], teams[1]["id"])

    def test_stale_team_revision_and_malformed_context_do_not_overwrite_manual_work(self):
        team = self.request("teams/create", {"name": "Начальное имя", "requestId": "key"}, 201)
        path = self.root / team["path"]
        with path.open("a", encoding="utf-8") as f:
            f.write("\nРучное примечание владельца.\n")
        before = path.read_bytes()
        edit = {"id": team["id"], "name": "Новое имя", "revision": team["revision"]}
        self.request("teams/rename", edit, 409)
        self.assertEqual(path.read_bytes(), before)
        latest = self.request("team?id=" + team["id"])
        self.assertEqual(self.request("teams/rename", {**edit, "revision": latest["revision"]})["name"], "Новое имя")
        self.assertIn("Ручное примечание", path.read_text())
        self.request("people/context", {"team": team["id"]}, 400)
        current = self.request("people/context")
        self.assertIsNone(current["team"])
        self.request("people/context", {"owner": None, "unexpected": True, "revision": current["revision"]}, 400)
        self.request("teams/member", {"id": team["id"], "person": "a", "present": "false",
                                      "revision": latest["revision"]}, 400)

    def test_org_structure_endpoints_and_directory_filters(self):
        # Static asset /people/org-tree.js is served cleanly in both ru and en paths
        conn = http.client.HTTPConnection("127.0.0.1", self.httpd.server_port, timeout=5)
        try:
            for asset in ("/people/org-tree.js", "/en/people/org-tree.js"):
                conn.request("GET", asset)
                resp = conn.getresponse()
                body = resp.read().decode("utf-8")
                self.assertEqual(resp.status, 200)
                self.assertIn("renderOrgTree", body)
        finally:
            conn.close()

        ceo = self.request(
            "people/create",
            {"name": "Директор Тест", "requestId": "ceo", "placement": "directory", "role": "CTO"},
            201,
        )
        owner = self.request(
            "people/create",
            {"name": "Владелец Тест", "requestId": "owner", "placement": "root", "role": "Head of QA"},
            201,
        )
        colleague = self.request(
            "people/create",
            {
                "name": "Инженер Поиска",
                "requestId": "eng",
                "placement": "directory",
                "role": "Performance Engineer",
                "focus": "k6 load tests",
                "contacts": {"telegram": "@perf_eng"},
            },
            201,
        )
        self.assertTrue(colleague["path"].startswith("People/Directory/"))
        self.assertFalse(owner["path"].startswith("People/Directory/"))

        company = self.request(
            "teams/create",
            {"name": "ТестКорп", "requestId": "u-co", "groupKind": "company", "leads": [ceo["id"]]},
            201,
        )
        dept = self.request(
            "teams/create",
            {
                "name": "Отдел Платформы",
                "requestId": "u-dept",
                "groupKind": "department",
                "parent": company["id"],
                "leads": [owner["id"]],
                "summary": "Отвечает за платформу и нагрузку.",
            },
            201,
        )
        sub = self.request(
            "teams/create",
            {
                "name": "Команда Нагрузки",
                "requestId": "u-sub",
                "groupKind": "team",
                "parent": dept["id"],
            },
            201,
        )
        self.request(
            "teams/member",
            {"id": sub["id"], "person": colleague["id"], "present": True, "revision": sub["revision"]},
        )

        # POST /api/teams/update
        dept_updated = self.request(
            "teams/update",
            {"id": dept["id"], "revision": dept["revision"], "summary": "Платформа и отказоустойчивость"},
        )
        self.assertEqual(dept_updated["summary"], "Платформа и отказоустойчивость")
        # Stale revision -> 409
        self.request("teams/update", {"id": dept["id"], "revision": dept["revision"], "summary": "stale"}, 409)

        # POST /api/people/update (set explicit manager and later deactivate)
        eng_detail = self.request("person?id=" + colleague["id"])
        eng_updated = self.request(
            "people/update",
            {
                "id": colleague["id"],
                "revision": eng_detail["revision"],
                "focus": "k6 и Chaos Engineering",
                "manager": owner["id"],
            },
        )
        self.assertEqual(eng_updated["focus"], "k6 и Chaos Engineering")
        self.assertEqual(eng_updated["manager"]["id"], owner["id"])

        # Enriched owner context includes orgPath, manager, subTeams
        ctx = self.request("people/context")
        ctx = self.request("people/context", {"revision": ctx["revision"], "owner": owner["id"], "team": dept["id"]})
        self.assertEqual([u["id"] for u in ctx["orgPath"]], [company["id"], dept["id"]])
        self.assertEqual(ctx["manager"]["id"], ceo["id"])
        self.assertEqual([u["id"] for u in ctx["subTeams"]], [sub["id"]])

        # GET /api/org/tree
        tree = self.request("org/tree?depth=4&includeMembers=1")
        self.assertEqual(len(tree["roots"]), 1)
        self.assertEqual(tree["roots"][0]["id"], company["id"])
        self.assertEqual(tree["roots"][0]["children"][0]["id"], dept["id"])
        self.assertEqual(tree["roots"][0]["children"][0]["children"][0]["memberCount"], 1)

        # GET /api/org/chain for person and team
        p_chain = self.request("org/chain?id=" + colleague["id"])
        self.assertEqual(p_chain["entityType"], "person")
        self.assertEqual(p_chain["manager"]["id"], owner["id"])
        self.assertEqual([u["id"] for u in p_chain["orgPath"]], [company["id"], dept["id"], sub["id"]])

        t_chain = self.request("org/chain?id=" + dept["id"])
        self.assertEqual(t_chain["entityType"], "team")
        self.assertEqual([u["id"] for u in t_chain["childUnits"]], [sub["id"]])

        # GET /api/people filters: teamId + subtree, placement, leadsOnly, status=inactive
        subtree_people = self.request(f"people?teamId={dept['id']}&subtree=1")
        self.assertIn(colleague["id"], [p["id"] for p in subtree_people["items"]])
        dir_people = self.request("people?placement=directory")
        self.assertEqual({p["id"] for p in dir_people["items"]}, {ceo["id"], colleague["id"]})
        leads = self.request("people?leadsOnly=1")
        self.assertEqual({p["id"] for p in leads["items"]}, {ceo["id"], owner["id"]})
        by_focus = self.request("people?match=Chaos")
        self.assertEqual([p["id"] for p in by_focus["items"]], [colleague["id"]])

        # Mark inactive and verify status filter
        eng_after = self.request("person?id=" + colleague["id"])
        self.request("people/update", {"id": colleague["id"], "revision": eng_after["revision"], "status": "inactive"})
        active_list = self.request("people?status=active")
        self.assertNotIn(colleague["id"], [p["id"] for p in active_list["items"]])
        inactive_list = self.request("people?status=inactive")
        self.assertEqual([p["id"] for p in inactive_list["items"]], [colleague["id"]])
