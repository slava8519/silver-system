"""Wave 3 HTTP black-box regression and acceptance tests for /api/personalization/context/*."""
from __future__ import annotations

from datetime import datetime, timezone
from http.client import HTTPConnection
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from typing import Any
import unittest
from unittest.mock import patch
import uuid

from second_brain.core import storage
from second_brain.interfaces.web.webserver import start_background, stop_background
from second_brain.people import api as people_api
from second_brain.personalization import api as p_api
from second_brain.planning import api as planning_api
from second_brain.vault import api as vault_api

if __package__:
    from .context_skills_fixture import FIXED_NOW, build_context_skills_vault
else:
    from context_skills_fixture import FIXED_NOW, build_context_skills_vault

_CYRILLIC_RE = re.compile(r"[А-Яа-яЁё]")
_CONTEXT_ENDPOINTS = ("view", "detail", "proposals", "candidates", "resolve", "preview", "apply")


def _fixed_clock(moment_utc: str) -> type[datetime]:
    moment = datetime.strptime(moment_utc, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)

    class _Clock(datetime):
        @classmethod
        def now(cls, tz: Any = None) -> _Clock:
            dt = moment.astimezone(tz) if tz is not None else moment.replace(tzinfo=None)
            return cls(dt.year, dt.month, dt.day, dt.hour, dt.minute, dt.second, dt.microsecond, dt.tzinfo)

    return _Clock


def _find_record_path(root: Path, record_id: str) -> Path:
    path = storage.find_record(root, record_id)
    if path is None:
        raise AssertionError(f"Record not found: {record_id}")
    return path


