"""Compact MCP payload transformers to reduce response size and avoid tool-output spilling."""

from __future__ import annotations

import re

from .core.text_utils import normalize, word_stems


SEARCH_SNIPPET_LEN = 300
DEFAULT_TEXT_LEN = 320


def clip_text(value, max_len=DEFAULT_TEXT_LEN):
    """Clip plain prose string to max_len characters with an ellipsis when truncated."""
    if not isinstance(value, str) or len(value) <= max_len:
        return value
    cut = value[: max_len - 1].rstrip(" ,;:-")
    return cut + "…"


def clip_search_snippet(text, query="", max_len=SEARCH_SNIPPET_LEN):
    """Clip a search hit line to max_len chars, centered around the earliest matching query term."""
    if not isinstance(text, str) or len(text) <= max_len:
        return text
    terms = [t for t in word_stems(query or "") if len(t) >= 2]
    folded = normalize(text)
    pos = -1
    if terms:
        best = None
        for term in terms:
            idx = folded.find(term)
            if idx != -1 and (best is None or idx < best):
                best = idx
        if best is not None:
            pos = best
    if pos <= 0 or pos < max_len - 80:
        cut = text[: max_len - 1].rstrip(" ,;:-")
        return cut + "…"
    # Center window around pos with ~60 chars of leading context
    budget = max_len - 2  # room for leading/trailing ellipses
    start = max(0, pos - 60)
    end = start + budget
    if end >= len(text):
        end = len(text)
        start = max(0, end - budget)
    # Snap start slightly forward to a whitespace boundary if close
    if start > 0:
        space = text.find(" ", start, min(len(text), start + 24))
        if space != -1 and space < pos:
            start = space + 1
    snippet = text[start:end].strip()
    if start > 0:
        snippet = "…" + snippet
    if end < len(text):
        snippet = snippet.rstrip(" ,;:-") + "…"
    return snippet


def compact_search_hits(hits, query="", *, max_len=SEARCH_SNIPPET_LEN):
    """Return search hit dicts with clipped query-centered snippets."""
    out = []
    for hit in hits:
        item = dict(hit)
        if "title" in item:
            item["title"] = clip_text(item["title"], 160)
        if "text" in item:
            item["text"] = clip_search_snippet(item["text"], query, max_len=max_len)
        out.append(item)
    return out


def compact_source(src):
    """Shrink a resolved source citation to minimal verifiable coordinates {path, line}."""
    if not isinstance(src, dict):
        return src
    out = {}
    for key in ("path", "line"):
        if key in src and src[key] is not None:
            out[key] = src[key]
    if src.get("available") is False:
        out["available"] = False
    if src.get("unavailable") is True:
        out["unavailable"] = True
    state = src.get("sectionState")
    if state and state != "ok":
        out["sectionState"] = state
    return out


def compact_sources(sources):
    """Compact and deduplicate a list of source citations."""
    if not isinstance(sources, list):
        return sources
    seen = set()
    out = []
    for src in sources:
        item = compact_source(src)
        if isinstance(item, dict):
            key = (item.get("path"), item.get("line"))
            if key != (None, None):
                if key in seen:
                    continue
                seen.add(key)
        out.append(item)
    return out


def _compact_update_entry(entry, *, text_len=360):
    if not isinstance(entry, dict):
        return entry
    out = {}
    for key in ("field", "entryId", "date", "line", "author", "manual", "path", "archiveId"):
        if key in entry and entry[key] is not None:
            out[key] = entry[key]
    if "end" in entry and entry["end"] is not None and entry["end"] != entry.get("line"):
        out["end"] = entry["end"]
    if "text" in entry:
        out["text"] = clip_text(entry["text"], text_len)
    if entry.get("sources"):
        out["sources"] = compact_sources(entry["sources"])
    return out


def compact_project_updates(payload):
    """Compact project_updates(read) while preserving top-level card revision and counts."""
    out = {k: v for k, v in payload.items() if k not in ("brief", "desk", "events")}
    out["brief"] = _compact_update_entry(payload.get("brief"), text_len=480)
    if "desk" in payload:
        out["desk"] = [_compact_update_entry(row, text_len=320) for row in payload["desk"]]
    out["events"] = [_compact_update_entry(row, text_len=320) for row in payload.get("events", ())]
    return out


