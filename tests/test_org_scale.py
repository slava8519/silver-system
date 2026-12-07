"""Scale, latency, privacy, and 3-direction universality tests for org structure (500 people / 40 units / 5 levels)."""

import json
from pathlib import Path
import tempfile
import time
import unittest

from second_brain.interfaces.mcp import mcp_schemas
from second_brain.core import storage
from second_brain.inbox.api import Inbox
from second_brain.people import org_graph, org_sync
from second_brain.people.api import People, Teams
from second_brain.search import api as search
from second_brain.vault.api import check_vault


def _build_synthetic_company():
    """Generate 40 units across 5 levels and 500 employees (100% synthetic)."""
    units = [
        {"unit_path": "NovaCorp", "group_kind": "company", "summary": "Головная компания", "external_id": "u-00"},
    ]
    # Level 2: 3 divisions (total 4)
    divs = ["NovaCorp / Платформа", "NovaCorp / Продукты", "NovaCorp / Операции"]
    for idx, path in enumerate(divs, 1):
        units.append({"unit_path": path, "group_kind": "division", "summary": f"Дирекция {idx}", "external_id": f"u-d{idx}"})
    # Level 3: 6 departments (2 per division, total 10)
    depts = []
    for d_idx, d_path in enumerate(divs, 1):
        for k in (1, 2):
            p = f"{d_path} / Департамент {d_idx}.{k}"
            depts.append(p)
            units.append({"unit_path": p, "group_kind": "department", "summary": f"Департамент {d_idx}.{k}", "external_id": f"u-dp{d_idx}-{k}"})
    # Level 4: 12 teams (2 per department, total 22)
    team_paths = []
    for dp_idx, dp_path in enumerate(depts, 1):
        for k in (1, 2):
            p = f"{dp_path} / Команда {dp_idx}.{k}"
            team_paths.append(p)
            units.append({"unit_path": p, "group_kind": "team", "summary": f"Команда {dp_idx}.{k}", "external_id": f"u-t{dp_idx}-{k}"})
    # Level 5: 18 squads (total 40 units!)
    squad_paths = []
    for s_idx in range(18):
        parent_team = team_paths[s_idx % len(team_paths)]
        p = f"{parent_team} / Сквад {s_idx + 1:02d}"
        squad_paths.append(p)
        units.append({"unit_path": p, "group_kind": "group", "summary": f"Сквад {s_idx + 1:02d}", "external_id": f"u-s{s_idx + 1:02d}"})
    assert len(units) == 40

    people_list = []
    # Assign one lead per unit (40 leads) + 460 members distributed across squads/teams = 500 employees.
    for u_idx, u in enumerate(units):
        people_list.append({
            "name": f"Руководитель {u_idx + 1:03d}",
            "role": f"Head of {u['unit_path'].split(' / ')[-1]}",
            "focus": f"Зона ответственности узла {u_idx + 1:03d}",
            "contacts": f"@lead{u_idx + 1:03d}",
            "lead_of": [u["external_id"]],
            "external_id": f"emp-{u_idx + 1:04d}",
            "placement": "root" if u_idx == 10 else "directory",
        })
    leaf_ext_ids = [u["external_id"] for u in units[10:]]  # 30 teams + squads
    for p_idx in range(40, 500):
        target_unit = leaf_ext_ids[(p_idx - 40) % len(leaf_ext_ids)]
        people_list.append({
            "name": f"Сотрудник {p_idx + 1:03d}",
            "role": "Инженер" if p_idx % 2 == 0 else "Аналитик",
            "focus": f"Модуль {p_idx + 1:03d} платформы",
            "contacts": f"emp{p_idx + 1:03d}@novacorp.test",
            "units": [target_unit],
            "external_id": f"emp-{p_idx + 1:04d}",
        })
    assert len(people_list) == 500
    return units, people_list


