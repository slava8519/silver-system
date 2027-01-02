"""Stage 4 transactional skill-migration tests + isolated temp-copy perfqa-pilot acceptance pilot."""

from __future__ import annotations

from datetime import datetime, timezone
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
from typing import Any
import unittest
from unittest.mock import patch
import uuid

from second_brain.interfaces.web.webserver import start_background, stop_background
from second_brain.personalization import api as personalization_api
from second_brain.vault import api as vault_api

if __package__:
    from .cli_test_helpers import CLIResult, run_cli, run_cli_json  # type: ignore[import-not-found]
    from .context_skills_fixture import FIXED_NOW, build_context_skills_vault  # type: ignore[import-not-found]
else:
    from cli_test_helpers import CLIResult, run_cli, run_cli_json
    from context_skills_fixture import FIXED_NOW, build_context_skills_vault


PERFQA_PILOT_PATH = Path("/Users/unknown_ru/vaults/perfqa-pilot")

V2_BODY_COMPACT = (
    "### Правила\n"
    "1. ОБЯЗАТЕЛЬНО сверять выводы с подтверждёнными источниками и датами замеров.\n"
    "2. ЗАПРЕЩЕНО додумывать готовность, сроки или авторство без ссылки на запись.\n"
    "3. РЕКОМЕНДУЕТСЯ выделять неподтверждённые допущения отдельной строкой.\n\n"
    "### Выход\n"
    "Краткий вывод · Основания (путь и строка) · Неподтверждённые пробелы."
)

V2_BODY_SPLIT_B = (
    "### Правила\n"
    "1. ОБЯЗАТЕЛЬНО отделять договорённый срок (due) от прогноза (forecast).\n"
    "2. ЗАПРЕЩЕНО округлять просрочку критического пути до статуса «в графике».\n\n"
    "### Исключения\n"
    "- Дано черновой расчёт Когда владелец просит прикидку Тогда пометить прогноз как неподтверждённый."
)

V2_EVAL_SPEC: dict[str, Any] = {
    "triggerTests": {
        "should": ["Проверить готовность и риски по карточкам", "Сверить статус и источники перед отчётом"],
        "shouldNot": ["Показать только заголовок карточки", "Перечислить папки хранилища"],
    },
    "abScenarios": [
        {
            "given": "В карточке задачи нет подтверждённого замера за последние 14 дней.",
            "when": "Владелец просит оценить готовность.",
            "then": "Явно отмечает отсутствие свежего замера и не ставит зелёный статус.",
            "assertions": ["Указан пробел данных", "Нет неподтверждённого статуса «в срок»"],
        }
    ],
}


def _fixed_clock(moment_utc: str) -> type[datetime]:
    moment = datetime.strptime(moment_utc, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)

    class _Clock(datetime):
        @classmethod
        def now(cls, tz: Any = None) -> _Clock:
            dt = moment.astimezone(tz) if tz is not None else moment.replace(tzinfo=None)
            return cls(dt.year, dt.month, dt.day, dt.hour, dt.minute, dt.second, dt.microsecond, dt.tzinfo)

    return _Clock


def _gate_for(body: str = V2_BODY_COMPACT, **overrides: Any) -> dict[str, Any]:
    gate: dict[str, Any] = {
        "gateVersion": "v1",
        "executor": "client_subagents",
        "bodyHash": personalization_api.compute_context_body_hash(body),
        "iterations": 1,
        "securityVerdict": "pass",
        "clarityScore": 90,
        "conflictStatus": "none",
        "triggerF1": 0.93,
        "triggerUnclearRate": 0.0,
        "abEval": {
            "scenariosRun": 2,
            "baselinePassRate": 0.5,
            "candidatePassRate": 1.0,
            "netLift": 0.5,
            "regressions": 0,
            "tokenOverheadPct": 4.5,
        },
        "summaryBullets": ["Сжат до компактного skill-spec/v2", "Добавлена явная граница whenNot"],
        "verdict": "pass",
    }
    gate.update(overrides)
    return gate


def _non_private_stat_fingerprint(vault_dir: Path) -> dict[str, tuple[int, int]]:
    """Stat non-private files without EVER reading People/*.md or Settings/Owner.md."""
    snap: dict[str, tuple[int, int]] = {}
    for dirpath, dirnames, filenames in os.walk(vault_dir):
        rel_dir = Path(dirpath).relative_to(vault_dir)
        if rel_dir.parts and rel_dir.parts[0] == "People":
            dirnames[:] = []
            continue
        if not rel_dir.parts:
            dirnames[:] = [d for d in sorted(dirnames) if d != "People"]
        else:
            dirnames.sort()
        for fname in sorted(filenames):
            rel = (rel_dir / fname).as_posix() if rel_dir.parts else fname
            if rel in ("Settings/Owner.md", "Archive/Settings/Owner.md"):
                continue
            st = os.lstat(Path(dirpath) / fname)
            snap[rel] = (int(st.st_size), int(st.st_mtime_ns))
    return snap