def compact_period_events(payload):
    """Eliminate duplicate items/groups in period_events and shrink per-event source quotes."""
    groups = []
    for grp in payload.get("groups", ()):
        c_events = []
        for ev in grp.get("events", ()):
            row = {
                k: ev[k]
                for k in ("recordId", "recordType", "recordTitle", "date", "path", "line", "manual", "entryId", "archiveId")
                if k in ev and ev[k] is not None
            }
            row["text"] = clip_text(ev.get("text"), 300)
            if ev.get("sources"):
                row["sources"] = compact_sources(ev["sources"])
            c_events.append(row)
        c_desk = []
        for dk in grp.get("desk", ()):
            row = {
                k: dk[k]
                for k in ("entryId", "date", "path", "line", "manual")
                if k in dk and dk[k] is not None
            }
            row["text"] = clip_text(dk.get("text"), 260)
            if dk.get("sources"):
                row["sources"] = compact_sources(dk["sources"])
            c_desk.append(row)
        entry = {
            "directionId": grp.get("directionId"),
            "directionTitle": grp.get("directionTitle"),
            "events": c_events,
        }
        if c_desk:
            entry["desk"] = c_desk
        groups.append(entry)
    return {
        "start": payload.get("start"),
        "end": payload.get("end"),
        "direction": payload.get("direction"),
        "summary": payload.get("summary"),
        "total": payload.get("total"),
        "truncated": payload.get("truncated"),
        "groups": groups,
    }


def compact_review_packet(payload):
    """Compact person_review_packet by shrinking source quotes and long texts."""
    out = dict(payload)
    out["facts"] = [
        {**f, "text": clip_text(f.get("text"), 280)}
        for f in payload.get("facts", ())
    ]
    out["undatedFacts"] = [
        {**f, "text": clip_text(f.get("text"), 280)}
        for f in payload.get("undatedFacts", ())
    ]
    projects = []
    for proj in payload.get("projects", ()):
        p = {k: v for k, v in proj.items() if v is not None and k != "matchedEvents"}
        if "title" in p:
            p["title"] = clip_text(p["title"], 120)
        if "matchedEvents" in proj:
            p["matchedEvents"] = [
                {**ev, "text": clip_text(ev.get("text"), 180)}
                for ev in proj["matchedEvents"][:3]
            ]
        projects.append(p)
    out["projects"] = projects
    tasks = []
    for task in payload.get("tasks", ()):
        t = {k: v for k, v in task.items() if v is not None and k != "keyResults"}
        if "title" in t:
            t["title"] = clip_text(t["title"], 120)
        if task.get("keyResults"):
            t["keyResults"] = [
                {"id": kr["id"], "title": clip_text(kr.get("title"), 90)}
                for kr in task["keyResults"][:3]
            ]
        tasks.append(t)
    out["tasks"] = tasks
    dir_events = []
    for ev in payload.get("directionEvents", ()):
        row = {k: v for k, v in ev.items() if k != "sources" and v is not None}
        row["text"] = clip_text(ev.get("text"), 240)
        if ev.get("sources"):
            row["sources"] = compact_sources(ev["sources"])
        dir_events.append(row)
    out["directionEvents"] = dir_events
    return out


def compact_unpackaged_activity(payload):
    """Compact unpackaged_activity by shrinking per-item source quotes and text."""
    out = dict(payload)
    items = []
    for item in payload.get("items", ()):
        row = {k: v for k, v in item.items() if k != "sources" and v is not None}
        row["text"] = clip_text(item.get("text"), 220)
        if item.get("sources"):
            row["sources"] = compact_sources(item["sources"])
        items.append(row)
    out["items"] = items
    out["openDesk"] = [
        {k: (clip_text(v, 200) if k == "text" else v) for k, v in dk.items() if v is not None}
        for dk in payload.get("openDesk", ())
    ]
    return out