class OrgScaleAndUniversalityTests(unittest.TestCase):
    def test_scale_500_people_40_units_5_levels_latency_and_privacy(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = storage.initialize(Path(tmp) / "ScaleVault")
            direction = storage.read_record(storage.create(root, "direction", "Платформа"))
            units, people_list = _build_synthetic_company()

            prev = org_sync.org_sync(root, units=units, people_items=people_list, mode="upsert", dry_run=True)
            self.assertEqual(prev["summary"]["createUnits"], 40)
            self.assertEqual(prev["summary"]["createPeople"], 500)
            self.assertEqual(prev["ambiguous"], [])
            self.assertEqual(prev["cycles"], [])

            org_sync.org_sync(root, units=units, people_items=people_list, mode="upsert", dry_run=False, plan_hash=prev["planHash"])

            # Bind owner (lead of Team 1.1 = emp-0011) and add a private observation that must NEVER leak.
            owner_card = org_graph.list_people(root, match="Руководитель 011", placement="root")["items"][0]
            team_card = next(t for t in Teams(root).list(limit=100)["items"] if t.get("externalId") == "u-t1-1")
            ctx0 = Teams(root).context()
            Teams(root).set_context(revision=ctx0["revision"], owner=owner_card["id"], team=team_card["id"])

            (root / "Inbox/private_note.md").write_text(
                "Руководитель 011 курирует релиз.\nСверхсекретная личная запись SCALE_SECRET_999.\n",
                encoding="utf-8",
            )
            inbox = Inbox(root)
            in_prev = inbox.preview("Inbox/private_note.md")
            inbox.process({
                "path": "Inbox/private_note.md",
                "revision": in_prev["revision"],
                "person": {"id": owner_card["id"]},
                "facts": [
                    {"kind": "role", "text": "Руководитель 011 курирует релиз.", "visibility": "shared", "line": 1, "direction": direction["id"]},
                    {"kind": "observation", "text": "Сверхсекретная личная запись SCALE_SECRET_999.", "visibility": "personal", "line": 2, "direction": direction["id"]},
                ],
            })

            # Build unified FTS5 v19 + org_entities index once.
            search.rebuild(root)

            # 1. Turn-0 build_server_instructions: <= 1200 char anchor block, < 50 ms on warm cache.
            t0 = time.perf_counter()
            instr = org_graph.build_server_instructions(root, mcp_schemas.SERVER_INSTRUCTIONS)
            t_instr_ms = (time.perf_counter() - t0) * 1000
            anchor_block = instr[len(mcp_schemas.SERVER_INSTRUCTIONS):].strip()
            self.assertLessEqual(len(anchor_block), 1200)
            self.assertIn("Руководитель 011", anchor_block)
            self.assertIn("NovaCorp → Платформа → Департамент 1.1 → Команда 1.1", anchor_block)
            self.assertNotIn("SCALE_SECRET_999", instr)
            self.assertLess(t_instr_ms, 50.0, f"build_server_instructions took {t_instr_ms:.1f}ms")

            # 2. org_tree, org_chain, list_people(subtree=True): each < 100 ms on warm cache.
            t0 = time.perf_counter()
            tree = org_graph.org_tree(root, depth=5)
            t_tree_ms = (time.perf_counter() - t0) * 1000
            self.assertEqual(tree["totalUnits"], 40)
            self.assertEqual(tree["totalPeople"], 500)
            self.assertEqual(tree["roots"][0]["totalSubtreeCount"], 500)
            self.assertLess(t_tree_ms, 100.0, f"org_tree took {t_tree_ms:.1f}ms")

            target_emp = org_graph.list_people(root, match="Сотрудник 250")["items"][0]
            t0 = time.perf_counter()
            chain = org_graph.org_chain(root, target_emp["id"])
            t_chain_ms = (time.perf_counter() - t0) * 1000
            self.assertGreaterEqual(len(chain["escalationChain"]), 3)
            self.assertLess(t_chain_ms, 100.0, f"org_chain took {t_chain_ms:.1f}ms")

            div_id = tree["roots"][0]["children"][0]["id"]
            t0 = time.perf_counter()
            sub_people = org_graph.list_people(root, team_id=div_id, subtree=True, limit=100)
            t_list_ms = (time.perf_counter() - t0) * 1000
            self.assertGreater(sub_people["total"], 100)
            self.assertLess(t_list_ms, 100.0, f"list_people(subtree=True) took {t_list_ms:.1f}ms")

            # Privacy check across all endpoints + FTS5.
            for payload in (tree, chain, sub_people, org_graph.owner_context(root)):
                self.assertNotIn("SCALE_SECRET_999", json.dumps(payload, ensure_ascii=False))
            self.assertEqual(search.unified_search(root, "SCALE_SECRET_999"), [])

            # 3. Repeat org_sync with 5 edits out of 500 + incremental refresh < 2.0 s.
            edited_people = [dict(p) for p in people_list]
            for idx in range(50, 55):
                edited_people[idx]["role"] = "Старший архитектор"
            t0 = time.perf_counter()
            prev2 = org_sync.org_sync(root, units=units, people_items=edited_people, mode="upsert", dry_run=True)
            self.assertEqual(prev2["summary"]["updatePeople"], 5)
            self.assertEqual(prev2["summary"]["createPeople"], 0)
            self.assertEqual(prev2["summary"]["updateUnits"], 0)
            org_sync.org_sync(root, units=units, people_items=edited_people, mode="upsert", dry_run=False, plan_hash=prev2["planHash"])
            search.refresh_index(root)
            t_sync_s = time.perf_counter() - t0
            self.assertLess(t_sync_s, 2.0, f"5-edit org_sync + incremental refresh took {t_sync_s:.3f}s")

            # Verify updated role is immediately searchable in FTS5.
            hits = search.unified_search(root, "Старший архитектор", scopes=["person"], limit=10)
            self.assertEqual(len(hits), 5)

    def test_three_synthetic_directions_without_org_structure_stay_clean(self):
        import importlib.util

        repo = Path(__file__).resolve().parents[1]
        for script_name, extra_args in (("working_vault.py", ()), ("inbox_vault.py", ("--teams",))):
            with tempfile.TemporaryDirectory() as tmp:
                vault_dir = Path(tmp) / "SyntheticVault"
                spec = importlib.util.spec_from_file_location("example_mod", repo / "examples" / script_name)
                mod = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(mod)
                if script_name == "working_vault.py":
                    mod.generate(vault_dir)
                else:
                    mod.generate(vault_dir, with_teams=True)
                # No People/Directory/ exists, yet org_tree / owner_context / list_people / vault_check all succeed cleanly.
                self.assertFalse((vault_dir / "People/Directory").exists())
                tree = org_graph.org_tree(vault_dir)
                self.assertIn("roots", tree)
                listed = org_graph.list_people(vault_dir)
                self.assertIn("items", listed)
                ctx = org_graph.owner_context(vault_dir)
                self.assertIn("orgPath", ctx)
                chk = check_vault(vault_dir)
                self.assertEqual(chk["status"], "ok", chk)


if __name__ == "__main__":
    unittest.main()
