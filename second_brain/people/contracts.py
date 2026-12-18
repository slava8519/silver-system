"""TypedDict contracts for person, team, and org-structure rows."""

from __future__ import annotations

from pathlib import Path
from typing import Any, TypedDict

from ..core.types import Record


class _PersonSnapshotRowRequired(TypedDict):
    id: str
    name: str
    path: str
    placement: str
    status: str
    aliases: list[str]
    managerId: str | None


class PersonSnapshotRow(_PersonSnapshotRowRequired, total=False):
    role: str
    focus: str
    contacts: str | list[str] | dict[str, str]
    externalId: str


class _TeamSnapshotRowRequired(TypedDict):
    id: str
    name: str
    path: str
    status: str
    aliases: list[str]
    parentId: str | None
    leadIds: list[str]
    memberIds: list[str]


class TeamSnapshotRow(_TeamSnapshotRowRequired, total=False):
    groupKind: str
    summary: str
    externalId: str


class MissingEntity(TypedDict):
    id: str
    name: None
    path: None
    missing: bool


class _EntityBriefRequired(TypedDict):
    id: str
    name: str | None
    path: str | None


class EntityBrief(_EntityBriefRequired, total=False):
    missing: bool
    role: str
    status: str
    via: str
    viaTeamId: str
    viaTeamName: str
    line: int


class _OrgUnitNodeRequired(TypedDict):
    id: str
    name: str
    path: str
    leads: list[EntityBrief]


class OrgPathNode(_OrgUnitNodeRequired, total=False):
    groupKind: str


class SubTeamNode(_OrgUnitNodeRequired, total=False):
    groupKind: str
    memberCount: int


class OwnerAnchorOwner(TypedDict, total=False):
    id: str
    name: str
    path: str
    role: str


class OwnerAnchorTeam(TypedDict, total=False):
    id: str
    name: str
    path: str
    groupKind: str


class OwnerAnchorManager(TypedDict, total=False):
    id: str
    name: str
    via: str | None
    role: str


class _OwnerAnchorMemberRequired(TypedDict):
    id: str
    name: str


class OwnerAnchorMember(_OwnerAnchorMemberRequired, total=False):
    role: str
    focus: str


class OwnerAnchor(TypedDict, total=False):
    owner: OwnerAnchorOwner
    team: OwnerAnchorTeam
    orgPath: list[str]
    manager: OwnerAnchorManager
    members: list[OwnerAnchorMember]
    membersTotal: int
    membersOmitted: int
    subTeams: list[str]


class _PersonUnitBadgeRequired(TypedDict):
    id: str
    name: str


class PersonUnitBadge(_PersonUnitBadgeRequired, total=False):
    isLead: bool


class _PersonBriefRowRequired(TypedDict):
    id: str
    name: str
    path: str
    placement: str
    status: str


class PersonBriefRow(_PersonBriefRowRequired, total=False):
    role: str
    focus: str
    contacts: str | list[str] | dict[str, str]
    externalId: str
    via: str | None
    units: list[PersonUnitBadge]


class _ChildUnitSummaryRequired(TypedDict):
    id: str
    name: str
    path: str
    memberCount: int
    totalSubtreeCount: int
    leads: list[EntityBrief]


class ChildUnitSummary(_ChildUnitSummaryRequired, total=False):
    groupKind: str


class _LedUnitSummaryRequired(TypedDict):
    id: str
    name: str
    path: str
    memberCount: int
    totalSubtreeCount: int
    childUnits: list[ChildUnitSummary]


class LedUnitSummary(_LedUnitSummaryRequired, total=False):
    groupKind: str


class _PersonUnitLinkRequired(TypedDict):
    id: str
    name: str
    path: str
    status: str
    isLead: bool
    isMember: bool
    orgPath: list[str]


class PersonUnitLink(_PersonUnitLinkRequired, total=False):
    groupKind: str


class _OrgTreeNodeRequired(TypedDict):
    id: str
    name: str
    path: str
    status: str
    leads: list[EntityBrief]
    memberCount: int
    totalSubtreeCount: int
    childCount: int
    children: list[OrgTreeNode]