def compact_work_suggestions(payload):
    """Compact work_suggestions while keeping actionable IDs and revisions for direct follow-up."""
    out = dict(payload)
    p_cands = []
    for cand in payload.get("projectCandidates", ()):
        row = {k: v for k, v in cand.items() if v is not None and k != "evidence"}
        if "evidence" in cand:
            row["evidence"] = [
                {
                    k: (clip_text(ev[k], 160) if k == "text" else ev[k])
                    for k in ("field", "entryId", "date", "text", "path", "line")
                    if k in ev and ev[k] is not None
                }
                for ev in cand["evidence"][:2]
            ]
        p_cands.append(row)
    out["projectCandidates"] = p_cands
    o_cands = []
    for cand in payload.get("okrCandidates", ()):
        row = {
            k: v
            for k, v in cand.items()
            if v is not None and k not in ("objectiveTitle", "planTitle")
        }
        for fld, lim in (("text", 180), ("suggestedTaskTitle", 120), ("taskTitle", 120), ("krTitle", 110), ("reason", 140)):
            if fld in row:
                row[fld] = clip_text(row[fld], lim)
        o_cands.append(row)
    out["okrCandidates"] = o_cands
    return out


def compact_offplan_gantt(payload):
    """Compact offplan_gantt by stripping heavy nested fields while preserving timeline & IDs."""
    out = dict(payload)
    projects = []
    for proj in payload.get("projects", ()):
        row = {
            k: proj[k]
            for k in (
                "id", "title", "path", "direction", "directionTitle", "status",
                "projectStart", "due", "start", "end", "taskCount", "completedTaskCount", "resolution",
            )
            if k in proj and proj[k] is not None
        }
        if proj.get("brief"):
            row["brief"] = clip_text(proj["brief"], 160)
        if "tasks" in proj:
            row["tasks"] = [
                {
                    tk: (clip_text(t[tk], 110) if tk == "title" else t[tk])
                    for tk in ("id", "title", "path", "kind", "start", "due", "forecast", "completed", "status", "resolution")
                    if tk in t and t[tk] is not None
                }
                for t in proj["tasks"]
            ]
        projects.append(row)
    out["projects"] = projects
    if "activeKeyResults" in payload:
        out["activeKeyResults"] = [
            {
                k: (clip_text(kr[k], 90) if k == "title" else kr[k])
                for k in ("id", "title", "planId", "objectiveId", "direction")
                if k in kr and kr[k] is not None
            }
            for kr in payload["activeKeyResults"]
        ]
    return out


def _compact_progress(prog):
    if not isinstance(prog, dict):
        return prog
    out = {
        k: prog[k]
        for k in ("value", "hasEstimates", "weighted", "coveredWeight", "excludedCount", "cancelledCount")
        if k in prog and prog[k] is not None
    }
    if "missingWeights" in prog:
        out["missingWeightCount"] = len(prog["missingWeights"])
    if "missingValues" in prog:
        out["missingValueCount"] = len(prog["missingValues"])
    return out


def _compact_measurement(meas):
    if not isinstance(meas, dict):
        return meas
    out = {k: meas[k] for k in ("value", "date") if k in meas}
    if meas.get("source"):
        out["source"] = compact_source(meas["source"])
    return out


def _compact_criterion(crit):
    if not isinstance(crit, dict):
        return crit
    out = {
        k: crit[k]
        for k in ("id", "title", "kind", "primary", "unit", "operator", "target", "weight", "met", "resolution")
        if k in crit and crit[k] is not None
    }
    cur = crit.get("current") or crit.get("measurement")
    if isinstance(cur, dict):
        out["current"] = _compact_measurement(cur)
    return out


def _compact_task_row(row):
    out = {
        k: row[k]
        for k in (
            "id", "title", "path", "project", "direction",
            "missing", "start", "baseline", "due", "forecast", "completed", "exclusion", "resolution",
            "parentId", "snapshotLine",
        )
        if k in row and row[k] is not None
    }
    if row.get("kind") and row["kind"] != "task":
        out["kind"] = row["kind"]
    if isinstance(row.get("title"), str):
        out["title"] = clip_text(row["title"], 120)
    rd = row.get("readiness")
    if isinstance(rd, dict):
        out["readiness"] = {
            k: rd[k]
            for k in ("value", "kind", "date", "resolution")
            if k in rd and rd[k] is not None
        }
    return out