def _http_call(
    http: Any, method: str, path: str, payload: dict[str, Any] | None = None, *, cookie: str | None = "OWNER",
) -> tuple[int, dict[str, Any]]:
    conn = HTTPConnection("127.0.0.1", http.server_port, timeout=15)
    try:
        headers: dict[str, str] = {
            "Origin": f"http://127.0.0.1:{http.server_port}",
            "X-Brain-Vault": http.vault_binding,
        }
        if cookie == "OWNER":
            headers["Cookie"] = http.owner.cookie
        elif cookie is not None:
            headers["Cookie"] = cookie
        raw_body = None
        if payload is not None or method == "POST":
            raw_body = json.dumps(payload if payload is not None else {}, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        conn.request(method, path, body=raw_body, headers=headers)
        resp = conn.getresponse()
        raw = resp.read().decode("utf-8")
        return resp.status, (json.loads(raw) if raw else {})
    finally:
        conn.close()


class SkillMigrationTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.state_home = self.base / "state_home"
        env_patch = patch.dict(os.environ, {"SECOND_BRAIN_STATE_HOME": str(self.state_home)})
        env_patch.start()
        self.addCleanup(env_patch.stop)

    def _assert_cli_rejected(self, res: CLIResult, expected_code: str) -> None:
        self.assertNotEqual(res.returncode, 0, f"Expected rc != 0 for {expected_code}: {res.stdout} {res.stderr}")
        self.assertIn(expected_code, f"{res.stdout}\n{res.stderr}")

    def _cli_undo(self, vault_root: Path, op_id: str) -> dict[str, Any]:
        prev = run_cli_json(vault_root, "ops", "undo", op_id, json_flag=True)
        self.assertTrue(prev["canUndo"], prev)
        applied = run_cli_json(
            vault_root, "ops", "undo", op_id,
            "--apply", prev["previewRevision"], "--request-id", f"undo-{uuid.uuid4().hex[:10]}",
            json_flag=True,
        )
        self.assertTrue(applied["undone"], applied)
        return dict(applied)

    def test_strict_owner_review_and_migration_stage_guards_selective_commit_and_undo(self) -> None:
        with patch("second_brain.personalization.context_model.datetime", _fixed_clock(FIXED_NOW)):
            fx = build_context_skills_vault(self.base / "vault")
            root, targets = fx["root"], fx["targets"]
            http, thread = start_background(root)
            self.addCleanup(stop_background, http, thread)

            def seed_v1_pair(title: str, body: str, target: dict[str, Any]) -> tuple[str, str]:
                rev = vault_api.context_owner_view(root, now=FIXED_NOW)["revision"]
                applied = vault_api.context_owner_apply(root, {
                    "action": "save_pair",
                    "skill": {"title": title, "body": body},
                    "binding": {"target": target, "coverage": "self", "operations": ["analyze"], "match": "when", "condition": f"Условие {title}"},
                }, rev, now=FIXED_NOW)
                return (
                    next(a["id"] for a in applied["affected"] if a["kind"] == "context_skill"),
                    next(a["id"] for a in applied["affected"] if a["kind"] == "context_binding"),
                )

            s_mig, b_mig = seed_v1_pair("Навык к миграции", "Развёрнутая старая проза без структуры " * 25, targets["P"])
            s_split, _ = seed_v1_pair("Перегруженный монолит", "Смешанные правила по разным сценариям " * 30, targets["IT"])
            s_red, _ = seed_v1_pair("Избыточный навык", "Банальный совет писать аккуратно.", targets["Home"])
            s_stale, b_stale = seed_v1_pair("Изменяемый навык", "Навык, который изменится до коммита.", targets["Perf"])

            prop_ids: list[str] = []
            for p_idx, p_tgt in enumerate((targets["P"], targets["Q"], targets["Trip"])):
                p_chg = {
                    "action": "save_pair",
                    "skill": {"title": f"Открытое предложение {p_idx}", "body": f"Черновик предложения {p_idx} " * 12},
                    "binding": {"target": p_tgt, "coverage": "self", "operations": ["analyze"], "match": "always"},
                }
                pv = vault_api.context_preview(root, {"audience": "owner", "change": p_chg}, now=FIXED_NOW)
                pr = vault_api.context_propose(
                    root, {"audience": "owner", "revision": pv["revision"], "requestId": str(uuid.uuid4()), "change": p_chg},
                    now=FIXED_NOW,
                )
                prop_ids.append(pr["proposalId"])

            # 1. Interactive approval mode MUST be rejected even when Settings/Drafts.md sets allow_interactive: true
            self._assert_cli_rejected(
                run_cli(root, "draft", "create", "--scenario", "skill-migration", "--approval-mode", "interactive"),
                "owner_review_required",
            )
            (root / "Settings/Drafts.md").write_text("---\ntype: settings\nallow_interactive: true\n---\n", encoding="utf-8")
            self._assert_cli_rejected(
                run_cli(root, "draft", "create", "--scenario", "skill-migration", "--approval-mode", "interactive"),
                "owner_review_required",
            )

            created = run_cli_json(
                root, "draft", "create", "--scenario", "skill-migration", "--intent", "Перевод v1 в skill-spec/v2", json_flag=True,
            )
            did = created["draftId"]
            self.assertEqual((created["approvalMode"], created["generation"]), ("owner_review", 0))

            revs = {
                rid: vault_api.context_owner_detail(root, rid, now=FIXED_NOW)["revision"]
                for rid in (s_mig, b_mig, s_split, s_red, s_stale, b_stale, *prop_ids)
            }

            # 2. Negative validation on migration-stage: duplicate_target, >100 limit, People/ path, zero_net_lift
            dup_res = run_cli(
                root, "personalization", "context", "migration-stage", "--draft-id", did, "--generation", "0", "--stdin",
                stdin=json.dumps({
                    "audience": "owner", "requestId": str(uuid.uuid4()),
                    "operations": [
                        {"action": "disable_redundant", "skillId": s_red, "skillRevision": revs[s_red], "reasonCode": "zero_net_lift", "rationale": "1"},
                        {"action": "disable_redundant", "skillId": s_red, "skillRevision": revs[s_red], "reasonCode": "duplicate", "rationale": "2"},
                    ],
                }),
            )
            self._assert_cli_rejected(dup_res, "duplicate_target")

            over_limit_ops = [
                {"action": "disable_redundant", "skillId": str(uuid.uuid4()), "skillRevision": revs[s_red], "reasonCode": "other", "rationale": "x"}
                for _ in range(101)
            ]
            self._assert_cli_rejected(
                run_cli(
                    root, "personalization", "context", "migration-stage", "--draft-id", did, "--generation", "0", "--stdin",
                    stdin=json.dumps({"audience": "owner", "requestId": str(uuid.uuid4()), "operations": over_limit_ops}),
                ),
                "draft_size_limit_exceeded",
            )

            priv_body = "### Правила\n1. ОБЯЗАТЕЛЬНО читать People/Alice.md."
            self._assert_cli_rejected(
                run_cli(
                    root, "personalization", "context", "migration-stage", "--draft-id", did, "--generation", "0", "--stdin",
                    stdin=json.dumps({
                        "audience": "owner", "requestId": str(uuid.uuid4()),
                        "operations": [{
                            "action": "migrate_skill", "skillId": s_mig, "skillRevision": revs[s_mig],
                            "skill": {"specVersion": "skill-spec/v2", "title": "Leak", "body": priv_body},
                            "evalSpec": V2_EVAL_SPEC, "gateReport": _gate_for(priv_body), "rationale": "Проверка фильтра",
                        }],
                    }),
                ),
                "layer0_failed",
            )

            # 3. Stage valid batch across 2 generations (all 4 actions + 3 proposal decisions) + requestId idempotency
            req_g1 = str(uuid.uuid4())
            ops_g1 = [
                {
                    "action": "migrate_skill", "skillId": s_mig, "skillRevision": revs[s_mig],
                    "skill": {"specVersion": "skill-spec/v2", "title": "Навык к миграции v2", "body": V2_BODY_COMPACT},
                    "bindingsUpdates": [{
                        "bindingId": b_mig, "bindingRevision": revs[b_mig],
                        "condition": "Оценка готовности проекта P", "whenNot": "Обычный просмотр заголовка",
                    }],
                    "evalSpec": V2_EVAL_SPEC, "gateReport": _gate_for(V2_BODY_COMPACT),
                    "rationale": "Сжат в v2 и дополнен whenNot",
                },
                {
                    "action": "split_skill", "sourceSkillId": s_split, "sourceSkillRevision": revs[s_split],
                    "sourceAction": "pause", "rationale": "Разбит на 2 атомарных v2-модуля",
                    "replacements": [
                        {
                            "skill": {"specVersion": "skill-spec/v2", "title": "Модуль источников IT", "body": V2_BODY_COMPACT},
                            "binding": {"target": targets["IT"], "coverage": "self", "operations": ["analyze"], "match": "when", "condition": "Анализ источников IT", "whenNot": "Сверка только дат"},
                            "evalSpec": V2_EVAL_SPEC, "gateReport": _gate_for(V2_BODY_COMPACT),
                        },
                        {
                            "skill": {"specVersion": "skill-spec/v2", "title": "Модуль сроков IT", "body": V2_BODY_SPLIT_B},
                            "binding": {"target": targets["IT"], "coverage": "self", "operations": ["report"], "match": "when", "condition": "Подготовка статуса сроков IT", "whenNot": "Анализ без дат"},
                            "evalSpec": V2_EVAL_SPEC, "gateReport": _gate_for(V2_BODY_SPLIT_B),
                        },
                    ],
                },
                {
                    "action": "disable_redundant", "skillId": s_red, "skillRevision": revs[s_red],
                    "mode": "pause", "reasonCode": "zero_net_lift", "rationale": "A/B Net Lift = 0%",
                },
                {
                    "action": "migrate_skill", "skillId": s_stale, "skillRevision": revs[s_stale],
                    "skill": {"specVersion": "skill-spec/v2", "title": "Изменяемый v2", "body": V2_BODY_COMPACT},
                    "bindingsUpdates": [{
                        "bindingId": b_stale, "bindingRevision": revs[b_stale],
                        "condition": "Анализ проб", "whenNot": "Справочный поиск",
                    }],
                    "evalSpec": V2_EVAL_SPEC, "gateReport": _gate_for(V2_BODY_COMPACT),
                    "rationale": "Строка для проверки stale_revision",
                },
            ]
            st1 = run_cli_json(
                root, "personalization", "context", "migration-stage", "--draft-id", did, "--generation", "0", "--stdin",
                data={"audience": "owner", "requestId": req_g1, "operations": ops_g1}, json_flag=True,
            )
            self.assertEqual((st1["status"], st1["generation"], st1["totalStaged"]), ("staged", 1, 4))
            st1_replay = run_cli_json(
                root, "personalization", "context", "migration-stage", "--draft-id", did, "--generation", "0", "--stdin",
                data={"audience": "owner", "requestId": req_g1, "operations": ops_g1}, json_flag=True,
            )
            self.assertEqual(st1_replay["generation"], 1)
            self._assert_cli_rejected(
                run_cli(
                    root, "personalization", "context", "migration-stage", "--draft-id", did, "--generation", "0", "--stdin",
                    stdin=json.dumps({"audience": "owner", "requestId": req_g1, "operations": ops_g1[:1]}),
                ),
                "request_id_conflict",
            )

            ops_g2 = [
                {
                    "action": "migrate_proposal", "proposalId": prop_ids[0], "proposalRevision": revs[prop_ids[0]],
                    "decision": "accept",
                    "change": {
                        "action": "save_pair",
                        "skill": {"specVersion": "skill-spec/v2", "title": "Принятое предложение 0", "body": V2_BODY_COMPACT},
                        "binding": {"target": targets["P"], "coverage": "self", "operations": ["report"], "match": "when", "condition": "Выпуск отчёта P", "whenNot": "Черновой вопрос"},
                        "evalSpec": V2_EVAL_SPEC,
                    },
                    "gateReport": _gate_for(V2_BODY_COMPACT),
                    "rationale": "Прошло 4-слойный гейт",
                },
                {
                    "action": "migrate_proposal", "proposalId": prop_ids[1], "proposalRevision": revs[prop_ids[1]],
                    "decision": "update_proposal",
                    "change": {
                        "action": "save_pair",
                        "skill": {"specVersion": "skill-spec/v2", "title": "Обновлённое предложение 1", "body": V2_BODY_SPLIT_B},
                        "binding": {"target": targets["Q"], "coverage": "self", "operations": ["analyze"], "match": "when", "condition": "Оценка сроков Q", "whenNot": "Список карточек"},
                        "evalSpec": V2_EVAL_SPEC,
                    },
                    "gateReport": _gate_for(V2_BODY_SPLIT_B),
                    "rationale": "Оставлено в очереди владельца с паспортом v2",
                },
                {
                    "action": "migrate_proposal", "proposalId": prop_ids[2], "proposalRevision": revs[prop_ids[2]],
                    "decision": "reject", "reasonCode": "zero_net_lift", "rationale": "Модель выполняет правило без навыка",
                },
            ]
            st2 = run_cli_json(
                root, "personalization", "context", "migration-stage", "--draft-id", did, "--generation", "1", "--stdin",
                data={"audience": "owner", "requestId": str(uuid.uuid4()), "operations": ops_g2}, json_flag=True,
            )
            self.assertEqual((st2["generation"], st2["totalStaged"]), (2, 7))

            # 4. CLI draft commit & unauthenticated HTTP commit MUST fail
            val_cli = run_cli_json(root, "draft", "validate", did, json_flag=True)
            self.assertTrue(val_cli["ok"], val_cli)
            self._assert_cli_rejected(
                run_cli(root, "draft", "commit", did, "--review-revision", val_cli["reviewRevision"], "--request-id", "cli-1", "--confirm"),
                "owner_review_required",
            )
            st_403, _ = _http_call(
                http, "POST", "/api/drafts/commit",
                {"draftId": did, "reviewRevision": val_cli["reviewRevision"], "requestId": "unauth-1"}, cookie=None,
            )
            self.assertEqual(st_403, 403)

            # 5. Advance s_stale externally -> row marked stale, committing stale row returns 409, selective commit of valid 6 succeeds!
            cur_view_rev = vault_api.context_owner_view(root, now=FIXED_NOW)["revision"]
            vault_api.context_owner_apply(root, {
                "action": "save_skill",
                "skill": {"id": s_stale, "revision": revs[s_stale], "title": "Внешняя правка владельца", "body": "Обновлено вручную."},
            }, cur_view_rev, now=FIXED_NOW)

            st_d, web_diff = _http_call(http, "GET", f"/api/drafts/diff?draftId={did}")
            self.assertEqual(st_d, 200)
            sm = web_diff["skillMigration"]
            self.assertEqual(sm["summary"]["conflictCount"], 1)
            stale_key = f"skill:{s_stale}"
            stale_row = next(r for r in sm["items"] if r["opKey"] == stale_key)
            self.assertTrue(stale_row["stale"])
            self.assertFalse(stale_row["defaultSelected"])

            st_409, _ = _http_call(http, "POST", "/api/drafts/commit", {
                "draftId": did, "reviewRevision": web_diff["reviewRevision"],
                "requestId": "commit-stale", "selectedIds": [r["opKey"] for r in sm["items"]],
            })
            self.assertEqual(st_409, 409)

            valid_keys = [r["opKey"] for r in sm["items"] if not r["stale"]]
            self.assertEqual(len(valid_keys), 6)
            st_200, committed = _http_call(http, "POST", "/api/drafts/commit", {
                "draftId": did, "reviewRevision": web_diff["reviewRevision"],
                "requestId": "commit-valid-6", "selectedIds": valid_keys,
            })
            self.assertEqual(st_200, 200, committed)
            self.assertEqual((committed["appliedCount"], committed["skippedCount"], committed["canUndo"]), (6, 1, True))
            self.assertEqual(run_cli_json(root, "personalization", "check", json_flag=True)["status"], "ok")

            # Verify post-commit states, then full ops undo -> personalization check == "ok"
            self.assertEqual(vault_api.context_owner_detail(root, s_mig, now=FIXED_NOW)["specVersion"], "skill-spec/v2")
            self.assertEqual(vault_api.context_owner_detail(root, s_split, now=FIXED_NOW)["status"], "paused")
            self.assertEqual(vault_api.context_owner_detail(root, s_red, now=FIXED_NOW)["status"], "paused")
            self.assertEqual(vault_api.context_owner_detail(root, s_stale, now=FIXED_NOW)["fields"]["title"], "Внешняя правка владельца")
            self.assertEqual(vault_api.context_owner_detail(root, prop_ids[0], now=FIXED_NOW)["status"], "accepted")
            self.assertEqual(vault_api.context_owner_detail(root, prop_ids[1], now=FIXED_NOW)["status"], "proposed")
            self.assertEqual(vault_api.context_owner_detail(root, prop_ids[2], now=FIXED_NOW)["status"], "rejected")

            self._cli_undo(root, committed["opId"])
            self.assertEqual(run_cli_json(root, "personalization", "check", json_flag=True)["status"], "ok")
            self.assertEqual(vault_api.context_owner_detail(root, s_mig, now=FIXED_NOW)["specVersion"], "skill-spec/v1")
            self.assertEqual(vault_api.context_owner_detail(root, s_split, now=FIXED_NOW)["status"], "active")
            self.assertEqual(vault_api.context_owner_detail(root, s_red, now=FIXED_NOW)["status"], "active")
            self.assertEqual(vault_api.context_owner_detail(root, prop_ids[0], now=FIXED_NOW)["status"], "proposed")
            self.assertEqual(vault_api.context_owner_detail(root, prop_ids[2], now=FIXED_NOW)["status"], "proposed")

    def _assert_zero_net_lift_rejected(self, root: Path, target: dict[str, Any], *, now: str | None = None) -> None:
        red_chg = {
            "action": "save_pair",
            "skill": {"specVersion": "skill-spec/v2", "title": "Избыточный дубль пилота", "body": V2_BODY_COMPACT},
            "binding": {"target": target, "coverage": "self", "operations": ["answer"], "match": "when",
                        "condition": "Базовый вопрос по факту карточки", "whenNot": "Оценка рисков релиза"},
            "evalSpec": V2_EVAL_SPEC,
        }
        red_prev = vault_api.context_preview(root, {"audience": "owner", "change": red_chg}, now=now)
        red_cli = run_cli(
            root, "personalization", "context", "apply", "--stdin",
            stdin=json.dumps({
                "audience": "owner", "revision": red_prev["revision"], "requestId": str(uuid.uuid4()),
                "sessionContext": {"tainted": False, "source": "interactive_chat"}, "change": red_chg,
                "gateReport": _gate_for(V2_BODY_COMPACT, abEval={
                    "scenariosRun": 2, "baselinePassRate": 1.0, "candidatePassRate": 1.0,
                    "netLift": 0.0, "regressions": 0, "tokenOverheadPct": 9.0,
                }),
            }),
            json_flag=True,
        )
        self.assertNotEqual(red_cli.returncode, 0)
        self.assertEqual(json.loads(red_cli.stdout)["errorCode"], "zero_net_lift")

    def test_full_migration_10_legacy_skills_11_proposals_and_undo(self) -> None:
        """Reproducible 3-direction synthetic fixture: 10 legacy v1 skills (>=2 >500 tok) + 11 proposals = 21 items + undo."""
        with patch("second_brain.personalization.context_model.datetime", _fixed_clock(FIXED_NOW)):
            fx = build_context_skills_vault(self.base / "synth-pilot")
            root, targets = fx["root"], fx["targets"]
            http, thread = start_background(root)
            self.addCleanup(stop_background, http, thread)

            target_cycle = (
                targets["P"], targets["IT"], targets["Home"], targets["Perf"], targets["Q"],
                {"kind": "vault"}, targets["Trip"], targets["P"], targets["Perf"], {"kind": "vault"},
            )
            ops_cycle = ("analyze", "report", "prepare", "change", "intake")
            for idx, tgt in enumerate(target_cycle):
                rev = vault_api.context_owner_view(root, now=FIXED_NOW)["revision"]
                body = (f"Подробный устаревший регламент шага {idx} без формальных правил и с повторами контекста. " * 45
                        if idx in (1, 4) else f"Старая проза методики №{idx} с несколькими абзацами рекомендаций. " * 14)
                vault_api.context_owner_apply(root, {
                    "action": "save_pair", "skill": {"title": f"Устаревший навык {idx:02d}", "body": body},
                    "binding": {"target": tgt, "coverage": "self", "operations": [ops_cycle[idx % len(ops_cycle)]],
                                "match": "when", "condition": f"Сценарий устаревшего навыка {idx:02d}"},
                }, rev, now=FIXED_NOW)

            chk0 = run_cli_json(root, "personalization", "check", json_flag=True)
            self.assertEqual((chk0["status"], chk0["context"]["issues"]), ("ok", []))
            self.assertEqual((chk0["context"]["counts"]["skills"], chk0["context"]["counts"]["bindings"]), (10, 10))
            view0 = vault_api.context_owner_view(root, {"limit": 50}, now=FIXED_NOW)
            skills = [it for it in view0["items"] if it["kind"] == "context_skill"]
            bindings = [it for it in view0["items"] if it["kind"] == "context_binding"]
            self.assertEqual((len(skills), view0["legacySpecCount"]), (10, 10))
            self.assertGreaterEqual(sum(1 for s in skills if s["bodyTokens"] > 500), 2)

            b_by_skill: dict[str, list[dict[str, Any]]] = {}
            for b in bindings:
                b_by_skill.setdefault(str(b["skillId"]), []).append(b)
            sample_project_target = targets["P"]

            open_prop_ids: list[str] = []
            for idx in range(11):
                p_chg = {
                    "action": "save_pair",
                    "skill": {"title": f"Пилотное предложение {idx:02d}", "body": f"Черновая методика пилота №{idx} " * 18},
                    "binding": {"target": sample_project_target if idx % 2 == 0 else {"kind": "vault"},
                                "coverage": "self", "operations": ["analyze"], "match": "when",
                                "condition": f"Пилотный сценарий проверки №{idx}"},
                }
                pv = vault_api.context_preview(root, {"audience": "owner", "change": p_chg}, now=FIXED_NOW)
                pr = vault_api.context_propose(
                    root, {"audience": "owner", "revision": pv["revision"], "requestId": str(uuid.uuid4()), "change": p_chg},
                    now=FIXED_NOW,
                )
                open_prop_ids.append(pr["proposalId"])
            self.assertEqual(vault_api.context_owner_proposals(root, {"limit": 50}, now=FIXED_NOW)["openCount"], 11)
            self._assert_zero_net_lift_rejected(root, sample_project_target, now=FIXED_NOW)

            did = run_cli_json(root, "draft", "create", "--scenario", "skill-migration",
                               "--intent", "Пилотная миграция 10 активных навыков и 11 предложений", json_flag=True)["draftId"]
            ops_21: list[dict[str, Any]] = []
            for idx, sk in enumerate(skills):
                sdet = vault_api.context_owner_detail(root, sk["id"], now=FIXED_NOW)
                bs = b_by_skill.get(sk["id"], [])
                if idx == 0:
                    ops_21.append({"action": "disable_redundant", "skillId": sk["id"], "skillRevision": sdet["revision"],
                                   "mode": "pause", "reasonCode": "zero_net_lift", "rationale": "Слепой A/B: Net Lift <= 0%"})
                elif sk["bodyTokens"] > 500:
                    b0 = bs[0]
                    ops_21.append({
                        "action": "split_skill", "sourceSkillId": sk["id"], "sourceSkillRevision": sdet["revision"],
                        "sourceAction": "pause", "rationale": f"Разбиение навыка ({sk['bodyTokens']} > 500 токенов) на 2 модуля v2",
                        "replacements": [
                            {"skill": {"specVersion": "skill-spec/v2", "title": f"{sk['title'][:60]} · Ч.1", "body": V2_BODY_COMPACT},
                             "binding": {"target": b0["target"], "coverage": b0["coverage"], "operations": [b0["operations"][0]],
                                         "purpose": b0["purpose"], "match": "when", "condition": f"Проверка источников ({idx}A)",
                                         "whenNot": f"Оценка сроков без источников ({idx}A)"},
                             "evalSpec": V2_EVAL_SPEC, "gateReport": _gate_for(V2_BODY_COMPACT)},
                            {"skill": {"specVersion": "skill-spec/v2", "title": f"{sk['title'][:60]} · Ч.2", "body": V2_BODY_SPLIT_B},
                             "binding": {"target": b0["target"], "coverage": b0["coverage"], "operations": [b0["operations"][-1]],
                                         "purpose": b0["purpose"], "match": "when", "condition": f"Сверка сроков и прогноза ({idx}B)",
                                         "whenNot": f"Фактологическая справка ({idx}B)"},
                             "evalSpec": V2_EVAL_SPEC, "gateReport": _gate_for(V2_BODY_SPLIT_B)},
                        ],
                    })
                else:
                    b_upds = []
                    for b_idx, b in enumerate(bs):
                        bdet = vault_api.context_owner_detail(root, b["id"], now=FIXED_NOW)
                        upd: dict[str, Any] = {"bindingId": b["id"], "bindingRevision": bdet["revision"]}
                        if b["match"] == "when":
                            upd["condition"] = (b.get("condition") or f"Условие {idx}.{b_idx}")[:170]
                            upd["whenNot"] = f"Исключить общие справочные вопросы вне навыка {idx}.{b_idx}"
                        b_upds.append(upd)
                    ops_21.append({
                        "action": "migrate_skill", "skillId": sk["id"], "skillRevision": sdet["revision"],
                        "skill": {"specVersion": "skill-spec/v2", "title": sk["title"][:90], "body": V2_BODY_COMPACT},
                        "bindingsUpdates": b_upds, "evalSpec": V2_EVAL_SPEC, "gateReport": _gate_for(V2_BODY_COMPACT),
                        "rationale": f"Перевод активного навыка {idx} в skill-spec/v2",
                    })

            for p_idx, pid in enumerate(open_prop_ids):
                pdet = vault_api.context_owner_detail(root, pid, now=FIXED_NOW)
                if p_idx < 4:
                    ops_21.append({"action": "migrate_proposal", "proposalId": pid, "proposalRevision": pdet["revision"],
                                   "decision": "reject", "reasonCode": "zero_net_lift", "rationale": "Отсев избыточного предложения"})
                elif p_idx < 7:
                    ops_21.append({
                        "action": "migrate_proposal", "proposalId": pid, "proposalRevision": pdet["revision"], "decision": "accept",
                        "change": {"action": "save_pair",
                                   "skill": {"specVersion": "skill-spec/v2", "title": f"Утверждённый пилот {p_idx}", "body": V2_BODY_SPLIT_B},
                                   "binding": {"target": sample_project_target, "coverage": "self", "operations": ["answer"], "match": "when",
                                               "condition": f"Узкий запрос пилота {p_idx}", "whenNot": f"Вне пилота {p_idx}", "group": "pilot_acc_grp"},
                                   "evalSpec": V2_EVAL_SPEC},
                        "gateReport": _gate_for(V2_BODY_SPLIT_B), "rationale": "Принят в v2 после прохождения гейта",
                    })
                else:
                    ops_21.append({
                        "action": "migrate_proposal", "proposalId": pid, "proposalRevision": pdet["revision"], "decision": "update_proposal",
                        "change": {"action": "save_pair",
                                   "skill": {"specVersion": "skill-spec/v2", "title": f"Обновлённый в очереди {p_idx}", "body": V2_BODY_COMPACT},
                                   "binding": {"target": {"kind": "vault"}, "coverage": "self", "operations": ["prepare"], "match": "when",
                                               "condition": f"Подготовка сводки {p_idx}", "whenNot": f"Точечный вопрос {p_idx}"},
                                   "evalSpec": V2_EVAL_SPEC},
                        "gateReport": _gate_for(V2_BODY_COMPACT), "rationale": "Переведён в v2 с паспортом гейта",
                    })
            self.assertEqual(len(ops_21), 21)

            staged = run_cli_json(root, "personalization", "context", "migration-stage", "--draft-id", did, "--generation", "0", "--stdin",
                                  data={"audience": "owner", "requestId": str(uuid.uuid4()), "operations": ops_21}, json_flag=True)
            self.assertEqual((staged["status"], staged["totalStaged"]), ("staged", 21))
            self.assertGreater(staged["summary"]["totalBeforeTokens"], staged["summary"]["totalAfterTokens"])
            self.assertGreater(staged["summary"]["tokenSavedPct"], 40)
            self.assertGreaterEqual(staged["summary"]["zeroNetLiftCount"], 5)

            st_diff, diff_web = _http_call(http, "GET", f"/api/drafts/diff?draftId={did}")
            self.assertEqual(st_diff, 200)
            all_keys = [item["opKey"] for item in diff_web["skillMigration"]["items"]]
            st_com, com_web = _http_call(http, "POST", "/api/drafts/commit", {
                "draftId": did, "reviewRevision": diff_web["reviewRevision"],
                "requestId": f"pilot-commit-{uuid.uuid4().hex[:8]}", "selectedIds": all_keys[:-1],
            })
            self.assertEqual(st_com, 200, com_web)
            self.assertEqual((com_web["appliedCount"], com_web["skippedCount"]), (20, 1))
            self.assertEqual(run_cli_json(root, "personalization", "check", json_flag=True)["status"], "ok")
            self.assertEqual(vault_api.context_owner_view(root, {"limit": 50}, now=FIXED_NOW)["legacySpecCount"], 0)

            self._cli_undo(root, com_web["opId"])
            self.assertEqual(run_cli_json(root, "personalization", "check", json_flag=True)["status"], "ok")
            self.assertEqual(vault_api.context_owner_view(root, {"limit": 50}, now=FIXED_NOW)["legacySpecCount"], 10)
            self.assertEqual(vault_api.context_owner_proposals(root, {"limit": 50}, now=FIXED_NOW)["openCount"], 11)

    @unittest.skipUnless(PERFQA_PILOT_PATH.is_dir(), "Local /Users/unknown_ru/vaults/perfqa-pilot not present")
    def test_perfqa_pilot_temp_copy_integrity_and_zero_mutation(self) -> None:
        """Verify current perfqa-pilot copy loads cleanly, rejects zero_net_lift, and NEVER mutates the live vault."""
        pilot_before = _non_private_stat_fingerprint(PERFQA_PILOT_PATH)
        pilot_copy = self.base / "perfqa-pilot-copy"
        shutil.copytree(PERFQA_PILOT_PATH, pilot_copy, symlinks=True)
        http, thread = start_background(pilot_copy)
        self.addCleanup(stop_background, http, thread)

        chk0 = run_cli_json(pilot_copy, "personalization", "check", json_flag=True)
        self.assertEqual((chk0["status"], chk0["context"]["issues"]), ("ok", []))
        self.assertGreaterEqual(chk0["context"]["counts"]["skills"], 10)
        view0 = vault_api.context_owner_view(pilot_copy, {"limit": 50})
        self.assertGreaterEqual(len(view0["items"]), 20)
        bindings = [it for it in view0["items"] if it["kind"] == "context_binding"]
        sample_project_target = next(b["target"] for b in bindings if b["target"]["kind"] == "project")
        st_drafts, drafts_web = _http_call(http, "GET", "/api/drafts")
        self.assertEqual(st_drafts, 200, drafts_web)
        self._assert_zero_net_lift_rejected(pilot_copy, sample_project_target)
        self.assertEqual(_non_private_stat_fingerprint(PERFQA_PILOT_PATH), pilot_before)


if __name__ == "__main__":
    unittest.main()