class ContextSkillsWebWave3Test(unittest.TestCase):
    def setUp(self) -> None:
        self._clock_patch = patch("second_brain.personalization.context_model.datetime", _fixed_clock(FIXED_NOW))
        self._clock_patch.start()
        self.addCleanup(self._clock_patch.stop)
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.fx = build_context_skills_vault(Path(folder.name) / "vault")
        self.root: Path = self.fx["root"]
        self.http, thread = start_background(self.root)
        self.addCleanup(stop_background, self.http, thread)

    def _raw_request(
        self,
        path: str,
        raw_body: bytes | None = None,
        *,
        method: str = "POST",
        language: str | None = None,
        query: str = "",
    ) -> tuple[int, dict[str, Any]]:
        conn = HTTPConnection("127.0.0.1", self.http.server_port, timeout=5)
        try:
            headers: dict[str, str] = {
                "Content-Type": "application/json",
                "Cookie": self.http.owner.cookie,
                "Origin": f"http://127.0.0.1:{self.http.server_port}",
                "X-Brain-Vault": self.http.vault_binding,
            }
            if language is not None:
                headers["X-Brain-Language"] = language
            body = b"{}" if raw_body is None and method == "POST" else raw_body
            conn.request(method, f"{path}{query}", body, headers)
            resp = conn.getresponse()
            raw = resp.read()
            self.assertEqual(resp.headers.get("Cache-Control"), "no-store")
            parsed = json.loads(raw.decode("utf-8")) if raw else {}
            return resp.status, parsed
        finally:
            conn.close()

    def request(
        self,
        endpoint: str,
        data: dict[str, Any] | None = None,
        expected: int = 200,
        **kwargs: Any,
    ) -> dict[str, Any]:
        raw = json.dumps(data if data is not None else {}, ensure_ascii=False).encode("utf-8")
        status, parsed = self._raw_request(f"/api/personalization/context/{endpoint}", raw, **kwargs)
        self.assertEqual(status, expected, (endpoint, status, parsed))
        return parsed

    def preview(self, payload: dict[str, Any], *, expected: int = 200, **kwargs: Any) -> dict[str, Any]:
        rev = self.request("view")["revision"]
        res = self.request("preview", {"payload": payload, "revision": rev}, expected=expected, **kwargs)
        if expected != 200:
            return res
        return {"payload": payload, "revision": rev, "token": res["token"], "_preview": res}

    def apply_action(self, payload: dict[str, Any], *, expected: int = 200, **kwargs: Any) -> dict[str, Any]:
        prev = self.preview(payload, **kwargs)
        return self.request(
            "apply",
            {"payload": prev["payload"], "revision": prev["revision"], "token": prev["token"]},
            expected=expected,
            **kwargs,
        )

    def _pair_payload(
        self,
        target: dict[str, Any],
        *,
        title: str = "Правило",
        body: str = "Проверь детали.",
        coverage: str = "self",
        group: str = "grp",
        order: int = 10,
    ) -> dict[str, Any]:
        return {
            "action": "save_pair",
            "skill": {"title": title, "body": body},
            "binding": {
                "target": target,
                "coverage": coverage,
                "operations": ["analyze"],
                "purpose": "owner",
                "match": "always",
                "group": group,
                "order": order,
            },
        }

    def _seed_proposal(self, change: dict[str, Any]) -> str:
        with storage.write_lock(self.root):
            book = p_api.load_context_book(self.root, now=FIXED_NOW)
            prev = p_api.context_preview_proposal(
                book,
                change=change,
                scope_resolver=lambda t: vault_api.context_target_chain(self.root, t),
            )
            out = p_api.context_propose_change(
                book,
                change=change,
                revision=prev["revision"],
                request_id=str(uuid.uuid4()),
                scope_resolver=lambda t: vault_api.context_target_chain(self.root, t),
            )
            book.publish()
            return str(out["proposalId"])

    def test_view_strict_target_filtering_and_limit_cs01(self) -> None:
        self.apply_action(self._pair_payload(self.fx["targets"]["Home"], title="Дом", group="home-g", order=1))
        trip_res = self.apply_action(self._pair_payload(self.fx["targets"]["Trip"], title="Поездка", group="trip-g", order=2))
        trip_bid = next(r["id"] for r in trip_res["affected"] if r["kind"] == "context_binding")

        trip_view = self.request("view", {"target": self.fx["targets"]["Trip"]})
        self.assertEqual(trip_view["total"], 1)
        self.assertEqual([item["id"] for item in trip_view["items"]], [trip_bid])

        p_res = self.apply_action(self._pair_payload(self.fx["targets"]["P"], title="Прямой P", group="p-only", order=3))
        p_bid = next(r["id"] for r in p_res["affected"] if r["kind"] == "context_binding")
        for idx in range(50):
            self.apply_action(
                self._pair_payload(self.fx["targets"]["IT"], title=f"ИТ-{idx}", group=f"it-g-{idx}", order=100 + idx)
            )

        p_view = self.request("view", {"target": self.fx["targets"]["P"], "limit": 50})
        self.assertEqual(p_view["total"], 1)
        self.assertEqual([item["id"] for item in p_view["items"]], [p_bid])

    def test_view_and_detail_include_skill_status_cs03(self) -> None:
        applied = self.apply_action(self._pair_payload(self.fx["targets"]["P"], title="Статус навыка"))
        sid = next(r["id"] for r in applied["affected"] if r["kind"] == "context_skill")
        bid = next(r["id"] for r in applied["affected"] if r["kind"] == "context_binding")

        def _binding_skill_status() -> tuple[str, str]:
            v = self.request("view", {"kind": "context_binding", "target": self.fx["targets"]["P"]})
            d = self.request("detail", {"id": bid})
            return str(v["items"][0].get("skillStatus")), str(d.get("skillStatus"))

        self.assertEqual(_binding_skill_status(), ("active", "active"))
        self.apply_action({"action": "pause", "id": sid})
        self.assertEqual(_binding_skill_status(), ("paused", "paused"))
        self.apply_action({"action": "revoke", "id": sid})
        self.assertEqual(_binding_skill_status(), ("revoked", "revoked"))

        self.apply_action({"action": "restore", "id": sid, "version": 1})
        skill_md = self.root / f"Settings/Workflows/Context/Skills/{sid}.md"
        skill_md.write_bytes(skill_md.read_bytes().replace("Проверь детали.".encode("utf-8"), "Правка вручную.".encode("utf-8")))
        self.assertEqual(_binding_skill_status(), ("needs_review", "needs_review"))

    def test_api_check_lang_en_no_cyrillic_cs15(self) -> None:
        applied = self.apply_action(self._pair_payload(self.fx["targets"]["P"], title="En check"))
        sid = next(r["id"] for r in applied["affected"] if r["kind"] == "context_skill")
        skill_md = self.root / f"Settings/Workflows/Context/Skills/{sid}.md"
        skill_md.write_bytes(skill_md.read_bytes().replace("Проверь детали.".encode("utf-8"), "Edited.".encode("utf-8")))

        status1, body1 = self._raw_request("/api/check", None, method="GET", query="?snapshot=new&lang=en", language="en")
        self.assertEqual(status1, 200, body1)
        items1 = body1["issues"]["items"]
        self.assertIn("context.changed_card", {item.get("code") for item in items1})
        for item in items1:
            msg = str(item.get("message") or "")
            self.assertIsNone(_CYRILLIC_RE.search(msg), (item.get("code"), msg))

        bad_link = self.root / "Settings/Workflows/Context/Skills/evil-link.md"
        bad_link.symlink_to(self.root / "Settings/Workflows/Context/control.json")
        status2, body2 = self._raw_request("/api/check", None, method="GET", query="?snapshot=new&lang=en", language="en")
        self.assertEqual(status2, 200, body2)
        items2 = body2["issues"]["items"]
        codes2 = {item.get("code") for item in items2}
        self.assertIn("context.damaged", codes2)
        self.assertIn("state.unreadable", codes2)
        for item in items2:
            msg = str(item.get("message") or "")
            self.assertIsNone(_CYRILLIC_RE.search(msg), (item.get("code"), msg))

    def test_view_server_filters_and_skill_title_query_cs16(self) -> None:
        self.apply_action(self._pair_payload(self.fx["targets"]["P"], title="УникальныйЗаголовокРегрессии", group="alpha-g"))
        self.apply_action(self._pair_payload(self.fx["targets"]["IT"], title="Направление ИТ", group="beta-g"))
        self.apply_action(self._pair_payload(self.fx["targets"]["Sample"], title="Заметка аромат", group="gamma-g"))

        proj_only = self.request("view", {"kind": "context_binding", "targetKind": "project", "limit": 1, "offset": 0})
        self.assertEqual(proj_only["total"], 1)
        self.assertEqual(len(proj_only["items"]), 1)
        self.assertEqual(proj_only["items"][0]["target"]["kind"], "project")

        skills_only = self.request("view", {"kind": "context_skill"})
        self.assertEqual(skills_only["total"], 3)
        self.assertTrue(all(item["kind"] == "context_skill" for item in skills_only["items"]))

        by_title = self.request("view", {"kind": "context_binding", "query": "УникальныйЗаголовокРегрессии"})
        self.assertEqual(by_title["total"], 1)
        self.assertEqual(by_title["items"][0]["skillTitle"], "УникальныйЗаголовокРегрессии")

    def test_target_titles_all_kinds_and_private_isolation_cs25(self) -> None:
        src = storage.create(self.root, "note", "Источник", "Текст источника.", request_id="w3-priv-src")
        priv_canary = "PRIV_OBS_CANARY_W3_DO_NOT_LEAK"
        people_api.People(self.root).apply(
            {"id": self.fx["ids"]["person_a"]},
            {"id": "w3-priv-src", "path": src.relative_to(self.root).as_posix()},
            [{"kind": "observation", "direction": self.fx["ids"]["IT"], "visibility": "personal", "line": 1, "text": priv_canary}],
        )

        gantt_group_target = {
            "kind": "gantt_group",
            "id": planning_api.group_card_id(self.fx["ids"]["plan_a"], self.fx["ids"]["gantt_group_a_key"]),
        }
        all_targets = [
            ("V", self.fx["targets"]["V"]),
            ("IT", self.fx["targets"]["IT"]),
            ("P", self.fx["targets"]["P"]),
            ("Sample", self.fx["targets"]["Sample"]),
            ("T", self.fx["targets"]["T"]),
            ("Blue:metrics", self.fx["targets"]["Blue:metrics"]),
            ("person_a", self.fx["targets"]["person_a"]),
            ("team_a", self.fx["targets"]["team_a"]),
            ("plan_a", self.fx["targets"]["plan_a"]),
            ("objective_a", self.fx["targets"]["objective_a"]),
            ("kr_linked", self.fx["targets"]["kr_linked"]),
            ("gantt_group_a", gantt_group_target),
            ("weekly_review_a", self.fx["targets"]["weekly_review_a"]),
            ("report_series_a", self.fx["targets"]["report_series_a"]),
            ("report_issue_a", self.fx["targets"]["report_issue_a"]),
            ("report_template_custom_v2", self.fx["targets"]["report_template_custom_v2"]),
        ]
        prev = self.preview(self._pair_payload(self.fx["targets"]["person_a"], title="Для человека", group="p-person"))["_preview"]
        self.assertIsInstance(prev.get("targetTitles"), dict)

        for idx, (key, target_obj) in enumerate(all_targets):
            self.apply_action(self._pair_payload(target_obj, title=f"Навык-{key}", group=f"tg-{idx}", order=idx + 1))

        self._seed_proposal(self._pair_payload(self.fx["targets"]["person_a"], title="Предложение", group="prop-p"))
        viewed = self.request("view", {"limit": 50})
        props = self.request("proposals")
        person_bind_id = next(
            item["id"] for item in viewed["items"] if item["kind"] == "context_binding" and item["target"]["kind"] == "person"
        )
        detail = self.request("detail", {"id": person_bind_id})

        self.assertGreaterEqual(len(viewed.get("targetTitles") or {}), 15)
        for payload in (prev, viewed, props, detail):
            titles = payload.get("targetTitles")
            self.assertIsInstance(titles, dict)
            self.assertGreater(len(titles), 0)
            self.assertNotIn(priv_canary, json.dumps(payload, ensure_ascii=False))

    def test_view_and_detail_report_scope_mismatch_cs28(self) -> None:
        applied = self.apply_action(self._pair_payload(self.fx["targets"]["P"], title="Перенос P"))
        bid = next(r["id"] for r in applied["affected"] if r["kind"] == "context_binding")
        p_path = _find_record_path(self.root, self.fx["ids"]["P"])
        p_rec = storage.read_record(p_path)
        storage.edit(self.root, self.fx["ids"]["P"], p_rec["revision"], {"direction": self.fx["ids"]["Home"]})

        v = self.request("view", {"kind": "context_binding", "target": self.fx["targets"]["P"]})
        d = self.request("detail", {"id": bid})
        for row in (v["items"][0], d):
            self.assertEqual(row["status"], "needs_review")
            self.assertIs(row.get("scopeMismatch"), True)
            self.assertIs(row.get("brokenScope"), False)

    def test_strict_json_rejects_bad_payloads_on_all_routes_cs29(self) -> None:
        bad_bodies = (
            b'{"a":1,"a":2}',
            b'{"x":NaN}',
            b'{"x":Infinity}',
            b"[]",
            b'"plain-string"',
            b"123",
        )
        for endpoint in _CONTEXT_ENDPOINTS:
            for raw_body in bad_bodies:
                with self.subTest(endpoint=endpoint, body=raw_body):
                    status, parsed = self._raw_request(f"/api/personalization/context/{endpoint}", raw_body)
                    self.assertEqual(status, 400, (endpoint, raw_body, parsed))
                    self.assertEqual(parsed.get("error"), "invalid_fields", (endpoint, parsed))
                    self.assertEqual(parsed.get("code"), "invalid_fields", (endpoint, parsed))

    def test_preview_apply_rejects_target_card_drift_cs30(self) -> None:
        # save_binding: preview on P -> edit P -> apply returns 409 stale_revision
        seed = self.apply_action(self._pair_payload(self.fx["targets"]["P"], title="База TOCTOU"))
        sid = next(r["id"] for r in seed["affected"] if r["kind"] == "context_skill")

        bind_prev = self.preview({
            "action": "save_binding",
            "binding": {
                "skillId": sid,
                "target": self.fx["targets"]["P"],
                "coverage": "self",
                "operations": ["analyze"],
                "purpose": "owner",
                "match": "always",
                "group": "toctou-b",
                "order": 20,
            },
        })
        p_path = _find_record_path(self.root, self.fx["ids"]["P"])
        storage.edit(self.root, self.fx["ids"]["P"], storage.read_record(p_path)["revision"], {"body": "Дрейф карточки P #1."})
        err_bind = self.request(
            "apply",
            {"payload": bind_prev["payload"], "revision": bind_prev["revision"], "token": bind_prev["token"]},
            expected=409,
        )
        self.assertEqual(err_bind["error"], "stale_revision")

        # save_skill: preview on sid bound to P -> edit P -> apply returns 409 stale_revision
        skill_prev = self.preview({
            "action": "save_skill",
            "skill": {"id": sid, "title": "Обновлённый", "body": "Новое тело навыка."},
        })
        storage.edit(self.root, self.fx["ids"]["P"], storage.read_record(p_path)["revision"], {"body": "Дрейф карточки P #2."})
        err_skill = self.request(
            "apply",
            {"payload": skill_prev["payload"], "revision": skill_prev["revision"], "token": skill_prev["token"]},
            expected=409,
        )
        self.assertEqual(err_skill["error"], "stale_revision")

    def test_apply_maps_storage_conflict_error_to_409_cs42(self) -> None:
        prev = self.preview(self._pair_payload(self.fx["targets"]["P"], title="Конфликт записи"))
        with patch.object(p_api, "context_apply_owner_action", side_effect=storage.ConflictError("concurrent write")):
            err = self.request(
                "apply",
                {"payload": prev["payload"], "revision": prev["revision"], "token": prev["token"]},
                expected=409,
            )
        self.assertIn(err["error"], ("conflict", "stale_revision"))

    def test_http11_keepalive_reuse_and_connection_close(self) -> None:
        conn = HTTPConnection("127.0.0.1", self.http.server_port, timeout=5)
        self.addCleanup(conn.close)
        conn.request("GET", "/workspace.js")
        r1 = conn.getresponse()
        body1 = r1.read()
        self.assertEqual((r1.status, r1.version), (200, 11))
        self.assertGreater(int(r1.headers.get("Content-Length", "0")), 0)
        self.assertNotEqual((r1.headers.get("Connection") or "").lower(), "close")
        sock = conn.sock
        self.assertIsNotNone(sock)

        etag = r1.headers.get("ETag")
        self.assertIsNotNone(etag)
        conn.request("GET", "/workspace.js", headers={"If-None-Match": str(etag)})
        r2 = conn.getresponse()
        body2 = r2.read()
        self.assertEqual((r2.status, r2.version, body2), (304, 11, b""))
        self.assertIs(conn.sock, sock)
        self.assertGreater(len(body1), 0)

        conn.request("GET", "/api/planning-vault")
        r3 = conn.getresponse()
        r3.read()
        self.assertEqual((r3.status, r3.version), (200, 11))
        self.assertIs(conn.sock, sock)

        # Error (>= 400) and 413 responses must close the connection cleanly.
        bad_headers = {
            "Content-Type": "application/json",
            "Cookie": self.http.owner.cookie,
            "Origin": f"http://127.0.0.1:{self.http.server_port}",
            "X-Brain-Vault": self.http.vault_binding,
        }
        conn.request("POST", "/api/personalization/context/detail", b'{"id":"bad"}', bad_headers)
        r_err = conn.getresponse()
        r_err.read()
        self.assertEqual(r_err.status, 400)
        self.assertEqual((r_err.headers.get("Connection") or "").lower(), "close")
        self.assertIsNone(conn.sock)

        conn.request("POST", "/api/personalization/context/view", b"x" * 70000, bad_headers)
        r_big = conn.getresponse()
        r_big.read()
        self.assertEqual(r_big.status, 413)
        self.assertEqual((r_big.headers.get("Connection") or "").lower(), "close")
        self.assertIsNone(conn.sock)

        # When draining=True, already-accepted keep-alive 200 and 304 responses advertise Connection: close.
        conn_200 = HTTPConnection("127.0.0.1", self.http.server_port, timeout=5)
        conn_304 = HTTPConnection("127.0.0.1", self.http.server_port, timeout=5)
        self.addCleanup(conn_200.close)
        self.addCleanup(conn_304.close)
        for c in (conn_200, conn_304):
            c.request("GET", "/api/planning-vault")
            r_pre = c.getresponse()
            r_pre.read()
            self.assertEqual(r_pre.status, 200)
        self.http.draining = True
        try:
            conn_200.request("GET", "/api/planning-vault")
            r_drain_200 = conn_200.getresponse()
            r_drain_200.read()
            self.assertEqual(r_drain_200.status, 200)
            self.assertEqual((r_drain_200.headers.get("Connection") or "").lower(), "close")
            self.assertIsNone(conn_200.sock)

            conn_304.request("GET", "/workspace.js", headers={"If-None-Match": str(etag)})
            r_drain_304 = conn_304.getresponse()
            r_drain_304.read()
            self.assertEqual(r_drain_304.status, 304)
            self.assertEqual((r_drain_304.headers.get("Connection") or "").lower(), "close")
            self.assertIsNone(conn_304.sock)
        finally:
            self.http.draining = False


if __name__ == "__main__":
    unittest.main()