def compact_okr_board(board):
    """Compact full okr_read(board) (often 160-210 KB raw) into a dense ~12-18 KB tree."""
    plan = board.get("plan") or {}
    compact_plan = {
        k: plan[k]
        for k in ("id", "title", "path", "historical", "closedAt")
        if k in plan and plan[k] is not None
    }
    objectives = []
    for goal in board.get("objectives", ()):
        results = []
        for res in goal.get("results", ()):
            r_out = {
                k: res[k]
                for k in ("id", "title", "path", "unit", "target", "weight", "exclusion", "status", "assessment")
                if k in res and res[k] is not None
            }
            if res.get("measurement") is not None:
                r_out["measurement"] = _compact_measurement(res["measurement"])
            if res.get("progress") is not None:
                r_out["progress"] = _compact_progress(res["progress"])
            if res.get("criteria"):
                r_out["criteria"] = [_compact_criterion(c) for c in res["criteria"]]
            if res.get("contextProjects"):
                r_out["contextProjects"] = [
                    {k: p[k] for k in ("id", "title") if k in p}
                    for p in res["contextProjects"]
                ]
            if "taskIds" in res:
                r_out["taskIds"] = res["taskIds"]
                r_out["tasksTotal"] = len(res["taskIds"])
            results.append(r_out)
        g_out = {
            k: goal[k]
            for k in ("id", "title", "direction", "directionTitle", "path", "exclusion")
            if k in goal and goal[k] is not None
        }
        if goal.get("progress") is not None:
            g_out["progress"] = _compact_progress(goal["progress"])
        g_out["results"] = results
        objectives.append(g_out)
    out = {
        "plan": compact_plan,
        "historical": board.get("historical"),
        "hierarchyRecorded": board.get("hierarchyRecorded"),
        "compact": True,
        "objectives": objectives,
        "items": [_compact_task_row(item) for item in board.get("items", ())],
        "gaps": board.get("gaps"),
    }
    if board.get("progress") is not None:
        out["progress"] = _compact_progress(board["progress"])
    return out


def compact_okr_show(record):
    """Compact okr_read(show) without section while keeping full revision, tasks, criteria, and recent history."""
    out = {
        k: v
        for k, v in record.items()
        if k not in ("measurement", "criteria", "history", "contextProjects", "tasks")
    }
    if record.get("measurement") is not None:
        out["measurement"] = _compact_measurement(record["measurement"])
    if "criteria" in record:
        out["criteria"] = [_compact_criterion(c) for c in record["criteria"]]
    if "contextProjects" in record:
        out["contextProjects"] = [
            {k: p[k] for k in ("id", "title", "path") if k in p}
            for p in record["contextProjects"]
        ]
    if "tasks" in record:
        out["tasks"] = [
            {k: t[k] for k in ("id", "title", "path", "missing") if k in t}
            for t in record["tasks"]
        ]
    if "history" in record:
        hist = record["history"]
        out["historyTotal"] = len(hist)
        out["history"] = [_compact_measurement(h) for h in hist[-5:]]
    return out


def compact_objective_show(obj):
    """Compact okr_read(show) when an Objective ID is passed."""
    results = []
    for res in obj.get("keyResults", ()):
        r_out = {
            k: res[k]
            for k in ("id", "title", "path", "unit", "target", "weight", "tasksTotal", "taskIds", "assessment")
            if k in res and res[k] is not None
        }
        if res.get("measurement") is not None:
            r_out["measurement"] = _compact_measurement(res["measurement"])
        if res.get("criteria"):
            r_out["criteria"] = [_compact_criterion(c) for c in res["criteria"]]
        results.append(r_out)
    return {
        "kind": "objective",
        "id": obj["id"],
        "title": obj["title"],
        "direction": obj.get("direction"),
        "directionTitle": obj.get("directionTitle"),
        "planId": obj.get("planId"),
        "path": obj.get("path"),
        "revision": obj.get("revision"),
        "keyResults": results,
        "keyResultsTotal": obj.get("keyResultsTotal", len(results)),
    }


