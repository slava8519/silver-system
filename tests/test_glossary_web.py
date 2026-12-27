"""HTTP black-box tests for /api/glossary/* and retired P5 /api/personalization/* routes."""

from __future__ import annotations

from http.client import HTTPConnection
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from typing import Any
import unittest
from unittest.mock import Mock, patch
import uuid

from second_brain.core import storage
from second_brain.interfaces.web.webserver import start_background, stop_background
from second_brain.vault import api as vault_api

_CYRILLIC_RE = re.compile(r"[А-Яа-яЁё]")
_GLOSSARY_ENDPOINTS = ("view", "proposals", "lookup", "preview", "apply")


class GlossaryWebTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = storage.initialize(Path(folder.name) / "Vault")
        self.http, thread = start_background(self.root)
        self.addCleanup(stop_background, self.http, thread)

    def _raw_request(
        self,
        path: str,
        raw_body: bytes | None = None,
        *,
        method: str = "POST",
        origin: bool | str = True,
        binding: bool | str = True,
        host: str | None = None,
        cookie: bool | str = True,
        content_type: str = "application/json",
        language: str | None = None,
        query: str = "",
        sec_fetch_site: str | None = None,
        server: Any = None,
    ) -> tuple[int, dict[str, Any], Any]:
        srv = server or self.http
        conn = HTTPConnection("127.0.0.1", srv.server_port, timeout=5)
        try:
            headers: dict[str, str] = {"Content-Type": content_type}
            if cookie is True:
                headers["Cookie"] = srv.owner.cookie
            elif isinstance(cookie, str):
                headers["Cookie"] = cookie
            if origin is True:
                headers["Origin"] = f"http://127.0.0.1:{srv.server_port}"
            elif isinstance(origin, str):
                headers["Origin"] = origin
            if binding is True:
                headers["X-Brain-Vault"] = srv.vault_binding
            elif isinstance(binding, str):
                headers["X-Brain-Vault"] = binding
            if host is not None:
                headers["Host"] = host
            if language is not None:
                headers["X-Brain-Language"] = language
            if sec_fetch_site is not None:
                headers["Sec-Fetch-Site"] = sec_fetch_site
            body = b"{}" if raw_body is None and method == "POST" else raw_body
            conn.request(method, f"{path}{query}", body, headers)
            resp = conn.getresponse()
            raw = resp.read()
            self.assertEqual(resp.headers.get("Cache-Control"), "no-store")
            parsed = json.loads(raw.decode("utf-8")) if raw else {}
            return resp.status, parsed, resp.headers
        finally:
            conn.close()

    def request(
        self,
        endpoint: str,
        data: dict[str, Any] | None = None,
        expected: int = 200,
        *,
        prefix: str = "/api/glossary/",
        **kwargs: Any,
    ) -> dict[str, Any]:
        raw = json.dumps(data if data is not None else {}, ensure_ascii=False).encode("utf-8")
        status, parsed, _ = self._raw_request(prefix + endpoint, raw, **kwargs)
        self.assertEqual(status, expected, (endpoint, status, parsed))
        return parsed

    def test_guards_retired_p5_routes_and_body_limit(self) -> None:
        for bad in (
            {"origin": False},
            {"origin": "http://example.test"},
            {"origin": "null"},
            {"binding": False},
            {"host": "example.test:80"},
            {"cookie": False},
            {"cookie": "second_brain_owner=invalid"},
            {"sec_fetch_site": "cross-site"},
            {"query": "?foo=1"},
        ):
            with self.subTest(bad=bad):
                self.request("view", expected=403, **bad)

        get_status, _, _ = self._raw_request("/api/glossary/view", None, method="GET")
        self.assertEqual(get_status, 403)
        self.request("view", expected=409, binding="wrong-binding")
        self.request("view", expected=415, content_type="text/plain")

        restricted, thread = start_background(self.root, binding=Mock(restricted=True, current=lambda: True))
        self.addCleanup(stop_background, restricted, thread)
        for endpoint in _GLOSSARY_ENDPOINTS:
            self.request(endpoint, expected=403, server=restricted)

        # Retired P5 routes return 400 invalid_fields; schedule stays alive.
        for old in ("view", "proposals", "preview", "apply", "resolve"):
            res = self.request(old, prefix="/api/personalization/", expected=400)
            self.assertEqual(res["error"], "invalid_fields")
        sched = self.request("schedule", {"action": "read"}, prefix="/api/personalization/")
        self.assertEqual(sched["egress_mode"], "local_only")

        # Unknown glossary route and invalid strict JSON (duplicate keys).
        self.assertEqual(self.request("unknown", expected=400)["error"], "invalid_fields")
        dup_status, dup_body, _ = self._raw_request("/api/glossary/view", b'{"query":"a","query":"b"}')
        self.assertEqual((dup_status, dup_body["error"]), (400, "invalid_fields"))

        # Exact 65536 bytes passes; 65537 bytes fails with 413.
        with patch.object(vault_api, "glossary_owner_view", return_value={"items": [], "total": 0}, create=True):
            base = b'{"query":"abc"}'
            exact = base[:-1] + (b" " * (65536 - len(base))) + b"}"
            self.assertEqual(self._raw_request("/api/glossary/view", exact)[0], 200)
            over = base[:-1] + (b" " * (65537 - len(base))) + b"}"
            self.assertEqual(self._raw_request("/api/glossary/view", over)[0], 413)

    def test_token_lifecycle_preview_apply_clear_on_forget_and_cross_server(self) -> None:
        rev = "c" * 64
        save_payload = {
            "action": "save",
            "term": "Release Gate",
            "aliases": ["РГ"],
            "definition": "Контрольная точка перед релизом.",
            "scope": "vault",
        }
        forget_payload = {"action": "forget", "id": str(uuid.uuid4())}

        def fake_preview(_root: Path, payload: dict[str, Any], revision: str) -> dict[str, Any]:
            return {"revision": revision, "action": payload["action"], "valid": True, "summary": {}, "conflicts": []}

        def fake_apply(_root: Path, payload: dict[str, Any], _revision: str) -> dict[str, Any]:
            return {"changed": True, "action": payload["action"], "revision": "d" * 64, "id": str(uuid.uuid4())}

        with (
            patch.object(vault_api, "glossary_owner_preview", fake_preview, create=True),
            patch.object(vault_api, "glossary_owner_apply", fake_apply, create=True),
        ):
            # Issue preview token, reject tampered payload, reject cross-server, reject expired (>300s).
            prev = self.request("preview", {"payload": save_payload, "revision": rev})
            self.assertEqual(prev["expiresIn"], 300)
            token = prev["token"]

            tampered = {**save_payload, "term": "Other"}
            self.assertEqual(
                self.request("apply", {"payload": tampered, "revision": rev, "token": token}, expected=409)["error"],
                "review_required",
            )

            alternate, alt_thread = start_background(self.root)
            self.addCleanup(stop_background, alternate, alt_thread)
            self.assertEqual(
                self.request("apply", {"payload": save_payload, "revision": rev, "token": token}, expected=409, server=alternate)["error"],
                "review_required",
            )

            with patch("second_brain.interfaces.web.personalization_web.monotonic", return_value=0):
                exp_prev = self.request("preview", {"payload": save_payload, "revision": rev})
            with patch("second_brain.interfaces.web.personalization_web.monotonic", return_value=301):
                self.assertEqual(
                    self.request("apply", {"payload": save_payload, "revision": rev, "token": exp_prev["token"]}, expected=409)["error"],
                    "review_required",
                )

            # Second preview token is invalidated once mutating apply/forget succeeds; replay also fails.
            forget_prev = self.request("preview", {"payload": forget_payload, "revision": rev})
            applied = self.request("apply", {"payload": forget_payload, "revision": rev, "token": forget_prev["token"]})
            self.assertTrue(applied["changed"])
            self.assertEqual(
                self.request("apply", {"payload": forget_payload, "revision": rev, "token": forget_prev["token"]}, expected=409)["error"],
                "review_required",
            )
            self.assertEqual(
                self.request("apply", {"payload": save_payload, "revision": rev, "token": token}, expected=409)["error"],
                "review_required",
            )

            # All 8 owner actions are accepted; unsupported action rejected.
            for action in ("save", "accept", "merge_alias", "archive", "restore", "reconcile", "forget", "configure"):
                p = self.request("preview", {"payload": {"action": action}, "revision": rev})
                self.assertEqual(p["action"], action)
            self.assertEqual(
                self.request("preview", {"payload": {"action": "unknown_op"}, "revision": rev}, expected=400)["error"],
                "invalid_fields",
            )

    def test_error_status_mapping_lookup_and_en_translation_preserves_owner_fields(self) -> None:
        status_cases = [
            ("disabled", 403),
            ("gone", 400),
            ("missing", 400),
            ("invalid_fields", 400),
            ("invalid_scope", 400),
            ("invalid_transition", 400),
            ("stale_revision", 409),
            ("review_required", 409),
            ("alias_exists", 409),
            ("duplicate", 409),
            ("needs_review", 409),
            ("broken_scope", 409),
            ("damaged", 409),
            ("queue_full", 409),
            ("conflict", 409),
        ]
        for code, http_status in status_cases:
            with self.subTest(code=code):
                with patch.object(vault_api, "glossary_owner_view", side_effect=ValueError(code), create=True):
                    res = self.request("view", expected=http_status, language="en")
                    self.assertEqual((res["error"], res["code"]), (code, code))
                    self.assertTrue(res["message"])
                    self.assertIsNone(_CYRILLIC_RE.search(res["message"]), res)

        # Lookup accepts single `term` convenience field and maps disabled/ok.
        lookup_ok = {
            "status": "ok",
            "revision": "e" * 64,
            "dataOnly": True,
            "matches": [{"index": 0, "term": "ТТ", "definition": "Трекер тренировок"}],
            "unknown": [],
        }
        with patch.object(vault_api, "glossary_lookup", return_value=lookup_ok, create=True) as mock_lookup:
            res_single = self.request("lookup", {"term": "ТТ", "directionId": "personal"})
            self.assertEqual(res_single["matches"][0]["term"], "ТТ")
            self.assertEqual(mock_lookup.call_args.args[1], {"directionId": "personal", "terms": ["ТТ"]})

        with patch.object(vault_api, "glossary_lookup", return_value={"status": "disabled"}, create=True):
            dis = self.request("lookup", {"terms": ["ТТ"]}, expected=403, language="en")
            self.assertEqual(dis["error"], "disabled")
            self.assertIsNone(_CYRILLIC_RE.search(dis["message"]))

        # EN translation translates issues/warnings/conflicts diagnostics without altering owner-authored term/definition.
        view_payload = {
            "enabled": True,
            "proposals": True,
            "revision": "f" * 64,
            "counts": {"active": 1, "proposed": 0, "archived": 0},
            "directions": [],
            "projects": [],
            "issues": [{"code": "glossary.changed_card", "message": "Карточка термина была изменена вручную и требует сверки перед изменением."}],
            "warnings": ["Состояние словаря изменилось. Обновите страницу и повторите просмотр."],
            "conflicts": [{"term": "Изо Е Супер", "message": "Такой алиас или термин уже используется в выбранной области."}],
            "legacyP5Count": 0,
            "items": [{"term": "Изо Е Супер", "aliases": ["изо е"], "definition": "Синтетический древесно-амбровый компонент.", "outputForm": "Iso E Super"}],
            "total": 1,
            "nextOffset": None,
        }
        with patch.object(vault_api, "glossary_owner_view", return_value=view_payload, create=True):
            en_view = self.request("view", language="en")
        self.assertEqual(en_view["items"][0]["term"], "Изо Е Супер")
        self.assertEqual(en_view["items"][0]["definition"], "Синтетический древесно-амбровый компонент.")
        self.assertIsNone(_CYRILLIC_RE.search(en_view["issues"][0]["message"]))
        self.assertIsNone(_CYRILLIC_RE.search(en_view["warnings"][0]))
        self.assertEqual(en_view["conflicts"][0]["term"], "Изо Е Супер")
        self.assertIsNone(_CYRILLIC_RE.search(en_view["conflicts"][0]["message"]))

    def test_view_route_returns_needs_review_in_lifecycle_tabs_and_items_when_disabled(self) -> None:
        def _apply_http(payload: dict[str, Any], revision: str) -> dict[str, Any]:
            prev = self.request("preview", {"payload": payload, "revision": revision})
            return self.request("apply", {"payload": payload, "revision": revision, "token": prev["token"]})

        v0 = self.request("view")
        s1 = _apply_http({"action": "save", "term": "Release Gate", "definition": "Контроль релиза.", "scope": "vault"}, v0["revision"])
        s2 = _apply_http({"action": "save", "term": "Canary", "definition": "Процентный релиз.", "scope": "vault"}, s1["revision"])
        s3 = _apply_http({"action": "save", "term": "Legacy Term", "definition": "Устаревший термин.", "scope": "vault"}, s2["revision"])
        s4 = _apply_http({"action": "archive", "id": s3["id"]}, s3["revision"])

        # External manual edits put active and archived terms into needs_review, yet /api/glossary/view keeps them in their lifecycle tabs
        for tid in (s1["id"], s4["id"]):
            cp = self.root / f"Settings/Glossary/{tid}.md"
            cp.write_bytes(cp.read_bytes() + b"\nmanual tamper\n")

        active_view = self.request("view", {"status": "active"})
        active_by_id = {row["id"]: row for row in active_view["items"]}
        self.assertEqual((active_by_id[s1["id"]]["status"], active_by_id[s1["id"]]["lifecycleStatus"]), ("needs_review", "active"))
        self.assertEqual(active_by_id[s2["id"]]["status"], "active")

        archived_view = self.request("view", {"status": "archived"})
        self.assertEqual((archived_view["items"][0]["id"], archived_view["items"][0]["status"], archived_view["items"][0]["lifecycleStatus"]),
                         (s4["id"], "needs_review", "archived"))

        # Pausing Glossary keeps /api/glossary/view paginated items while /api/glossary/lookup returns 403 disabled
        _apply_http({"action": "configure", "enabled": False}, active_view["revision"])
        paused_view = self.request("view", {"status": "active", "limit": 1, "offset": 0})
        self.assertFalse(paused_view["enabled"])
        self.assertEqual((len(paused_view["items"]), paused_view["total"], paused_view["nextOffset"]), (1, 2, 1))
        self.assertEqual(self.request("lookup", {"terms": ["Canary"]}, expected=403)["error"], "disabled")

    def test_http_id_filter_before_preview_proposals_metadata_and_data_only(self) -> None:
        dir_id = str(storage.read_record(storage.create(self.root, "direction", "IT", "Services.", request_id="web-dir-it"))["id"])
        v0 = self.request("view")
        self.assertTrue(v0["dataOnly"])
        pv_save = self.request("preview", {
            "payload": {"action": "save", "term": "Release Gate", "definition": "Контроль.", "outputForm": "RG", "sources": ["Notes/A.md"], "scope": "direction", "scopeId": dir_id},
            "revision": v0["revision"],
        })
        self.assertTrue(pv_save["dataOnly"])
        self.assertIsNone(pv_save["before"])
        saved = self.request("apply", {"payload": {"action": "save", "term": "Release Gate", "definition": "Контроль.", "outputForm": "RG", "sources": ["Notes/A.md"], "scope": "direction", "scopeId": dir_id}, "revision": v0["revision"], "token": pv_save["token"]})
        self.assertTrue(saved["dataOnly"])

        # GL-A03: /api/glossary/view supports {"id": ..., "status": "all"} and /api/glossary/preview includes before
        by_id = self.request("view", {"id": saved["id"], "status": "all"})
        self.assertEqual((by_id["total"], by_id["items"][0]["id"], by_id["dataOnly"]), (1, saved["id"], True))
        edit_payload = {"action": "save", "id": saved["id"], "term": "Release Gate", "definition": "Updated.", "outputForm": "RG2", "sources": ["Notes/B.md"], "scope": "vault", "scopeId": None}
        pv_edit = self.request("preview", {"payload": edit_payload, "revision": saved["revision"]})
        self.assertTrue(pv_edit["dataOnly"])
        self.assertEqual((pv_edit["before"]["outputForm"], pv_edit["before"]["sources"]), ("RG", ["Notes/A.md"]))
        pv_fg = self.request("preview", {"payload": {"action": "forget", "id": saved["id"]}, "revision": saved["revision"]})
        self.assertEqual((pv_fg["before"]["id"], pv_fg["forgetPlan"]["deletedCount"]), (saved["id"], 1))

        # GL-A08 & GL-A18: /api/glossary/proposals returns directions/projects/dataOnly and /api/glossary/lookup returns dataOnly
        p_prop = vault_api.glossary_preview(self.root, {"audience": "owner", "change": {"action": "save_term", "term": "Канарейка", "definition": "", "question": "Q?", "scope": "direction", "scopeId": dir_id}})
        vault_api.glossary_propose(self.root, {"audience": "owner", "revision": p_prop["revision"], "requestId": str(uuid.uuid4()), "change": p_prop["change"]})
        props = self.request("proposals")
        self.assertTrue(props["dataOnly"])
        self.assertEqual([d["id"] for d in props["directions"]], [dir_id])
        self.assertEqual(props["projects"], [])
        lu = self.request("lookup", {"terms": ["Release Gate"]})
        self.assertTrue(lu["dataOnly"])


if __name__ == "__main__":
    unittest.main()
