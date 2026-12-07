"""HTTP adapters for teams, people, and org chart endpoints."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any, cast

from . import org_graph
from .people import People
from .teams import Teams

_READ_PATHS = frozenset({
    "/api/teams",
    "/api/team",
    "/api/person/teams",
    "/api/people/context",
    "/api/org/tree",
    "/api/org/chain",
})

_WRITE_PATHS = frozenset({
    "/api/people/create",
    "/api/teams/create",
    "/api/teams/rename",
    "/api/teams/member",
    "/api/teams/update",
    "/api/people/update",
    "/api/people/context",
})


def team_read_request(root: Path, path: str, data: Mapping[str, Any]) -> dict[str, Any]:
    service = Teams(root)
    if path == "/api/org/tree":
        depth = int(data.get("depth", 5))
        return org_graph.org_tree(
            root,
            root_id=data.get("rootId") or None,
            depth=depth,
            include_members=data.get("includeMembers") in ("1", "true"),
            include_inactive=data.get("includeInactive") in ("1", "true"),
        )
    if path == "/api/org/chain":
        return org_graph.org_chain(
            root,
            data.get("id", ""),
            include_peers=data.get("includePeers") in ("1", "true"),
        )
    limit = int(data.get("limit", 20))
    offset = int(data.get("offset", 0))
    if path == "/api/teams":
        return cast("dict[str, Any]", service.list(match=data.get("match", ""), limit=limit, offset=offset))
    if path == "/api/team":
        return cast("dict[str, Any]", service.show(data.get("id"), limit=limit, offset=offset))
    if path == "/api/person/teams":
        return cast("dict[str, Any]", service.for_person(data.get("id"), match=data.get("match", ""), limit=limit, offset=offset))
    return org_graph.owner_context(root, limit=limit, offset=offset)


def team_write_request(root: Path, path: str, data: Mapping[str, Any]) -> tuple[int, dict[str, Any]]:
    service = Teams(root)
    status = 200
    if path == "/api/people/create":
        allowed = {"name", "requestId", "placement", "role", "focus", "contacts", "status", "manager", "aliases", "externalId"}
        if not {"name", "requestId"}.issubset(data.keys()) or data.keys() - allowed:
            raise ValueError("Для создания укажите имя и ключ запроса.")
        result = service.create_person(
            data["name"],
            request_id=data["requestId"],
            placement=data.get("placement", "root"),
            role=data.get("role"),
            focus=data.get("focus"),
            contacts=data.get("contacts"),
            status=data.get("status"),
            external_id=data.get("externalId"),
            aliases=data.get("aliases"),
            manager=data.get("manager"),
        )
        status = 201
    elif path == "/api/teams/create":
        allowed = {"name", "requestId", "groupKind", "summary", "parent", "leads", "status", "aliases", "externalId"}
        if not {"name", "requestId"}.issubset(data.keys()) or data.keys() - allowed:
            raise ValueError("Для создания укажите имя и ключ запроса.")
        result = service.create(
            data["name"],
            request_id=data["requestId"],
            group_kind=data.get("groupKind"),
            summary=data.get("summary"),
            parent=data.get("parent"),
            leads=data.get("leads"),
            status=data.get("status"),
            aliases=data.get("aliases"),
            external_id=data.get("externalId"),
        )
        status = 201
    elif path == "/api/teams/rename":
        if data.keys() != {"id", "name", "revision"}:
            raise ValueError("Для переименования укажите команду, название и прочитанную версию.")
        result = service.rename(data["id"], data["name"], data["revision"])
    elif path == "/api/teams/member":
        if data.keys() != {"id", "person", "present", "revision"} or type(data["present"]) is not bool:
            raise ValueError("Укажите команду, участника, действие и прочитанную версию.")
        result = service.member(data["id"], data["person"], present=data["present"], revision=data["revision"])
    elif path == "/api/teams/update":
        if "id" not in data or "revision" not in data:
            raise ValueError("Укажите ID подразделения и прочитанную версию.")
        key_map = {
            "parent": "parent", "leads": "leads", "groupKind": "group_kind", "group_kind": "group_kind",
            "summary": "summary", "status": "status", "aliases": "aliases",
            "externalId": "external_id", "external_id": "external_id", "name": "name",
        }
        if data.keys() - {"id", "revision", *key_map}:
            raise ValueError("В запросе обновления подразделения есть неподдерживаемые поля.")
        changes = {key_map[k]: data[k] for k in data if k in key_map}
        result = service.update(data["id"], data["revision"], **changes)
    elif path == "/api/people/update":
        if "id" not in data or "revision" not in data:
            raise ValueError("Укажите ID человека и прочитанную версию.")
        key_map = {
            "role": "role", "focus": "focus", "contacts": "contacts", "manager": "manager",
            "status": "status", "aliases": "aliases", "externalId": "external_id",
            "external_id": "external_id", "name": "name",
        }
        if data.keys() - {"id", "revision", *key_map}:
            raise ValueError("В запросе обновления карточки человека есть неподдерживаемые поля.")
        changes = {key_map[k]: data[k] for k in data if k in key_map}
        result = People(root).update(data["id"], data["revision"], **changes)
    else:
        if "revision" not in data or not ({"owner", "team"} & data.keys()) or data.keys() - {"revision", "owner", "team"}:
            raise ValueError("Укажите прочитанную версию профиля и выбор человека или команды.")
        result = service.set_context(**data)
    return status, cast("dict[str, Any]", result)


def team_request(root: Path, path: str, data: Mapping[str, Any], *, post: bool) -> tuple[int, dict[str, Any]] | None:
    if path not in (_WRITE_PATHS if post else _READ_PATHS):
        return None
    if post:
        return team_write_request(root, path, data)
    return 200, team_read_request(root, path, data)
