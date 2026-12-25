"""Synthetic 3-direction fixture (IT projects, personal life, perfumery) for Glossary v2 tests."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from second_brain.core import storage
from second_brain.vault import api as vault_api

FIXED_NOW = "2026-06-15T10:00:00Z"


def build_glossary_vault(root: Path) -> dict[str, Any]:
    """Build a clean 3-direction synthetic vault with zero glossary files on disk."""
    vault_root = storage.initialize(Path(root)).resolve()
    it_id = str(storage.read_record(storage.create(vault_root, "direction", "ИТ-проекты", "Разработка и эксплуатация сервисов.", request_id="gl-dir-it"))["id"])
    home_id = str(storage.read_record(storage.create(vault_root, "direction", "Личное", "Личные планы, здоровье и поездки.", request_id="gl-dir-home"))["id"])
    perf_id = str(storage.read_record(storage.create(vault_root, "direction", "Парфюмерия", "Пробы компонентов и формулы ароматов.", request_id="gl-dir-perf"))["id"])

    p_id = str(storage.read_record(storage.create(vault_root, "project", "Мобильное приложение", "Релиз мобильного клиента.", direction=it_id, request_id="gl-proj-p"))["id"])
    q_id = str(storage.read_record(storage.create(vault_root, "project", "Витрина заказов", "Запуск витрины заказов.", direction=it_id, request_id="gl-proj-q"))["id"])
    trip_id = str(storage.read_record(storage.create(vault_root, "project", "Выходные у озера", "Семейная поездка.", direction=home_id, request_id="gl-proj-trip"))["id"])
    wood_id = str(storage.read_record(storage.create(vault_root, "project", "Древесная серия", "Подбор древесных аккордов.", direction=perf_id, request_id="gl-proj-wood"))["id"])

    return {
        "root": vault_root,
        "ids": {"IT": it_id, "Home": home_id, "Perf": perf_id, "P": p_id, "Q": q_id, "Trip": trip_id, "Wood": wood_id},
    }


def seed_glossary_samples(root: Path, ids: dict[str, str], *, now: str = FIXED_NOW) -> dict[str, str]:
    """Seed representative 3-direction active terms, homonyms, and a proposed candidate."""
    created: dict[str, str] = {}

    def _save(key: str, payload: dict[str, Any]) -> None:
        rev = vault_api.glossary_owner_view(root, now=now)["revision"]
        res = vault_api.glossary_owner_apply(root, {"action": "save", **payload}, rev, now=now)
        created[key] = str(res["id"])

    _save("release_gate", {
        "term": "Release Gate",
        "aliases": ["релиз гейт", "гейт релиза", "РГ"],
        "definition": "Контрольная точка готовности перед выкладкой в прод.",
        "outputForm": "Release Gate",
        "sources": ["Notes/Decisions/ADR-005.md"],
        "scope": "vault",
    })
    _save("tt_home", {
        "term": "ТТ",
        "aliases": ["трекер тренировок"],
        "definition": "Домашний дневник пробежек и пульса.",
        "scope": "direction",
        "scopeId": ids["Home"],
    })
    _save("tt_it", {
        "term": "ТТ",
        "aliases": ["тайм трекер"],
        "definition": "Внутренний учёт инженерного времени.",
        "scope": "direction",
        "scopeId": ids["IT"],
    })
    _save("tt_proj_p", {
        "term": "ТТ",
        "aliases": ["тест трек"],
        "definition": "Стенд прогона мобильного релиза.",
        "scope": "project",
        "scopeId": ids["P"],
    })
    _save("iso_e", {
        "term": "Изо Е Супер",
        "aliases": ["Iso E", "изо е", "IES"],
        "definition": "Синтетический древесно-амбровый компонент.",
        "outputForm": "Iso E Super",
        "scope": "direction",
        "scopeId": ids["Perf"],
    })

    prev = vault_api.glossary_preview(root, {
        "audience": "owner",
        "change": {
            "action": "save_term",
            "term": "Канарейка",
            "aliases": ["канареечный выкат"],
            "definition": "",
            "question": "Имеете в виду процентный релиз или отдельный стенд?",
            "scope": "direction",
            "scopeId": ids["IT"],
        },
    }, now=now)
    prop = vault_api.glossary_propose(root, {
        "audience": "owner",
        "revision": prev["revision"],
        "requestId": "11111111-1111-4111-8111-111111111111",
        "change": prev["change"],
    }, now=now)
    created["canary_proposed"] = str(prop["id"])
    return created


def seed_200_terms(root: Path, ids: dict[str, str], *, now: str = FIXED_NOW) -> list[str]:
    """Seed 200 terms (65 active, 100 proposed, 35 archived) for performance benchmarking."""
    from second_brain.personalization import glossary_repo as g_repo
    from second_brain.personalization.glossary_model import GLOSSARY_SCHEMA_VERSION, scope_fingerprint
    from second_brain.core import storage as core_storage
    import uuid

    vault_root = Path(root).resolve()
    with core_storage.write_lock(vault_root):
        book = g_repo.load_glossary(vault_root, now=now, require_scopes=False, use_lock=False)
        active_terms: list[str] = []
        scopes = [("vault", None), ("direction", ids["IT"]), ("direction", ids["Home"]), ("direction", ids["Perf"]), ("project", ids["P"])]
        for idx in range(200):
            tid = str(uuid.uuid4())
            scope, scope_id = scopes[idx % len(scopes)]
            term = f"Синтетический термин {idx:03d}"
            alias = f"синоним_{idx:03d}"
            if idx < 65:
                status, origin, approved_at, approved_via, question = "active", "owner_entry", now, "owner_web", None
                active_terms.append(alias)
            elif idx < 165:
                status, origin, approved_at, approved_via, question = "proposed", "agent_proposal", None, None, f"Уточнить термин {idx:03d}?"
            else:
                status, origin, approved_at, approved_via, question = "archived", "owner_entry", now, "owner_web", None
            card = {
                "term": term, "aliases": [alias], "definition": f"Справочное описание термина {idx:03d}.",
                "outputForm": term, "question": question, "sources": [], "scope": scope, "scopeId": scope_id,
            }
            item = {
                "schema_version": GLOSSARY_SCHEMA_VERSION, "id": tid, "status": status, "origin": origin,
                "createdAt": now, "updatedAt": now, "approvedAt": approved_at, "approvedVia": approved_via,
                "digest": "", "approvedDigest": None, "scopeFingerprint": scope_fingerprint(scope, scope_id),
                "events": [{"type": "created" if status != "proposed" else "proposed", "at": now, "via": "owner_web"}],
            }
            book.stage_card(tid, card, item)
            if status == "archived":
                book.items[tid]["approvedDigest"] = book.items[tid]["digest"]
                book.stage_state(tid, book.items[tid], scope, scope_id)
        book.publish()
    return active_terms