def compact_plan_view(view):
    """Compact plan_read(view) (often >200 KB raw) by omitting giant nested feeds and duplicate tree."""
    out = {
        k: view[k]
        for k in ("id", "title", "path", "historical", "closedAt")
        if k in view and view[k] is not None
    }
    out["compact"] = True
    if view.get("progress") is not None:
        out["progress"] = _compact_progress(view["progress"])
    if view.get("includedProjects"):
        out["includedProjects"] = [
            {k: p[k] for k in ("id", "title", "path") if k in p}
            for p in view["includedProjects"]
        ]
    if view.get("objectives") is not None:
        out["objectives"] = view["objectives"]
    if "items" in view:
        out["items"] = [_compact_task_row(item) for item in view["items"]]
    if "gaps" in view:
        out["gaps"] = view["gaps"]
    return out


def compact_project_gantt(view):
    """Compact plan_read(project_gantt) by shrinking project brief/events and task feeds."""
    out = {k: v for k, v in view.items() if k not in ("project", "items")}
    proj = view.get("project")
    if isinstance(proj, dict):
        p_out = {k: v for k, v in proj.items() if k not in ("projectUpdates", "brief", "desk", "events")}
        if isinstance(proj.get("projectUpdates"), dict):
            p_out["projectUpdates"] = compact_project_updates(proj["projectUpdates"])
        if "brief" in proj:
            p_out["brief"] = _compact_update_entry(proj["brief"], text_len=360) if isinstance(proj["brief"], dict) else clip_text(proj["brief"], 360)
        if "events" in proj and isinstance(proj["events"], list):
            p_out["events"] = [_compact_update_entry(e, text_len=280) for e in proj["events"][:5]]
        out["project"] = p_out
    if "items" in view:
        out["items"] = [_compact_task_row(item) for item in view["items"]]
    return out


def _compact_org_lead(lead):
    if not isinstance(lead, dict):
        return lead
    out = {k: lead[k] for k in ("id", "name", "role", "missing") if k in lead and lead[k] is not None}
    if "name" in out:
        out["name"] = clip_text(out["name"], 90)
    if "role" in out:
        out["role"] = clip_text(out["role"], 70)
    return out


def _compact_org_tree_node(node):
    out = {
        k: node[k]
        for k in ("id", "name", "groupKind", "status", "memberCount", "totalSubtreeCount", "childCount", "truncatedChildren")
        if k in node and node[k] is not None
    }
    if node.get("summary"):
        out["summary"] = clip_text(node["summary"], 140)
    if node.get("leads"):
        out["leads"] = [_compact_org_lead(lead) for lead in node["leads"]]
    if "members" in node:
        out["members"] = [
            {
                k: (clip_text(m[k], 80) if k in ("name", "role", "focus") else m[k])
                for k in ("id", "name", "role", "focus", "status")
                if k in m and m[k] is not None
            }
            for m in node["members"]
        ]
    if node.get("children"):
        out["children"] = [_compact_org_tree_node(child) for child in node["children"]]
    return out


def compact_org_tree(payload):
    """Compact org_tree by keeping counts, leads, clipped summaries, and nested tree structure."""
    return {
        "roots": [_compact_org_tree_node(root) for root in payload.get("roots", ())],
        "totalUnits": payload.get("totalUnits", 0),
        "totalPeople": payload.get("totalPeople", 0),
        "unassignedCount": payload.get("unassignedCount", 0),
    }


