"""People groups, org structure commands, and the explicitly selected owner context of a vault."""

from __future__ import annotations

from pathlib import Path
from argparse import ArgumentParser, Namespace, _SubParsersAction
from typing import Any

import argparse
import json

from ...core import api as core
from ...people import api as people_api


def _parse_contacts_arg(raw: str | None) -> str | list[str] | dict[str, str] | None:
    if raw is None:
        return None
    text = raw.strip()
    if text.startswith(("{", "[")):
        try:
            parsed = json.loads(text)
            if isinstance(parsed, (list, dict)):
                return parsed
            raise ValueError
        except ValueError as exc:
            raise ValueError("Некорректный JSON для --contacts.") from exc
    return text


def add_commands(commands: _SubParsersAction[ArgumentParser]) -> None:
    person = commands.add_parser("person-create", help="создать карточку человека")
    person.add_argument("name", help="имя человека")
    person.add_argument("--request-id", required=True, help="устойчивый ключ одного запроса на создание")
    person.add_argument("--placement", choices=people_api.PLACEMENTS, default="root", help="root (People/) или directory (People/Directory/)")
    person.add_argument("--role", help="должность")
    person.add_argument("--focus", help="краткая зона ответственности")
    person.add_argument("--contacts", help="контакты (строка или JSON-список/словарь)")
    person.add_argument("--status", choices=core.PERSON_STATUSES, help="статус человека (active/inactive)")
    person.add_argument("--manager", metavar="ID", help="ID прямого руководителя")
    person.add_argument("--alias", action="append", dest="aliases", help="дополнительное имя (можно повторять)")
    person.add_argument("--external-id", dest="external_id", help="внешний идентификатор")

    team = commands.add_parser("team-create", help="создать группу или подразделение")
    team.add_argument("name", help="название группы или подразделения")
    team.add_argument("--request-id", required=True, help="устойчивый ключ одного запроса на создание")
    team.add_argument("--group-kind", dest="group_kind", choices=core.GROUP_KINDS, help="тип узла оргструктуры")
    team.add_argument("--summary", help="зона ответственности подразделения (1–3 строки)")
    team.add_argument("--parent", metavar="ID", help="ID родительского подразделения")
    team.add_argument("--lead", action="append", dest="leads", metavar="ID", help="ID руководителя подразделения (можно повторять)")
    team.add_argument("--status", choices=core.TEAM_STATUSES, help="статус подразделения (active/archived)")
    team.add_argument("--alias", action="append", dest="aliases", help="алиас подразделения (можно повторять)")
    team.add_argument("--external-id", dest="external_id", help="внешний идентификатор")

    listing = commands.add_parser("team-list", help="найти группы по названию или участнику")
    listing.add_argument("--match", default="", help="часть названия группы")
    listing.add_argument("--person", metavar="ID", help="группы выбранного человека")
    show = commands.add_parser("team-show", help="прочитать карточку группы и страницу её участников")
    rename = commands.add_parser("team-rename", help="изменить название группы")
    rename.add_argument("id")
    rename.add_argument("name", help="новое название")
    member = commands.add_parser("team-member", help="добавить участника группы или исключить из группы")
    member.add_argument("id", help="ID группы")
    member.add_argument("person", help="ID человека")
    action = member.add_mutually_exclusive_group(required=True)
    action.add_argument("--add", dest="present", action="store_true")
    action.add_argument("--remove", dest="present", action="store_false")
    for parser in (rename, member):
        parser.add_argument("--revision", required=True, help="прочитанная ревизия группы")
    show.add_argument("id", help="ID группы")

    team_update = commands.add_parser("team-update", help="обновить оргполя подразделения (родитель, руководители, тип, описание, статус)")
    team_update.add_argument("id", help="ID подразделения")
    team_update.add_argument("--revision", required=True, help="прочитанная ревизия подразделения")
    team_update.add_argument("--name", default=argparse.SUPPRESS, help="новое название")
    p_grp = team_update.add_mutually_exclusive_group()
    p_grp.add_argument("--parent", metavar="ID", default=argparse.SUPPRESS, help="ID родительского подразделения")
    p_grp.add_argument("--clear-parent", dest="parent", action="store_const", const=None, default=argparse.SUPPRESS)
    l_grp = team_update.add_mutually_exclusive_group()
    l_grp.add_argument("--lead", action="append", dest="leads", metavar="ID", default=argparse.SUPPRESS, help="ID руководителя (можно повторять)")
    l_grp.add_argument("--clear-leads", dest="leads", action="store_const", const=[], default=argparse.SUPPRESS)
    team_update.add_argument("--group-kind", dest="group_kind", choices=core.GROUP_KINDS, default=argparse.SUPPRESS)
    s_grp = team_update.add_mutually_exclusive_group()
    s_grp.add_argument("--summary", default=argparse.SUPPRESS, help="описание подразделения (1–3 строки)")
    s_grp.add_argument("--clear-summary", dest="summary", action="store_const", const=None, default=argparse.SUPPRESS)
    team_update.add_argument("--status", choices=core.TEAM_STATUSES, default=argparse.SUPPRESS)
    team_update.add_argument("--alias", action="append", dest="aliases", default=argparse.SUPPRESS)
    team_update.add_argument("--external-id", dest="external_id", default=argparse.SUPPRESS)

    person_update = commands.add_parser("person-update", help="обновить общие поля профиля человека (роль, фокус, контакты, руководитель, статус)")
    person_update.add_argument("id", help="ID человека")
    person_update.add_argument("--revision", required=True, help="прочитанная ревизия карточки человека")
    person_update.add_argument("--name", default=argparse.SUPPRESS, help="новое имя")
    r_grp = person_update.add_mutually_exclusive_group()
    r_grp.add_argument("--role", default=argparse.SUPPRESS, help="должность")
    r_grp.add_argument("--clear-role", dest="role", action="store_const", const=None, default=argparse.SUPPRESS)
    f_grp = person_update.add_mutually_exclusive_group()
    f_grp.add_argument("--focus", default=argparse.SUPPRESS, help="зона ответственности")
    f_grp.add_argument("--clear-focus", dest="focus", action="store_const", const=None, default=argparse.SUPPRESS)
    c_grp = person_update.add_mutually_exclusive_group()
    c_grp.add_argument("--contacts", default=argparse.SUPPRESS, help="контакты (строка или JSON)")
    c_grp.add_argument("--clear-contacts", dest="contacts", action="store_const", const=None, default=argparse.SUPPRESS)
    m_grp = person_update.add_mutually_exclusive_group()
    m_grp.add_argument("--manager", metavar="ID", default=argparse.SUPPRESS, help="ID прямого руководителя")
    m_grp.add_argument("--clear-manager", dest="manager", action="store_const", const=None, default=argparse.SUPPRESS)
    person_update.add_argument("--status", choices=core.PERSON_STATUSES, default=argparse.SUPPRESS)
    person_update.add_argument("--alias", action="append", dest="aliases", default=argparse.SUPPRESS)
    person_update.add_argument("--external-id", dest="external_id", default=argparse.SUPPRESS)

    org_tree_cmd = commands.add_parser("org-tree", help="показать дерево подразделений и счётчики людей")
    org_tree_cmd.add_argument("--root-id", dest="root_id", metavar="ID", help="ID корневого подразделения")
    org_tree_cmd.add_argument("--depth", type=int, default=3, help="глубина дерева (1..12, по умолчанию 3)")
    org_tree_cmd.add_argument("--include-members", dest="include_members", action="store_true")
    org_tree_cmd.add_argument("--include-inactive", dest="include_inactive", action="store_true")

    org_chain_cmd = commands.add_parser("org-chain", help="показать цепочку эскалации вверх и подчинённых вниз")
    org_chain_cmd.add_argument("id", help="ID человека или подразделения")
    org_chain_cmd.add_argument("--include-peers", dest="include_peers", action="store_true")

    org_sync_cmd = commands.add_parser("org-sync", help="пакетный двухфазный синк оргструктуры из JSON (dry-run по умолчанию)")
    org_sync_cmd.add_argument("--payload-path", dest="payload_path", help="путь к JSON-файлу (если не задан — читается stdin)")
    org_sync_cmd.add_argument("--mode", choices=("upsert", "full"), default=None, help="upsert (ветка) или full (вся компания)")
    org_sync_cmd.add_argument("--default-placement", dest="default_placement", choices=people_api.PLACEMENTS, default=None)
    org_sync_cmd.add_argument("--source-path", dest="source_path", help="путь исходного файла для истории")
    org_sync_cmd.add_argument("--apply", dest="plan_hash", metavar="PLAN_HASH", help="применить план по planHash из предпросмотра")

    context = commands.add_parser("owner-context", help="прочитать или изменить выбор владельца и своей команды")
    for field, label in (("owner", "владельца"), ("team", "своей команды")):
        selection = context.add_mutually_exclusive_group()
        selection.add_argument("--" + field, metavar="ID", default=argparse.SUPPRESS, help="выбрать карточку " + label)
        selection.add_argument("--clear-" + field, dest=field, action="store_const", const=None,
                               default=argparse.SUPPRESS, help="снять выбор " + label)
    context.add_argument("--revision", help="прочитанная ревизия настроек для записи")
    for parser in (listing, show, context):
        parser.add_argument("--limit", type=core.result_limit, default=10, help="число записей на странице при чтении")
        parser.add_argument("--offset", type=core.offset, default=0, help="сколько записей пропустить при чтении")
    for parser in (person, team, listing, show, rename, member, team_update, person_update, org_tree_cmd, org_chain_cmd, org_sync_cmd, context):
        parser.set_defaults(teams=True)


