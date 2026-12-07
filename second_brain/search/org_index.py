"""Org-entity table and team FTS suffix maintenance for the search index."""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from ..core.text_utils import normalize


def upsert_org_entity(db: sqlite3.Connection, relative: str, record: dict[str, Any]) -> None:
    """Insert or replace one person/team entry in the SQLite org_entities table."""
    kind = record["type"]
    if kind == "person" and not record.get("_skipped"):
        contacts_json = (
            json.dumps(record["contacts"], ensure_ascii=False)
            if record.get("contacts") is not None
            else None
        )
        db.execute(
            """INSERT OR REPLACE INTO org_entities(
                   path, entity_type, id, title, aliases, role, focus, contacts,
                   status, placement, group_kind, summary, external_id,
                   parent_id, manager_id, lead_ids, member_ids
               ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                relative, "person", record["id"], record["title"],
                json.dumps(record.get("aliases") or [], ensure_ascii=False),
                record.get("role"), record.get("focus"), contacts_json,
                record.get("status") or "active", record.get("_placement") or "root",
                None, None, record.get("external_id"),
                None, record.get("_manager_id"), "[]", "[]",
            ),
        )
    elif kind == "team":
        meta = record.get("_org_meta") or {}
        db.execute(
            """INSERT OR REPLACE INTO org_entities(
                   path, entity_type, id, title, aliases, role, focus, contacts,
                   status, placement, group_kind, summary, external_id,
                   parent_id, manager_id, lead_ids, member_ids
               ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                relative, "team", record["id"], record["title"],
                json.dumps(record.get("aliases") or [], ensure_ascii=False),
                None, None, None,
                record.get("status") or "active", None,
                record.get("group_kind"), meta.get("summary"), record.get("external_id"),
                meta.get("parentId"), None,
                json.dumps(meta.get("leadIds") or [], ensure_ascii=False),
                json.dumps(meta.get("memberIds") or [], ensure_ascii=False),
            ),
        )


def refresh_team_fts_suffixes(db: sqlite3.Connection) -> None:
    """Keep team title FTS terms_suffix enriched with ancestor names, leads, and members."""
    people_names: dict[str, str] = {}
    team_rows: dict[str, dict[str, Any]] = {}
    for row in db.execute(
        "SELECT entity_type, id, title, parent_id, lead_ids, member_ids FROM org_entities"
    ):
        if row["entity_type"] == "person":
            people_names[row["id"]] = row["title"]
        elif row["entity_type"] == "team":
            team_rows[row["id"]] = {
                "title": row["title"],
                "parent_id": row["parent_id"],
                "lead_ids": json.loads(row["lead_ids"]) if row["lead_ids"] else [],
                "member_ids": json.loads(row["member_ids"]) if row["member_ids"] else [],
            }
    if not team_rows:
        return
    for row in db.execute(
        """SELECT l.key AS rowid, d.id AS team_id, l.terms_suffix
           FROM lines l JOIN documents d ON d.key=l.document
           WHERE d.type='team' AND l.kind='title'"""
    ).fetchall():
        tid = row["team_id"]
        unit = team_rows.get(tid)
        if unit is None:
            continue
        parts: list[str] = []
        seen = {tid}
        cur = unit["parent_id"]
        while cur and cur not in seen and cur in team_rows:
            seen.add(cur)
            parts.append(team_rows[cur]["title"])
            cur = team_rows[cur]["parent_id"]
        for pid in (*unit["lead_ids"], *unit["member_ids"]):
            pname = people_names.get(pid)
            if pname:
                parts.append(pname)
        desired = (" " + normalize(" ".join(parts))) if parts else ""
        if desired == row["terms_suffix"]:
            continue
        rowid = row["rowid"]
        db.execute(
            """INSERT INTO fragments(fragments,rowid,title_terms,alias_terms,heading_terms,body_terms)
               SELECT 'delete',rowid,title_terms,alias_terms,heading_terms,body_terms FROM fragment_terms
               WHERE rowid=?""",
            (rowid,),
        )
        db.execute("UPDATE lines SET terms_suffix=? WHERE key=?", (desired, rowid))
        db.execute(
            """INSERT INTO fragments(rowid,title_terms,alias_terms,heading_terms,body_terms)
               SELECT rowid,title_terms,alias_terms,heading_terms,body_terms FROM fragment_terms
               WHERE rowid=?""",
            (rowid,),
        )
