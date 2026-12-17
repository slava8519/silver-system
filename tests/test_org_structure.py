"""Tests for Wave 1-3 org structure: hierarchy, People/Directory, Turn-0 anchor, FTS5 v19, and privacy."""

from pathlib import Path
import tempfile
import unittest

from second_brain.core import state_store, storage
from second_brain.vault import api as lifecycle
from second_brain.inbox.api import Inbox
from second_brain.people.api import People, Teams
from second_brain.search import api as search
from second_brain.vault.api import check_vault


class OrgStructureWave1Tests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = storage.initialize(Path(self._tmp.name) / "Vault")
        self.people = People(self.root)
        self.teams = Teams(self.root)

    def tearDown(self):
        self._tmp.cleanup()

    def test_directory_placement_compact_cards_and_relative_links(self):
        direction = storage.read_record(storage.create(self.root, "direction", "Платформа НТ"))
        root_person = self.teams.create_person(
            "Вячеслав Андреев",
            request_id="owner-1",
            placement="root",
            role="Руководитель НТ",
            focus="Нагрузочное тестирование и платформа",
            contacts={"telegram": "@slava", "email": "slava@example.com"},
            external_id="emp-001",
        )
        dir_person = self.teams.create_person(
            "Иван Петров",
            request_id="dir-1",
            placement="directory",
            role="Старший инженер",
            focus="Стенды и базы данных",
            contacts=["@ivan", "ivan@example.com"],
            manager=root_person["id"],
            external_id="emp-002",
        )
        self.assertEqual(root_person["placement"], "root")
        self.assertTrue(root_person["path"].startswith("People/"))
        self.assertNotIn("People/Directory/", root_person["path"])
        self.assertEqual(dir_person["placement"], "directory")
        self.assertTrue(dir_person["path"].startswith("People/Directory/"))
        self.assertEqual(dir_person["status"], "active")
        self.assertEqual(dir_person["role"], "Старший инженер")
        self.assertEqual(dir_person["contacts"], ["@ivan", "ivan@example.com"])

        dir_md = (self.root / dir_person["path"]).read_text(encoding="utf-8")
        self.assertNotIn("<!--", dir_md)
        self.assertNotIn("## Личные наблюдения", dir_md)
        self.assertIn("## Руководитель", dir_md)
        self.assertIn("../", dir_md)

        # Attach a shared + personal fact to a People/Directory/ card via Inbox and verify relative links.
        (self.root / "Inbox/sync.md").write_text(
            "Иван отвечает за PostgreSQL стенды.\nЛичное: устал после релиза.\n",
            encoding="utf-8",
        )
        inbox = Inbox(self.root)
        preview = inbox.preview("Inbox/sync.md")
        inbox.process({
            "path": "Inbox/sync.md",
            "revision": preview["revision"],
            "person": {"id": dir_person["id"]},
            "facts": [
                {"kind": "role", "text": "Иван отвечает за PostgreSQL стенды.", "visibility": "shared",
                 "line": 1, "direction": direction["id"]},
                {"kind": "observation", "text": "Личное: устал после релиза.", "visibility": "personal",
                 "line": 2, "direction": direction["id"]},
            ],
        })
        updated_md = (self.root / dir_person["path"]).read_text(encoding="utf-8")
        self.assertIn("../../Directions/", updated_md)
        self.assertIn("../../Sources/Originals/", updated_md)

        # Group card linking both root and directory cards produces clean CommonMark links.
        company = self.teams.create(
            "Компания X", request_id="org-co", group_kind="company", summary="Головная организация", external_id="org-1"
        )
        team = self.teams.create(
            "Команда НТ",
            request_id="org-nt",
            group_kind="team",
            summary="Нагрузочное тестирование и профилирование",
            parent=company["id"],
            leads=[root_person["id"]],
            aliases=["perfQA"],
            external_id="org-2",
        )
        team = self.teams.member(team["id"], dir_person["id"], present=True, revision=team["revision"])
        team_md = (self.root / team["path"]).read_text(encoding="utf-8")
        self.assertNotIn("<!--", team_md)
        self.assertIn("## О подразделении", team_md)
        self.assertIn("## Подчинение", team_md)
        self.assertIn("## Руководитель", team_md)
        self.assertIn("## Участники", team_md)
        self.assertIn("../Directory/", team_md)
        self.assertEqual(team["parent"]["id"], company["id"])
        self.assertEqual([l["id"] for l in team["leads"]], [root_person["id"]])

        # Verify read_lines allows shared YAML/manager/fact lines, never personal lines.
        detail_personal = self.people.detail(dir_person["id"], personal=True)
        shared_fact = next(f for f in detail_personal["facts"] if f["visibility"] == "shared")
        personal_fact = next(f for f in detail_personal["facts"] if f["visibility"] == "personal")
        self.assertIn("PostgreSQL", search.read_lines(self.root, dir_person["path"], shared_fact["cardLine"], shared_fact["cardLine"])["text"])
        with self.assertRaises(ValueError):
            search.read_lines(self.root, dir_person["path"], personal_fact["cardLine"], personal_fact["cardLine"])
        mgr_line = detail_personal["manager"]["line"]
        self.assertIn("Вячеслав", search.read_lines(self.root, dir_person["path"], mgr_line, mgr_line)["text"])

        check = check_vault(self.root)
        self.assertEqual(check["status"], "ok", check)
        self.assertEqual(check["issues"]["total"], 0)

    def test_contacts_yaml_formats_and_person_update_preserves_facts(self):
        p = self.teams.create_person("Анна Смирнова", request_id="anna-1", contacts="@anna")
        p_path = self.root / p["path"]
        # Simulate Obsidian block mapping contacts + personal note preservation.
        text = p_path.read_text(encoding="utf-8").replace(
            'contacts: "@anna"\n',
            "contacts:\n  telegram: '@anna'\n  email: anna@example.com\n",
        ) + "\n## Личные наблюдения\n\nЗаметка вручную.\n"
        p_path.write_text(text, encoding="utf-8")
        detail = self.people.detail(p["id"])
        self.assertEqual(detail["contacts"], {"telegram": "@anna", "email": "anna@example.com"})

        boss = self.teams.create_person("Елена Босс", request_id="boss-1")
        updated = self.people.update(
            p["id"], detail["revision"],
            role="Архитектор",
            focus="Высоконагруженные сервисы",
            contacts="anna.new@example.com",
            manager=boss["id"],
            status="active",
            aliases=["Аня"],
        )
        self.assertEqual(updated["role"], "Архитектор")
        self.assertEqual(updated["contacts"], "anna.new@example.com")
        self.assertEqual(updated["manager"]["id"], boss["id"])
        self.assertEqual(updated["aliases"], ["Аня"])
        after_md = p_path.read_text(encoding="utf-8")
        self.assertIn("## Личные наблюдения\n\nЗаметка вручную.", after_md)
        self.assertLess(after_md.index("## Руководитель"), after_md.index("## Личные наблюдения"))

        # Self-manager forbidden
        with self.assertRaisesRegex(ValueError, "собственным руководителем"):
            self.people.update(p["id"], updated["revision"], manager=p["id"])

    def test_parent_cycle_protection_and_integrity_checks(self):
        a = self.teams.create("Департамент А", request_id="a", group_kind="department")
        b = self.teams.create("Отдел Б", request_id="b", group_kind="team", parent=a["id"])
        c = self.teams.create("Группа В", request_id="c", group_kind="group", parent=b["id"])
        with self.assertRaisesRegex(ValueError, "цикл"):
            self.teams.update(a["id"], a["revision"], parent=c["id"])
        with self.assertRaisesRegex(ValueError, "цикл"):
            self.teams.update(a["id"], a["revision"], parent=a["id"])

        # Manually corrupt A -> C cycle on disk and verify vault_check detects org.parent_cycle.
        a_path = self.root / a["path"]
        c_link = storage.markdown_link(c["name"], self.root / c["path"], a_path.parent)
        a_path.write_text(
            a_path.read_text(encoding="utf-8") + f"\n## Подчинение\n\n- {c_link}\n",
            encoding="utf-8",
        )
        res = check_vault(self.root, limit=50)
        self.assertEqual(res["status"], "issues")
        codes = {item["code"] for item in res["issues"]["items"]}
        self.assertIn("org.parent_cycle", codes)

    def test_inactive_lead_produces_soft_warning_keeping_ok_status(self):
        lead = self.teams.create_person("Бывший Лид", request_id="old-lead", status="inactive", placement="directory")
        unit = self.teams.create("Активный отдел", request_id="unit-1", leads=[lead["id"]])
        res = check_vault(self.root)
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["issues"]["total"], 0)
        self.assertTrue(any(w["code"] == "org.inactive_lead" and w["path"] == unit["path"] for w in res.get("warnings", [])))

        # Archiving the unit clears the warning.
        self.teams.update(unit["id"], unit["revision"], status="archived")
        res2 = check_vault(self.root)
        self.assertEqual(res2["status"], "ok")
        self.assertNotIn("warnings", res2)

    def test_duplicate_external_id_detected_by_vault_check(self):
        self.teams.create_person("Один", request_id="p1", external_id="dup-42", placement="directory")
        self.teams.create_person("Два", request_id="p2", external_id="dup-42", placement="directory")
        res = check_vault(self.root, limit=50)
        self.assertEqual(res["status"], "issues")
        codes = [item["code"] for item in res["issues"]["items"]]
        self.assertEqual(codes.count("record.duplicate_external_id"), 2)

    def test_merge_people_rewrites_leads_and_managers_across_directory(self):
        keep = self.teams.create_person("Олег Соколов", request_id="keep-1", placement="root")
        dup = self.teams.create_person("Олег С.", request_id="dup-1", placement="directory")
        report = self.teams.create_person("Мария Иванова", request_id="rep-1", placement="directory", manager=dup["id"])
        unit = self.teams.create("Инфра", request_id="infra-1", leads=[dup["id"]])
        unit = self.teams.member(unit["id"], dup["id"], present=True, revision=unit["revision"])

        keep_d = self.people.detail(keep["id"])
        dup_d = self.people.detail(dup["id"])
        merged = lifecycle.merge_people(
            self.root, keep["id"], dup["id"], keep_d["revision"], dup_d["revision"], dry_run=False
        )
        self.assertIn(unit["path"], merged["updatedGroups"])
        self.assertIn(report["path"], merged.get("updatedManagers", []))
        unit_after = self.teams.show(unit["id"])
        self.assertEqual([l["id"] for l in unit_after["leads"]], [keep["id"]])
        self.assertEqual([m["id"] for m in unit_after["members"]], [keep["id"]])
        report_after = self.people.detail(report["id"])
        self.assertEqual(report_after["manager"]["id"], keep["id"])
        self.assertEqual(check_vault(self.root)["status"], "ok")


