"""CS4.C black-box HTTP tests for /api/personalization/context/* (CS4.1, A08)."""
from __future__ import annotations

from datetime import datetime, timezone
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
from second_brain.personalization import api as p_api
from second_brain.vault import api as vault_api

if __package__:
    from .context_skills_fixture import FIXED_NOW, build_context_skills_vault
else:
    from context_skills_fixture import FIXED_NOW, build_context_skills_vault

_CYRILLIC_RE = re.compile(r"[А-Яа-яЁё]")
_CONTEXT_ENDPOINTS = ("view", "detail", "proposals", "candidates", "resolve", "preview", "apply", "packs")


def _fixed_clock(moment_utc: str) -> type[datetime]:
    moment = datetime.strptime(moment_utc, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)

    class _Clock(datetime):
        @classmethod
        def now(cls, tz: Any = None) -> _Clock:
            dt = moment.astimezone(tz) if tz is not None else moment.replace(tzinfo=None)
            return cls(dt.year, dt.month, dt.day, dt.hour, dt.minute, dt.second, dt.microsecond, dt.tzinfo)

    return _Clock


def _warning_texts(warnings: list[Any]) -> list[str]:
    texts: list[str] = []
    for item in warnings:
        if isinstance(item, str):
            texts.append(item)
        elif isinstance(item, dict) and isinstance(item.get("message"), str):
            texts.append(item["message"])
    return texts


def _extract_ids(payload: Any) -> list[str]:
    found: list[str] = []
    if isinstance(payload, dict):
        for key, value in payload.items():
            if key in ("id", "skillId", "bindingId", "proposalId") and isinstance(value, str):
                found.append(value)
            else:
                found.extend(_extract_ids(value))
    elif isinstance(payload, list):
        for item in payload:
            found.extend(_extract_ids(item))
    return found