def run(root: Path, args: Namespace) -> dict[str, Any]:
    import sys

    service = people_api.Teams(root)
    if args.command == "org-sync":
        units_in = None
        people_in = None
        mode = args.mode
        default_placement = args.default_placement
        source_path = args.source_path
        if args.payload_path is None:
            loaded = json.load(sys.stdin)
            if not isinstance(loaded, dict):
                raise ValueError("Ожидался объект JSON на stdin.")
            units_in = loaded.get("units")
            people_in = loaded.get("people")
            mode = mode or loaded.get("mode")
            default_placement = default_placement or loaded.get("default_placement")
            source_path = source_path or loaded.get("source_path")
        return people_api.org_sync(
            root,
            units=units_in,
            people_items=people_in,
            payload_path=args.payload_path,
            mode=mode,
            default_placement=default_placement,
            source_path=source_path,
            dry_run=args.plan_hash is None,
            plan_hash=args.plan_hash,
        )
    if args.command == "org-tree":
        return people_api.org_tree(
            root,
            root_id=args.root_id,
            depth=args.depth,
            include_members=bool(args.include_members),
            include_inactive=bool(args.include_inactive),
        )
    if args.command == "org-chain":
        return people_api.org_chain(root, args.id, include_peers=bool(args.include_peers))
    if args.command == "team-update":
        ns = vars(args)
        changes = {
            key: ns[key]
            for key in ("parent", "leads", "group_kind", "summary", "status", "aliases", "external_id", "name")
            if key in ns
        }
        result = service.update(args.id, args.revision, **changes)
        return core.named_card({k: result[k] for k in ("id", "name", "path", "groupKind", "status", "summary", "parent", "leads", "revision", "total") if k in result})
    if args.command == "person-update":
        ns = vars(args)
        changes = {
            key: (_parse_contacts_arg(ns[key]) if key == "contacts" else ns[key])
            for key in ("role", "focus", "contacts", "manager", "status", "aliases", "external_id", "name")
            if key in ns
        }
        result = people_api.People(root).update(args.id, args.revision, **changes)
        return core.named_card({k: result[k] for k in ("id", "name", "path", "placement", "status", "role", "focus", "contacts", "manager", "revision") if k in result})
    if args.command == "team-list":
        if args.person is not None:
            page = service.for_person(args.person, match=args.match, limit=args.limit, offset=args.offset)
        else:
            page = service.list(match=args.match, limit=args.limit, offset=args.offset)
        return {**page, "items": [core.named_card(team) for team in page["items"]]}
    if args.command == "team-show":
        team = service.show(args.id, limit=args.limit, offset=args.offset)
        return {**core.named_card(team), "members": [core.named_card(member) for member in team["members"]]}
    if args.command == "owner-context":
        changes = {key: vars(args)[key] for key in ("owner", "team") if key in vars(args)}
        if changes:
            if args.revision is None:
                raise ValueError("Для изменения укажите --revision из owner-context.")
            result = service.set_context(revision=args.revision, **changes)
            receipt = {key: result[key] for key in ("owner", "team", "ownerLine", "teamLine", "path", "revision", "total")}
            return core.owner_context(receipt)
        if args.revision is not None:
            raise ValueError("С --revision укажите выбор владельца, команды или снятие выбора.")
        return core.owner_context(people_api.owner_context(root, limit=args.limit, offset=args.offset))
    if args.command == "person-create":
        result = service.create_person(
            args.name,
            request_id=args.request_id,
            placement=args.placement,
            role=args.role,
            focus=args.focus,
            contacts=_parse_contacts_arg(args.contacts),
            status=args.status,
            external_id=args.external_id,
            aliases=args.aliases,
            manager=args.manager,
        )
    elif args.command == "team-create":
        result = service.create(
            args.name,
            request_id=args.request_id,
            group_kind=args.group_kind,
            summary=args.summary,
            parent=args.parent,
            leads=args.leads,
            status=args.status,
            aliases=args.aliases,
            external_id=args.external_id,
        )
    elif args.command == "team-rename":
        result = service.rename(args.id, args.name, args.revision)
    else:
        result = service.member(args.id, args.person, present=args.present, revision=args.revision)
    return core.named_card({key: result[key] for key in ("id", "name", "path", "placement", "status", "groupKind", "revision", "total") if key in result})