class OrgStructureWave2Tests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = storage.initialize(Path(self._tmp.name) / "Vault")
        self.teams = Teams(self.root)
        self.people = People(self.root)

    def tearDown(self):
        self._tmp.cleanup()

    def test_turn0_anchor_unconfigured_is_clean_noop(self):
        import json
        from second_brain import mcp_server
        from second_brain.interfaces.mcp import mcp_schemas
        from second_brain.vault import api as attention

        srv = mcp_server.SecondBrainMCPServer(self.root)
        resp = srv.handle_message(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}))
        self.assertEqual(resp["result"]["instructions"], mcp_schemas.SERVER_INSTRUCTIONS)
        att = attention.overview_attention(self.root)
        self.assertIsNone(att["ownerAnchor"])

    def test_turn0_anchor_budget_hierarchy_manager_subteams_and_privacy(self):
        import json
        from second_brain import mcp_server
        from second_brain.interfaces.mcp import mcp_extensions, mcp_schemas
        from second_brain.vault import api as attention
        from second_brain.people import api as org_graph

        direction = storage.read_record(storage.create(self.root, "direction", "НТ"))
        ceo = self.teams.create_person("Директор Компании", request_id="ceo", placement="directory", role="CEO")
        vp = self.teams.create_person("Вице-президент", request_id="vp", placement="directory", role="VP Tech")
        boss = self.teams.create_person("Евгений Данилов", request_id="boss", placement="directory", role="Head of QA")
        owner = self.teams.create_person(
            "Вячеслав Андреев", request_id="owner", placement="root",
            role="Руководитель НТ", focus="Платформа и стресс-тесты",
        )
        # Add a secret personal observation to owner and a teammate.
        (self.root / "Inbox/note.md").write_text(
            "Вячеслав ведёт платформу.\nСекретное личное наблюдение владельца X999.\n",
            encoding="utf-8",
        )
        inbox = Inbox(self.root)
        prev = inbox.preview("Inbox/note.md")
        inbox.process({
            "path": "Inbox/note.md",
            "revision": prev["revision"],
            "person": {"id": owner["id"]},
            "facts": [
                {"kind": "role", "text": "Вячеслав ведёт платформу.", "visibility": "shared", "line": 1, "direction": direction["id"]},
                {"kind": "observation", "text": "Секретное личное наблюдение владельца X999.", "visibility": "personal", "line": 2, "direction": direction["id"]},
            ],
        })

        co = self.teams.create("X5 Digital", request_id="co", group_kind="company", leads=[ceo["id"]])
        div = self.teams.create("Технологии", request_id="div", group_kind="division", parent=co["id"], leads=[vp["id"]])
        dept = self.teams.create("Направление тестирования", request_id="dept", group_kind="department", parent=div["id"], leads=[boss["id"]])
        team = self.teams.create("Команда perfQA", request_id="team", group_kind="team", parent=dept["id"], leads=[owner["id"]])
        sub = self.teams.create("Платформа анализа", request_id="sub", group_kind="group", parent=team["id"])

        # Add 18 active members + 1 inactive member to test <= 15 cap and <= 1200 char budget.
        rev = team["revision"]
        for i in range(18):
            m = self.teams.create_person(
                f"Инженер {i + 1:02d}", request_id=f"eng-{i}", placement="directory",
                role="Инженер НТ", focus=f"Стенд и профилирование сервиса номер {i + 1:02d} для высокой нагрузки",
            )
            team = self.teams.member(team["id"], m["id"], present=True, revision=rev)
            rev = team["revision"]
        inactive = self.teams.create_person("Уволенный Коллега", request_id="ex-1", placement="directory", status="inactive")
        team = self.teams.member(team["id"], inactive["id"], present=True, revision=rev)

        ctx0 = self.teams.context()
        self.teams.set_context(revision=ctx0["revision"], owner=owner["id"], team=team["id"])

        # Check enriched owner_context.
        enriched = org_graph.owner_context(self.root, limit=25)
        self.assertEqual([n["name"] for n in enriched["orgPath"]], ["X5 Digital", "Технологии", "Направление тестирования", "Команда perfQA"])
        self.assertEqual(enriched["manager"]["id"], boss["id"])
        self.assertEqual(enriched["manager"]["via"], "parent_lead")
        self.assertEqual([st["id"] for st in enriched["subTeams"]], [sub["id"]])
        self.assertNotIn("X999", json.dumps(enriched, ensure_ascii=False))

        # Check MCP initialize dynamic instructions.
        srv = mcp_server.SecondBrainMCPServer(self.root)
        resp = srv.handle_message(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}))
        instr = resp["result"]["instructions"]
        self.assertTrue(instr.startswith(mcp_schemas.SERVER_INSTRUCTIONS))
        anchor_block = instr[len(mcp_schemas.SERVER_INSTRUCTIONS):].strip()
        self.assertLessEqual(len(anchor_block), 1200)
        self.assertIn("Вячеслав Андреев", anchor_block)
        self.assertIn("X5 Digital → Технологии → Направление тестирования → Команда perfQA", anchor_block)
        self.assertIn("Евгений Данилов", anchor_block)
        self.assertIn("more via people_read(action='owner_context')", anchor_block)
        self.assertNotIn("X999", anchor_block)
        self.assertNotIn("Уволенный Коллега", anchor_block)

        # Check vault://owner resource and vault_overview(mode="attention") ownerAnchor.
        res = mcp_extensions.read_resource(srv, "vault://owner")
        res_data = json.loads(res["contents"][0]["text"])
        self.assertEqual(res_data["manager"]["id"], boss["id"])
        self.assertEqual(len(res_data["orgPath"]), 4)
        self.assertNotIn("X999", res["contents"][0]["text"])

        att = attention.overview_attention(self.root)
        self.assertIsNotNone(att["ownerAnchor"])
        self.assertEqual(att["ownerAnchor"]["owner"]["id"], owner["id"])
        self.assertEqual(att["ownerAnchor"]["manager"]["id"], boss["id"])
        self.assertEqual(att["ownerAnchor"]["membersTotal"], 18)
        self.assertEqual(len(att["ownerAnchor"]["members"]), 15)
        self.assertEqual(att["ownerAnchor"]["membersOmitted"], 3)
        self.assertNotIn("X999", json.dumps(att, ensure_ascii=False))
        self.assertNotIn("Уволенный Коллега", json.dumps(att, ensure_ascii=False))

        # Explicit ## Руководитель overrides parent_lead.
        explicit_mgr = self.teams.create_person("Матричный Лид", request_id="mat-1", placement="directory", role="CTO")
        o_detail = self.people.detail(owner["id"])
        self.people.update(owner["id"], o_detail["revision"], manager=explicit_mgr["id"])
        enriched2 = org_graph.owner_context(self.root)
        self.assertEqual(enriched2["manager"]["id"], explicit_mgr["id"])
        self.assertEqual(enriched2["manager"]["via"], "explicit")