class OrgTreeNode(_OrgTreeNodeRequired, total=False):
    groupKind: str
    summary: str
    members: list[PersonBriefRow]
    truncatedChildren: bool


class OrgTreeResult(TypedDict):
    roots: list[OrgTreeNode]
    totalUnits: int
    totalPeople: int
    unassignedCount: int


class _TeamBriefSummaryRequired(TypedDict):
    id: str
    name: str
    path: str
    status: str


class TeamBriefSummary(_TeamBriefSummaryRequired, total=False):
    groupKind: str
    summary: str


class _TeamParentInfoRequired(TypedDict):
    id: str
    name: str | None
    path: str | None


class TeamParentInfo(_TeamParentInfoRequired, total=False):
    groupKind: str
    missing: bool
    line: int


class _OrgChainPersonRequired(TypedDict):
    entityType: str
    person: PersonBriefRow
    manager: EntityBrief | None
    explicitManager: PersonBriefRow | EntityBrief | None
    units: list[PersonUnitLink]
    orgPath: list[OrgPathNode]
    escalationChain: list[EntityBrief]
    directReports: list[PersonBriefRow]
    ledUnits: list[LedUnitSummary]


class OrgChainPersonResult(_OrgChainPersonRequired, total=False):
    peers: list[PersonBriefRow]


class _EscalationLeadRequired(TypedDict):
    id: str | None
    name: str | None
    path: str | None
    viaTeamId: str
    viaTeamName: str


class EscalationLead(_EscalationLeadRequired, total=False):
    missing: bool
    role: str
    status: str


class _OrgChainTeamRequired(TypedDict):
    entityType: str
    team: TeamBriefSummary
    parent: TeamParentInfo | None
    leads: list[EntityBrief]
    orgPath: list[OrgPathNode]
    escalationChain: list[EscalationLead]
    childUnits: list[ChildUnitSummary]
    memberCount: int
    totalSubtreeCount: int


class OrgChainTeamResult(_OrgChainTeamRequired, total=False):
    peers: list[OrgPathNode]


class _GroupSummaryRowRequired(TypedDict):
    id: str
    name: str
    path: str
    status: str


class GroupSummaryRow(_GroupSummaryRowRequired, total=False):
    groupKind: str
    summary: str
    aliases: list[str]
    externalId: str
    revision: str
    total: int
    parentId: str | None
    leadIds: list[str]
    line: int
    isLead: bool


class _GroupDetailResultRequired(TypedDict):
    id: str
    name: str
    path: str
    status: str
    parent: TeamParentInfo | None
    leads: list[dict[str, Any]]
    revision: str
    members: list[dict[str, Any]]
    total: int
    truncated: bool


class GroupDetailResult(_GroupDetailResultRequired, total=False):
    groupKind: str
    summary: str
    aliases: list[str]
    externalId: str


class RefreshIssue(TypedDict):
    path: str
    reason: str


class RefreshExample(TypedDict):
    id: str
    path: str


class _RefreshPeopleResultRequired(TypedDict):
    examined: int
    changed: int
    historyAdded: int
    issues: list[RefreshIssue]


class RefreshPeopleResult(_RefreshPeopleResultRequired, total=False):
    example: RefreshExample


class IndexOrgMeta(TypedDict):
    summary: str | None
    parentId: str | None
    leadIds: list[str]
    memberIds: list[str]
    summaryLines: list[tuple[int, str]]
    linkLines: list[tuple[str, int]]


class ExistingPersonState(TypedDict):
    id: str
    path: Path
    rel: str
    raw: bytes
    header: bytes
    record: Record
    name: str
    aliases: list[str]
    role: str | None
    focus: str | None
    contacts: str | list[str] | dict[str, str] | None
    status: str
    externalId: str | None
    placement: str
    managerId: str | None
    revision: str


class ExistingTeamState(TypedDict):
    id: str
    path: Path
    rel: str
    raw: bytes
    header: bytes
    record: Record
    name: str
    aliases: list[str]
    groupKind: str | None
    summary: str | None
    status: str
    externalId: str | None
    parentId: str | None
    leadIds: list[str]
    memberIds: list[str]
    revision: str
