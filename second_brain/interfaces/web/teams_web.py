"""HTTP adapters for teams, people, and org chart endpoints."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from ..projections import (
    PERSON_EDIT_FIELDS,
    PERSON_EDIT_WEB_FIELDS,
    TEAM_EDIT_FIELDS,
    TEAM_EDIT_WEB_FIELDS,
)
from .http_params import parse_bool_query, parse_int_param, validate_keys
from ...people.api import People, Teams, org_chain, org_tree, owner_context

_PERSON_CREATE_ALLOWED = frozenset({"name", "requestId", "placement", *PERSON_EDIT_WEB_FIELDS})
_TEAM_CREATE_ALLOWED = frozenset({"name", "requestId", *TEAM_EDIT_WEB_FIELDS})
_PERSON_UPDATE_MAP: dict[str, str] = {**PERSON_EDIT_WEB_FIELDS, **{k: k for k in PERSON_EDIT_FIELDS}}
_TEAM_UPDATE_MAP: dict[str, str] = {**TEAM_EDIT_WEB_FIELDS, **{k: k for k in TEAM_EDIT_FIELDS}}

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
        depth = parse_int_param(data, "depth", 5)
        return org_tree(
            root,
            root_id=data.get("rootId") or None,
            depth=depth,
            include_members=parse_bool_query(data, "includeMembers"),
            include_inactive=parse_bool_query(data, "includeInactive"),
        )
    if path == "/api/org/chain":
        return org_chain(
            root,
            data.get("id", ""),
            include_peers=parse_bool_query(data, "includePeers"),
        )
    limit = parse_int_param(data, "limit", 20)
    offset = parse_int_param(data, "offset", 0)
    if path == "/api/teams":
        return service.list(match=data.get("match", ""), limit=limit, offset=offset)
    if path == "/api/team":
        return service.show(data.get("id", ""), limit=limit, offset=offset)
    if path == "/api/person/teams":
        return service.for_person(data.get("id", ""), match=data.get("match", ""), limit=limit, offset=offset)
    return owner_context(root, limit=limit, offset=offset)


def team_write_request(root: Path, path: str, data: Mapping[str, Any]) -> tuple[int, dict[str, Any]]:
    service = Teams(root)
    status = 200
    if path == "/api/people/create":
        validate_keys(
            data,
            required=("name", "requestId"),
            allowed=_PERSON_CREATE_ALLOWED,
            message="Для создания укажите имя и ключ запроса.",
        )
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
        validate_keys(
            data,
            required=("name", "requestId"),
            allowed=_TEAM_CREATE_ALLOWED,
            message="Для создания укажите имя и ключ запроса.",
        )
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
        validate_keys(
            data,
            required=("id", "name", "revision"),
            message="Для переименования укажите команду, название и прочитанную версию.",
        )
        result = service.rename(data["id"], data["name"], data["revision"])
    elif path == "/api/teams/member":
        validate_keys(
            data,
            required=("id", "person", "present", "revision"),
            message="Укажите команду, участника, действие и прочитанную версию.",
        )
        if type(data["present"]) is not bool:
            raise ValueError("Укажите команду, участника, действие и прочитанную версию.")
        result = service.member(data["id"], data["person"], present=data["present"], revision=data["revision"])
    elif path == "/api/teams/update":
        if "id" not in data or "revision" not in data:
            raise ValueError("Укажите ID подразделения и прочитанную версию.")
        validate_keys(
            data,
            required=("id", "revision"),
            optional=_TEAM_UPDATE_MAP,
            message="В запросе обновления подразделения есть неподдерживаемые поля.",
        )
        changes = {_TEAM_UPDATE_MAP[k]: data[k] for k in data if k in _TEAM_UPDATE_MAP}
        result = service.update(data["id"], data["revision"], **changes)
    elif path == "/api/people/update":
        if "id" not in data or "revision" not in data:
            raise ValueError("Укажите ID человека и прочитанную версию.")
        validate_keys(
            data,
            required=("id", "revision"),
            optional=_PERSON_UPDATE_MAP,
            message="В запросе обновления карточки человека есть неподдерживаемые поля.",
        )
        changes = {_PERSON_UPDATE_MAP[k]: data[k] for k in data if k in _PERSON_UPDATE_MAP}
        result = People(root).update(data["id"], data["revision"], **changes)
    else:
        validate_keys(
            data,
            required=("revision",),
            optional=("owner", "team"),
            message="Укажите прочитанную версию профиля и выбор человека или команды.",
        )
        if not ({"owner", "team"} & data.keys()):
            raise ValueError("Укажите прочитанную версию профиля и выбор человека или команды.")
        result = service.set_context(**data)
    return status, result


def team_request(root: Path, path: str, data: Mapping[str, Any], *, post: bool) -> tuple[int, dict[str, Any]] | None:
    if path not in (_WRITE_PATHS if post else _READ_PATHS):
        return None
    if post:
        return team_write_request(root, path, data)
    return 200, team_read_request(root, path, data)