class OrgStructureWave3Tests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = storage.initialize(Path(self._tmp.name) / "Vault")
        self.teams = Teams(self.root)
        self.people = People(self.root)

    def tearDown(self):
        self._tmp.cleanup()

    def test_fts5_v19_team_and_person_profile_indexing_and_privacy_delta(self):
        from unittest.mock import patch
        from second_brain.search import index_sources

        direction = storage.read_record(storage.create(self.root, "direction", "Инфраструктура"))
        lead = self.teams.create_person(
            "Дмитрий Соколов", request_id="lead-1", placement="root",
            role="Главный архитектор БД", focus="Кластеры PostgreSQL и Patroni",
            contacts={"telegram": "@dsokolov_db", "email": "d.sokolov@example.com"},
        )
        eng = self.teams.create_person(
            "Сергей Кузнецов", request_id="eng-1", placement="directory",
            role="Инженер SRE", focus="Кубернетес и балансировка трафика",
            contacts="@skuznetsov_sre",
        )
        # Add personal observation to lead via Inbox.
        (self.root / "Inbox/sync.md").write_text(
            "Дмитрий ведёт миграцию базы.\nЛичное замечание: ищет отпуск в горах Z777.\n",
            encoding="utf-8",
        )
        inbox = Inbox(self.root)
        prev = inbox.preview("Inbox/sync.md")
        inbox.process({
            "path": "Inbox/sync.md",
            "revision": prev["revision"],
            "person": {"id": lead["id"]},
            "facts": [
                {"kind": "role", "text": "Дмитрий ведёт миграцию базы.", "visibility": "shared", "line": 1, "direction": direction["id"]},
                {"kind": "observation", "text": "Личное замечание: ищет отпуск в горах Z777.", "visibility": "personal", "line": 2, "direction": direction["id"]},
            ],
        })
        # Also drop an unrelated inbox file to test privacy-delta skip.
        (self.root / "Inbox/other.md").write_text("Уникальная заметка про телеметрию.\n", encoding="utf-8")

        co = self.teams.create("ТехХолдинг", request_id="co-1", group_kind="company", summary="Головной техблок")
        dept = self.teams.create(
            "Отдел баз данных", request_id="dept-1", group_kind="department",
            summary="Эксплуатация кластеров и репликация", parent=co["id"], leads=[lead["id"]], aliases=["DBA-Dept"],
        )
        dept = self.teams.member(dept["id"], eng["id"], present=True, revision=dept["revision"])

        # Search team by summary, alias, parent company name, and member name.
        hits_summary = search.unified_search(self.root, "репликация", scopes=["team"])
        self.assertEqual([h["id"] for h in hits_summary], [dept["id"]])
        line_read = search.read_lines(self.root, hits_summary[0]["path"], hits_summary[0]["start"], hits_summary[0]["end"])
        self.assertIn("репликация", line_read["text"])

        hits_alias = search.unified_search(self.root, "DBA-Dept", scopes=["team"])
        self.assertEqual([h["id"] for h in hits_alias], [dept["id"]])

        hits_parent = search.unified_search(self.root, "ТехХолдинг", scopes=["team"])
        self.assertIn(dept["id"], [h["id"] for h in hits_parent])

        # Search directory person without ## Общие факты by role, focus, and contacts.
        for q in ("Инженер SRE", "балансировка трафика", "skuznetsov_sre"):
            phits = search.unified_search(self.root, q, scopes=["person"])
            self.assertEqual([h["id"] for h in phits], [eng["id"]], q)
            verified = search.read_lines(self.root, phits[0]["path"], phits[0]["start"], phits[0]["end"])
            self.assertTrue(verified["text"])

        # Personal observation NEVER indexed anywhere.
        self.assertEqual(search.unified_search(self.root, "Z777"), [])

        # Privacy-delta optimization: updating a directory person's shared focus does NOT re-read Inbox/Originals.
        eng_detail = self.people.detail(eng["id"])
        self.people.update(eng["id"], eng_detail["revision"], focus="Балансировка Envoy и сервис-меш")
        with patch.object(index_sources, "_read_plain_text", wraps=index_sources._read_plain_text) as plain_reads:
            envoy_hits = search.unified_search(self.root, "Envoy", scopes=["person"])
        self.assertEqual([h["id"] for h in envoy_hits], [eng["id"]])
        self.assertEqual(plain_reads.call_count, 0)

    def test_org_tree_org_chain_filtered_list_and_mcp_cli_parity(self):
        import json
        from second_brain import mcp_server
        from second_brain.people import api as org_graph
        from second_brain.__main__ import command_line, run as run_cli

        ceo = self.teams.create_person("Алина Шеф", request_id="ceo", placement="directory", role="CEO")
        lead_a = self.teams.create_person("Борис Лид", request_id="la", placement="root", role="Tech Lead", focus="Платформа")
        eng_a1 = self.teams.create_person("Виктор Разраб", request_id="ea1", placement="directory", role="Backend", focus="API и очереди")
        eng_a2 = self.teams.create_person("Галина Тест", request_id="ea2", placement="directory", role="QA", focus="Автотесты", status="inactive")
        matrix = self.teams.create_person("Денис Матрица", request_id="mat", placement="directory", role="SRE", manager=ceo["id"])
        free = self.teams.create_person("Егор Внештат", request_id="free", placement="directory", role="Консультант")

        co = self.teams.create("Корпорация", request_id="co", group_kind="company", leads=[ceo["id"]])
        div = self.teams.create("Инженерия", request_id="div", group_kind="division", parent=co["id"], leads=[lead_a["id"]])
        squad = self.teams.create("Ядро API", request_id="sq", group_kind="team", parent=div["id"])
        guild = self.teams.create("Гильдия SRE", request_id="gld", group_kind="group", parent=co["id"])

        squad = self.teams.member(squad["id"], eng_a1["id"], present=True, revision=squad["revision"])
        squad = self.teams.member(squad["id"], eng_a2["id"], present=True, revision=squad["revision"])
        squad = self.teams.member(squad["id"], matrix["id"], present=True, revision=squad["revision"])
        guild = self.teams.member(guild["id"], matrix["id"], present=True, revision=guild["revision"])
        # Warm SQLite index so org_graph reads from org_entities.
        search.rebuild(self.root)

        tree = org_graph.org_tree(self.root, depth=3, include_members=True)
        self.assertEqual(tree["totalUnits"], 4)
        self.assertEqual(tree["totalPeople"], 5)  # excludes inactive Галина
        self.assertEqual(tree["unassignedCount"], 1)  # Егор
        root_node = tree["roots"][0]
        self.assertEqual(root_node["id"], co["id"])
        # Matrix member Денис belongs to both Ядро API and Гильдия SRE, counted ONCE in totalSubtreeCount.
        self.assertEqual(root_node["totalSubtreeCount"], 4)  # ceo, lead_a, eng_a1, matrix

        # Depth=1 marks truncatedChildren=True.
        shallow = org_graph.org_tree(self.root, depth=1)
        self.assertTrue(shallow["roots"][0]["truncatedChildren"])
        self.assertEqual(shallow["roots"][0]["children"], [])

        # org_chain for person (inherited via parent_lead when squad has no direct lead).
        chain_eng = org_graph.org_chain(self.root, eng_a1["id"], include_peers=True)
        self.assertEqual(chain_eng["entityType"], "person")
        self.assertEqual(chain_eng["manager"]["id"], lead_a["id"])
        self.assertEqual(chain_eng["manager"]["via"], "parent_lead")
        self.assertEqual([e["id"] for e in chain_eng["escalationChain"]], [lead_a["id"], ceo["id"]])
        self.assertEqual([p["id"] for p in chain_eng["peers"]], [matrix["id"]])

        # org_chain for matrix person uses explicit manager.
        chain_mat = org_graph.org_chain(self.root, matrix["id"])
        self.assertEqual(chain_mat["manager"]["id"], ceo["id"])
        self.assertEqual(chain_mat["manager"]["via"], "explicit")
        self.assertEqual(len(chain_mat["units"]), 2)

        # org_chain for team.
        chain_div = org_graph.org_chain(self.root, div["id"], include_peers=True)
        self.assertEqual(chain_div["entityType"], "team")
        self.assertEqual([c["id"] for c in chain_div["childUnits"]], [squad["id"]])
        self.assertEqual([s["id"] for s in chain_div["peers"]], [guild["id"]])

        # Filtered list_people: team_id + subtree + match by unit/role + placement + status + leads_only.
        sub_list = org_graph.list_people(self.root, team_id=div["id"], subtree=True)
        self.assertEqual({p["id"] for p in sub_list["items"]}, {lead_a["id"], eng_a1["id"], matrix["id"]})
        inactive_list = org_graph.list_people(self.root, status="inactive")
        self.assertEqual([p["id"] for p in inactive_list["items"]], [eng_a2["id"]])
        root_only = org_graph.list_people(self.root, placement="root")
        self.assertEqual([p["id"] for p in root_only["items"]], [lead_a["id"]])
        leads_only = org_graph.list_people(self.root, leads_only=True)
        self.assertEqual({p["id"] for p in leads_only["items"]}, {ceo["id"], lead_a["id"]})
        by_unit_name = org_graph.list_people(self.root, match="Гильдия SRE")
        self.assertEqual([p["id"] for p in by_unit_name["items"]], [matrix["id"]])

        # MCP people_read + people_manage mutations + read-only guard.
        srv = mcp_server.SecondBrainMCPServer(self.root)
        try:
            query = {"action": "org_tree", "depth": 3}
            r_tree = srv.call_tool("people_read", query)
            self.assertEqual(r_tree, srv.call_tool("people_read", dict(query, compact=False)))
            reduced = srv.call_tool("people_read", dict(query, compact=True))["structuredContent"]
            self.assertEqual(reduced["totalUnits"], 4)
            self.assertNotEqual(reduced, r_tree["structuredContent"])
            self.assertFalse(r_tree["isError"], r_tree)
            self.assertEqual(r_tree["structuredContent"]["totalUnits"], 4)
            r_chain = srv.call_tool("people_read", {"action": "org_chain", "id": eng_a1["id"]})
            self.assertFalse(r_chain["isError"], r_chain)
            self.assertEqual(r_chain["structuredContent"]["manager"]["id"], lead_a["id"])
            # Read-only guard rejects team_update/person_update in people_read.
            self.assertTrue(srv.call_tool("people_read", {"action": "team_update", "id": squad["id"], "revision": squad["revision"]})["isError"])
            self.assertTrue(srv.call_tool("people_read", {"action": "person_update", "id": eng_a1["id"], "revision": "0" * 64})["isError"])
            # Mutations in people_manage succeed.
            upd_t = srv.call_tool("people_manage", {
                "action": "team_update", "id": squad["id"], "revision": squad["revision"],
                "summary": "Бэкенд API и очереди", "leads": [eng_a1["id"]],
            })
            self.assertFalse(upd_t["isError"], upd_t)
            self.assertEqual(upd_t["structuredContent"]["summary"], "Бэкенд API и очереди")
            eng_rev = self.people.detail(eng_a1["id"])["revision"]
            upd_p = srv.call_tool("people_manage", {
                "action": "person_update", "id": eng_a1["id"], "revision": eng_rev,
                "role": "Lead Backend", "contacts": "@viktor_api",
            })
            self.assertFalse(upd_p["isError"], upd_p)
            self.assertEqual(upd_p["structuredContent"]["role"], "Lead Backend")
        finally:
            srv.close()

        # CLI parity: org-tree, org-chain, people --team-id --subtree --leads-only, team-update, person-update.
        parser = command_line()
        cli_tree = run_cli(parser.parse_args(["--vault", str(self.root), "org-tree", "--depth", "3"]))
        self.assertEqual(cli_tree["totalUnits"], 4)
        cli_chain = run_cli(parser.parse_args(["--vault", str(self.root), "org-chain", eng_a1["id"]]))
        self.assertEqual(cli_chain["entityType"], "person")
        cli_leads = run_cli(parser.parse_args(["--vault", str(self.root), "people", "--team-id", co["id"], "--subtree", "--leads-only"]))
        self.assertIn(eng_a1["id"], {p["id"] for p in cli_leads["items"]})


if __name__ == "__main__":
    unittest.main()