class ContextSkillsWebTest(unittest.TestCase):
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
        origin: bool | str = True,
        binding: bool | str = True,
        host: bool | str = True,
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
            if isinstance(host, str):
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
        prefix: str = "/api/personalization/context/",
        **kwargs: Any,
    ) -> dict[str, Any]:
        raw = json.dumps(data if data is not None else {}, ensure_ascii=False).encode("utf-8")
        status, parsed, _ = self._raw_request(prefix + endpoint, raw, **kwargs)
        self.assertEqual(status, expected, (endpoint, status, parsed))
        return parsed

    def preview(self, payload: dict[str, Any], *, revision: str | None = None, expected: int = 200, **kwargs: Any) -> dict[str, Any]:
        rev = revision if revision is not None else self.request("view")["revision"]
        res = self.request("preview", {"payload": payload, "revision": rev}, expected=expected, **kwargs)
        if expected != 200:
            return res
        self.assertIsInstance(res.get("token"), str)
        self.assertEqual(res.get("revision"), rev)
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
        title: str = "Готовность релиза",
        body: str = "Проверь блокеры и тестирование.",
        match: str = "when",
        condition: str = "Когда оцениваем выпуск",
        group: str = "release-check",
        order: int = 100,
    ) -> dict[str, Any]:
        binding: dict[str, Any] = {
            "target": target,
            "coverage": "subtree",
            "operations": ["analyze"],
            "purpose": "owner",
            "match": match,
            "group": group,
            "order": order,
        }
        if match == "when":
            binding["condition"] = condition
        return {"action": "save_pair", "skill": {"title": title, "body": body}, "binding": binding}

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

    def test_http_guards_gateway_unknown_endpoint_and_65536_body_limit(self) -> None:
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
        get_status, get_parsed, _ = self._raw_request("/api/personalization/context/view", None, method="GET")
        self.assertEqual(get_status, 403, get_parsed)
        self.request("view", expected=409, binding="wrong-vault-binding")
        self.request("view", expected=415, content_type="text/plain")

        restricted, thread = start_background(self.root, binding=Mock(restricted=True, current=lambda: True))
        self.addCleanup(stop_background, restricted, thread)
        for endpoint in _CONTEXT_ENDPOINTS:
            self.request(endpoint, expected=403, server=restricted)

        unknown = self.request("nonexistent", expected=400)
        self.assertEqual(unknown["error"], "invalid_fields")

        # 65536 bytes is accepted (does not trigger 413), 65537 bytes returns 413.
        rev = self.request("view")["revision"]
        base_obj = {
            "payload": self._pair_payload(self.fx["targets"]["P"], body="Проверка лимита тела."),
            "revision": rev,
        }
        compact = json.dumps(base_obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self.assertLess(len(compact), 65536)
        exact_65536 = compact[:-1] + (b" " * (65536 - len(compact))) + b"}"
        self.assertEqual(len(exact_65536), 65536)
        status_ok, parsed_ok, _ = self._raw_request("/api/personalization/context/preview", exact_65536)
        self.assertEqual(status_ok, 200, parsed_ok)
        self.assertIsInstance(parsed_ok.get("token"), str)

        over_65537 = compact[:-1] + (b" " * (65537 - len(compact))) + b"}"
        self.assertEqual(len(over_65537), 65537)
        status_413, parsed_413, _ = self._raw_request("/api/personalization/context/preview", over_65537)
        self.assertEqual(status_413, 413, parsed_413)
        self.assertIn("error", parsed_413)

    def test_all_seven_endpoints_filters_proposals_and_p5_independence(self) -> None:
        # Empty view creates no directories and P5 remains independent.
        empty_view = self.request("view")
        self.assertTrue(empty_view["enabled"])
        self.assertTrue(empty_view["proposals"])
        self.assertEqual((empty_view["total"], empty_view["items"]), (0, []))
        self.assertFalse((self.root / "Settings/Workflows/Context").exists())
        self.assertFalse((self.root / "Settings/State/preferences/context").exists())
        glossary_empty = self.request("view", prefix="/api/glossary/")
        self.assertEqual((glossary_empty["total"], glossary_empty["items"]), (0, []))
        self.assertIsInstance(glossary_empty["enabled"], bool)
        self.assertFalse((self.root / "Settings/Glossary").exists())
        self.assertFalse((self.root / "Settings/State/preferences/glossary").exists())

        # Preview save_pair gives first-approval warning without creating files; apply materializes v1.
        pair_payload = self._pair_payload(self.fx["targets"]["P"])
        prev = self.preview(pair_payload)
        self.assertTrue(prev["_preview"].get("warnings"), prev["_preview"])
        self.assertFalse((self.root / "Settings/Workflows/Context").exists())

        applied = self.request(
            "apply",
            {"payload": prev["payload"], "revision": prev["revision"], "token": prev["token"]},
        )
        self.assertTrue(applied["changed"])
        affected = {row["kind"]: row for row in applied["affected"]}
        sid, bid_p = affected["context_skill"]["id"], affected["context_binding"]["id"]

        # Update skill v1 -> v2 and attach second binding to Q.
        self.apply_action({
            "action": "save_skill",
            "skill": {"id": sid, "title": "Готовность релиза v2", "body": "Обновлённое тело v2."},
        })
        bind_q_res = self.apply_action({
            "action": "save_binding",
            "binding": {
                "skillId": sid,
                "target": self.fx["targets"]["Q"],
                "coverage": "self",
                "operations": ["analyze"],
                "purpose": "owner",
                "match": "always",
                "group": "release-check",
                "order": 100,
            },
        })
        bid_q = bind_q_res["affected"][0]["id"]

        # View filters: no body on skill cards, target returns chain, skillId filters bindings, pagination works.
        view_all = self.request("view", {"limit": 2, "offset": 0})
        self.assertEqual(view_all["total"], 3)
        self.assertEqual(len(view_all["items"]), 2)
        self.assertEqual(view_all["nextOffset"], 2)
        for row in view_all["items"]:
            self.assertNotIn("body", row)

        view_p = self.request("view", {"target": self.fx["targets"]["P"]})
        self.assertEqual(view_p["chain"][0], self.fx["targets"]["P"])
        self.assertEqual([row["id"] for row in view_p["items"]], [bid_p])

        view_skill = self.request("view", {"skillId": sid, "status": "active", "query": "release-check"})
        self.assertEqual({row["id"] for row in view_skill["items"]}, {bid_p, bid_q})

        # Detail endpoint returns current and historical versions.
        d2 = self.request("detail", {"id": sid})
        self.assertEqual((d2["version"], d2["body"], d2["bindingCount"]), (2, "Обновлённое тело v2.", 2))
        d1 = self.request("detail", {"id": sid, "version": 1})
        self.assertEqual(
            (d1["version"], d1["requestedVersion"], d1["body"]),
            (2, 1, "Проверь блокеры и тестирование."),
        )
        self.assertIn("selectedText", d1)

        # Manual simulation via candidates & resolve matches CLI without writing files.
        cand_query = {"target": self.fx["targets"]["P"], "operation": "analyze", "audience": "owner", "purpose": "owner"}
        cands = self.request("candidates", cand_query)
        self.assertEqual(cands["status"], "ok")
        self.assertEqual([c["bindingId"] for c in cands["candidates"]], [bid_p])
        self.assertNotIn("body", cands["candidates"][0])

        res_ok = self.request("resolve", {**cand_query, "revision": cands["revision"], "votes": {bid_p: "yes"}})
        self.assertEqual(res_ok["status"], "ok")
        self.assertEqual(res_ok["selected"][0]["body"], "Обновлённое тело v2.")
        res_unclear = self.request("resolve", {**cand_query, "revision": cands["revision"], "votes": {bid_p: "unclear"}})
        self.assertEqual(res_unclear["status"], "uncertain")

        # Proposals endpoint separates context proposals from P5 and leaves Inbox untouched.
        inbox_before = tuple((self.root / "Inbox").iterdir())
        long_body = "Длинный текст предложения. " * 15
        pid = self._seed_proposal({
            "action": "save_pair",
            "skill": {"title": "Предложенный навык", "body": long_body},
            "binding": {"target": self.fx["targets"]["Trip"], "coverage": "self", "operations": ["analyze"], "match": "always"},
        })
        props = self.request("proposals", {"offset": 0, "limit": 10})
        self.assertEqual([item["id"] for item in props["items"]], [pid])
        self.assertNotIn("signals", props)
        self.assertLessEqual(len(props["items"][0]["snippet"]), 200)
        self.assertEqual(self.request("detail", {"id": pid})["body"], long_body)
        self.apply_action({"action": "accept", "id": pid})
        self.assertEqual(self.request("proposals")["items"], [])
        self.assertEqual(tuple((self.root / "Inbox").iterdir()), inbox_before)

    def test_token_replay_expiry_tamper_cross_server_clear_reserved_uuids_and_stale_scope(self) -> None:
        pair = self._pair_payload(self.fx["targets"]["P"], title="Токен-тест")

        # 1. Reserved UUID reuse: preview reserves UUIDs that apply uses, and rejects invalid/missing tokens.
        prev_reserved = self.preview(pair)
        reserved_uuids = {
            val for val in _extract_ids(prev_reserved["_preview"])
            if re.fullmatch(r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}", val)
        }
        self.request("apply", {"payload": pair, "revision": prev_reserved["revision"], "token": "bad"}, expected=409)
        self.request("apply", pair, expected=400)
        self.request("preview", {"payload": {**pair, "approved": True}, "revision": prev_reserved["revision"]}, expected=400)

        # 2. Tampered payload rejected with 409 review_required.
        tampered = {**pair, "skill": {"title": "Подмена", "body": "Другой текст"}}
        res_tamper = self.request(
            "apply",
            {"payload": tampered, "revision": prev_reserved["revision"], "token": prev_reserved["token"]},
            expected=409,
        )
        self.assertEqual(res_tamper["error"], "review_required")

        # 3. Cross-server token rejected with 409 review_required.
        alternate, alt_thread = start_background(self.root)
        self.addCleanup(stop_background, alternate, alt_thread)
        res_alt = self.request(
            "apply",
            {"payload": pair, "revision": prev_reserved["revision"], "token": prev_reserved["token"]},
            expected=409,
            server=alternate,
        )
        self.assertEqual(res_alt["error"], "review_required")

        # 4. Expired token (>300s) rejected with 409 review_required.
        with patch("second_brain.interfaces.web.personalization_web.monotonic", return_value=0):
            expired = self.preview(pair)
        with patch("second_brain.interfaces.web.personalization_web.monotonic", return_value=301):
            res_exp = self.request(
                "apply",
                {"payload": expired["payload"], "revision": expired["revision"], "token": expired["token"]},
                expected=409,
            )
            self.assertEqual(res_exp["error"], "review_required")

        # 5. Token cleared after mutating apply + one-use replay fails with 409 review_required.
        other_preview = self.preview(self._pair_payload(self.fx["targets"]["Q"], title="Другой навык"))
        res_apply = self.request(
            "apply",
            {"payload": prev_reserved["payload"], "revision": prev_reserved["revision"], "token": prev_reserved["token"]},
        )
        applied_ids = {row["id"] for row in res_apply["affected"]}
        if reserved_uuids:
            self.assertTrue(reserved_uuids <= applied_ids, (reserved_uuids, applied_ids))
        self.assertEqual(
            self.request(
                "apply",
                {"payload": prev_reserved["payload"], "revision": prev_reserved["revision"], "token": prev_reserved["token"]},
                expected=409,
            )["error"],
            "review_required",
        )
        self.assertEqual(
            self.request(
                "apply",
                {"payload": other_preview["payload"], "revision": other_preview["revision"], "token": other_preview["token"]},
                expected=409,
            )["error"],
            "review_required",
        )

        # 6. Parent direction change of project P between preview and apply fails with 409 stale_revision.
        sid = next(row["id"] for row in res_apply["affected"] if row["kind"] == "context_skill")
        bid_p = next(row["id"] for row in res_apply["affected"] if row["kind"] == "context_binding")
        prev_scope = self.preview({"action": "pause", "id": bid_p})
        proj_rec = storage.read_record(storage.find_record(self.root, self.fx["ids"]["P"]))
        storage.edit(self.root, self.fx["ids"]["P"], proj_rec["revision"], {"direction": self.fx["ids"]["Home"]})
        res_stale = self.request(
            "apply",
            {"payload": prev_scope["payload"], "revision": prev_scope["revision"], "token": prev_scope["token"]},
            expected=409,
        )
        self.assertEqual(res_stale["error"], "stale_revision")
        # Confirm skill binding still active (no partial mutation) and can be reconciled.
        self.assertEqual(self.request("detail", {"id": sid})["status"], "active")
        self.apply_action({"action": "reconcile", "id": bid_p, "mode": "confirm_scope"})

        # 7. Reserved UUID collision check: if reserved UUID already exists before apply, reject cleanly.
        prev_coll = self.preview(self._pair_payload(self.fx["targets"]["Q"], title="Коллизия"))
        coll_ids = [
            val for val in _extract_ids(prev_coll["_preview"])
            if re.fullmatch(r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}", val)
        ]
        if coll_ids:
            (self.root / "Settings/Workflows/Context/Skills" / f"{coll_ids[0]}.md").write_text("taken", encoding="utf-8")
            coll_res = self.request(
                "apply",
                {"payload": prev_coll["payload"], "revision": prev_coll["revision"], "token": prev_coll["token"]},
                expected=409,
            )
            self.assertIn(coll_res["error"], ("conflict", "damaged", "stale_revision"))

    def test_http_error_status_mapping_and_en_translation(self) -> None:
        # 400 mappings: invalid_fields, invalid_scope, missing, invalid_decisions, invalid_transition, gone, over_budget.
        self.assertEqual(self.request("detail", {"id": "not-a-uuid"}, expected=400)["error"], "invalid_fields")
        self.assertEqual(self.request("detail", {"id": str(uuid.uuid4())}, expected=400)["error"], "missing")
        self.assertEqual(self.request("view", {"target": {"kind": "project", "id": "missing-id"}}, expected=400)["error"], "invalid_scope")

        # EN language mode on first approval: translates transport error, message & warnings ONLY,
        # while keeping owner-authored title/body/condition/group untranslated.
        en_err = self.request("detail", {"id": "not-a-uuid"}, expected=400, language="en")
        self.assertEqual(en_err["error"], "invalid_fields")
        self.assertIsNone(_CYRILLIC_RE.search(en_err.get("message", "")), en_err)

        en_pair = self._pair_payload(
            self.fx["targets"]["Q"],
            title="Проверка релиза на русском",
            body="Сверь все блокеры релиза.",
            condition="Когда смотрим готовность",
            group="группа-релиза",
        )
        en_preview = self.preview(en_pair, language="en")
        self.assertTrue(en_preview["_preview"].get("firstApproval"))
        warn_texts = _warning_texts(en_preview["_preview"].get("warnings", []))
        self.assertTrue(warn_texts, en_preview["_preview"])
        for msg in warn_texts:
            self.assertIsNone(_CYRILLIC_RE.search(msg), f"Untranslated warning in EN mode: {msg}")
        self.assertEqual(en_preview["_preview"]["after"]["records"][0]["title"], "Проверка релиза на русском")
        self.assertEqual(en_preview["_preview"]["after"]["records"][1]["group"], "группа-релиза")

        # Seed skill + binding, test invalid_transition (pause twice) and needs_review (409).
        res = self.apply_action(self._pair_payload(
            self.fx["targets"]["P"],
            title="Готовность релиза проекта",
            body="Проверьте блокеры перед выпуском.",
            condition="Когда оцениваем срок выпуска",
            group="релиз-группа",
        ))
        sid = next(row["id"] for row in res["affected"] if row["kind"] == "context_skill")
        bid = next(row["id"] for row in res["affected"] if row["kind"] == "context_binding")

        self.apply_action({"action": "pause", "id": bid})
        self.assertEqual(self.preview({"action": "pause", "id": bid}, expected=400)["error"], "invalid_transition")
        self.apply_action({"action": "resume", "id": bid})

        # invalid_decisions (400) on resolve when missing vote key.
        cands = self.request("candidates", {"target": self.fx["targets"]["P"], "operation": "analyze", "audience": "owner", "purpose": "owner"})
        bad_resolve = self.request(
            "resolve",
            {"target": self.fx["targets"]["P"], "operation": "analyze", "audience": "owner", "purpose": "owner",
             "revision": cands["revision"], "votes": {}},
            expected=400,
        )
        self.assertEqual(bad_resolve["error"], "invalid_decisions")

        en_applied = self.apply_action(en_pair, language="en")
        en_sid = next(row["id"] for row in en_applied["affected"] if row["kind"] == "context_skill")
        en_bid = next(row["id"] for row in en_applied["affected"] if row["kind"] == "context_binding")

        en_view = self.request("view", {"target": self.fx["targets"]["Q"]}, language="en")
        self.assertEqual(en_view["items"][0]["skillTitle"], "Проверка релиза на русском")
        self.assertEqual(en_view["items"][0]["condition"], "Когда смотрим готовность")
        self.assertEqual(en_view["items"][0]["group"], "группа-релиза")
        en_detail = self.request("detail", {"id": en_sid}, language="en")
        self.assertEqual(en_detail["fields"]["title"], "Проверка релиза на русском")
        self.assertEqual(en_detail["body"], "Сверь все блокеры релиза.")

        en_cands = self.request(
            "candidates",
            {"target": self.fx["targets"]["Q"], "operation": "analyze", "audience": "owner", "purpose": "owner"},
            language="en",
        )
        self.assertEqual(en_cands["candidates"][0]["title"], "Проверка релиза на русском")
        self.assertEqual(en_cands["candidates"][0]["condition"], "Когда смотрим готовность")
        en_res = self.request(
            "resolve",
            {"target": self.fx["targets"]["Q"], "operation": "analyze", "audience": "owner", "purpose": "owner",
             "revision": en_cands["revision"], "votes": {en_bid: "yes"}},
            language="en",
        )
        self.assertEqual(en_res["selected"][0]["body"], "Сверь все блокеры релиза.")

        # Tamper skill on disk -> needs_review (409) when trying save_binding onto it.
        skill_md = self.root / f"Settings/Workflows/Context/Skills/{sid}.md"
        skill_md.write_bytes(skill_md.read_bytes().replace("Проверьте блокеры".encode("utf-8"), "Ручная правка".encode("utf-8")))
        self.assertEqual(
            self.preview(
                {"action": "save_binding", "binding": {"skillId": sid, "target": self.fx["targets"]["Q"], "operations": ["analyze"], "match": "always"}},
                expected=409,
            )["error"],
            "needs_review",
        )
        self.apply_action({"action": "reconcile", "id": sid, "mode": "return_approved"})

        # Fork & forget -> gone (400) when requesting unavailable v1 snapshot.
        self.apply_action({"action": "fork", "id": bid, "skill": {"title": "Форк", "body": "Независимый текст"}})
        self.apply_action({"action": "forget", "id": sid})
        self.assertEqual(self.request("detail", {"id": bid, "version": 1}, expected=400)["error"], "gone")

        # over_budget (400) when > 32 applicable bindings exist on Q.
        for idx in range(33):
            self.apply_action(self._pair_payload(
                self.fx["targets"]["Q"],
                title=f"Лимит {idx}",
                body="Короткое правило.",
                match="always",
                group=f"budget-{idx}",
                order=idx,
            ))
        over = self.request(
            "candidates",
            {"target": self.fx["targets"]["Q"], "operation": "analyze", "audience": "owner", "purpose": "owner"},
            expected=400,
        )
        self.assertEqual(over["error"], "over_budget")

        # disabled (403) when context skills paused via configure.
        self.apply_action({"action": "configure", "enabled": False, "proposals": False})
        dis = self.request(
            "candidates",
            {"target": self.fx["targets"]["P"], "operation": "analyze", "audience": "owner", "purpose": "owner"},
            expected=403,
        )
        self.assertEqual(dis["error"], "disabled")

        # damaged (409) when control.json is corrupted.
        (self.root / "Settings/State/preferences/context/control.json").write_bytes(b"{corrupt")
        self.assertEqual(self.request("view", expected=409)["error"], "damaged")

    def test_proposals_route_returns_409_on_damaged_and_incompatible_cs22(self) -> None:
        self._seed_proposal({
            "action": "save_pair",
            "skill": {"title": "Очередь", "body": "Текст предложения."},
            "binding": {"target": self.fx["targets"]["P"], "coverage": "self", "operations": ["analyze"], "match": "always"},
        })
        ctrl_path = self.root / "Settings/State/preferences/context/control.json"
        orig_ctrl = ctrl_path.read_bytes()

        # Corrupted control.json -> HTTP 409 damaged on /proposals and /view
        ctrl_path.write_bytes(b"{corrupted_json")
        self.assertEqual(self.request("proposals", expected=409)["error"], "damaged")
        self.assertEqual(self.request("view", expected=409)["error"], "damaged")

        # schema_version: 2 in control.json -> HTTP 409 incompatible on /proposals and /view
        ctrl_obj = json.loads(orig_ctrl.decode("utf-8"))
        ctrl_obj["schema_version"] = 2
        ctrl_path.write_text(json.dumps(ctrl_obj), encoding="utf-8")
        self.assertEqual(self.request("proposals", expected=409)["error"], "incompatible")
        self.assertEqual(self.request("view", expected=409)["error"], "incompatible")
        ctrl_path.write_bytes(orig_ctrl)

    def test_packs_endpoint_and_save_pack_preview_apply_roundtrip(self) -> None:
        self.assertEqual(self.request("packs", {"bad": 1}, expected=400)["error"], "invalid_fields")
        self.assertEqual(self.request("packs", {"lang": "de"}, expected=400)["error"], "invalid_fields")
        ru_packs = self.request("packs", {"lang": "ru"})
        en_packs = self.request("packs", {"lang": "en"})
        self.assertEqual((ru_packs["totalPacks"], ru_packs["totalSkills"]), (3, 11))
        self.assertNotEqual(ru_packs["packs"][0]["title"], en_packs["packs"][0]["title"])
        self.assertFalse((self.root / "Settings/Workflows/Context").exists())

        first_three = [
            {
                "skill": {"title": s["title"], "body": s["body"]},
                "binding": {
                    "target": self.fx["targets"]["P"], "coverage": "subtree",
                    "operations": s["operations"], "purpose": "owner", "match": "when",
                    "condition": s["condition"], "group": s["group"],
                },
            }
            for s in en_packs["packs"][0]["skills"]
        ]
        prev = self.preview({"action": "save_pack", "items": first_three}, language="en")
        self.assertTrue(prev["_preview"]["firstApproval"])
        self.assertFalse((self.root / "Settings/Workflows/Context").exists())
        applied = self.request("apply", {"payload": prev["payload"], "revision": prev["revision"], "token": prev["token"]})
        self.assertTrue(applied["changed"])
        self.assertEqual(len(applied["affected"]), 6)

        # Broader rule warning when installing same group onto child project Q with direction-level rule.
        pair_it = self._pair_payload(
            self.fx["targets"]["IT"], title="Direction rule", body="Broader.", group="dev-planning",
        )
        pair_it["binding"]["operations"] = ["*"]
        self.apply_action(pair_it)
        prev_shadow = self.preview({
            "action": "save_pack",
            "items": [{**first_three[0], "binding": {**first_three[0]["binding"], "target": self.fx["targets"]["Q"]}}],
        }, language="en")
        self.assertTrue(any("broader" in m.lower() for m in _warning_texts(prev_shadow["_preview"].get("warnings", []))))


if __name__ == "__main__":
    unittest.main()