def compact_org_chain(payload):
    """Compact org_chain by preserving IDs, paths, escalation links, and concise roles."""
    out = {"entityType": payload.get("entityType")}
    if payload.get("entityType") == "person":
        p = payload.get("person") or {}
        out["person"] = {
            k: (clip_text(p[k], 100) if k in ("name", "role", "focus") else p[k])
            for k in ("id", "name", "path", "role", "focus", "status", "placement")
            if k in p and p[k] is not None
        }
        if payload.get("manager") is not None:
            m = payload["manager"]
            out["manager"] = {
                k: m[k] for k in ("id", "name", "role", "path", "via", "viaTeamName", "missing")
                if k in m and m[k] is not None
            }
        if payload.get("explicitManager") is not None:
            em = payload["explicitManager"]
            out["explicitManager"] = {
                k: em[k] for k in ("id", "name", "role", "path", "missing")
                if k in em and em[k] is not None
            }
        out["orgPath"] = [
            {
                "id": n["id"],
                "name": clip_text(n["name"], 90),
                **({"groupKind": n["groupKind"]} if n.get("groupKind") else {}),
                "leads": [_compact_org_lead(l) for l in n.get("leads", ())],
            }
            for n in payload.get("orgPath", ())
        ]
        out["units"] = [
            {
                k: u[k] for k in ("id", "name", "groupKind", "isLead", "isMember", "orgPath")
                if k in u and u[k] is not None
            }
            for u in payload.get("units", ())
        ]
        out["escalationChain"] = [
            {
                k: e[k] for k in ("id", "name", "role", "via", "viaTeamName", "missing")
                if k in e and e[k] is not None
            }
            for e in payload.get("escalationChain", ())
        ]
        out["directReports"] = [
            {
                k: (clip_text(r[k], 90) if k in ("name", "role") else r[k])
                for k in ("id", "name", "role", "via")
                if k in r and r[k] is not None
            }
            for r in payload.get("directReports", ())
        ]
        if payload.get("ledUnits"):
            out["ledUnits"] = [
                {
                    "id": u["id"],
                    "name": clip_text(u["name"], 90),
                    "memberCount": u.get("memberCount", 0),
                    "totalSubtreeCount": u.get("totalSubtreeCount", 0),
                    "childUnits": [
                        {"id": c["id"], "name": clip_text(c["name"], 90), "memberCount": c.get("memberCount", 0)}
                        for c in u.get("childUnits", ())
                    ],
                }
                for u in payload["ledUnits"]
            ]
        if "peers" in payload:
            out["peers"] = [
                {k: r[k] for k in ("id", "name", "role") if k in r and r[k] is not None}
                for r in payload["peers"]
            ]
        return out

    # entityType == "team"
    t = payload.get("team") or {}
    out["team"] = {
        k: (clip_text(t[k], 140) if k == "summary" else t[k])
        for k in ("id", "name", "path", "groupKind", "status", "summary")
        if k in t and t[k] is not None
    }
    if payload.get("parent") is not None:
        out["parent"] = payload["parent"]
    out["leads"] = [_compact_org_lead(l) for l in payload.get("leads", ())]
    out["orgPath"] = [
        {
            "id": n["id"],
            "name": clip_text(n["name"], 90),
            **({"groupKind": n["groupKind"]} if n.get("groupKind") else {}),
            "leads": [_compact_org_lead(l) for l in n.get("leads", ())],
        }
        for n in payload.get("orgPath", ())
    ]
    out["escalationChain"] = [
        {k: e[k] for k in ("id", "name", "role", "viaTeamName", "missing") if k in e and e[k] is not None}
        for e in payload.get("escalationChain", ())
    ]
    out["childUnits"] = [
        {
            "id": c["id"],
            "name": clip_text(c["name"], 90),
            **({"groupKind": c["groupKind"]} if c.get("groupKind") else {}),
            "leads": [_compact_org_lead(l) for l in c.get("leads", ())],
            "memberCount": c.get("memberCount", 0),
            "totalSubtreeCount": c.get("totalSubtreeCount", 0),
        }
        for c in payload.get("childUnits", ())
    ]
    out["memberCount"] = payload.get("memberCount", 0)
    out["totalSubtreeCount"] = payload.get("totalSubtreeCount", 0)
    if "peers" in payload:
        out["peers"] = [
            {"id": s["id"], "name": clip_text(s["name"], 90), "leads": [_compact_org_lead(l) for l in s.get("leads", ())]}
            for s in payload["peers"]
        ]
    return out
