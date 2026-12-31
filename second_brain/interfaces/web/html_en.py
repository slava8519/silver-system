"""Key-based server-side English translations for static HTML pages (workspace.html and about.html)."""

from __future__ import annotations

from collections.abc import Mapping
from html import escape
from html.parser import HTMLParser

_I18N_ATTR_PREFIX = "data-i18n-"
_TEXT_ATTR = "data-i18n"
_HTML_ATTR = "data-i18n-html"
_VOID_TAGS = frozenset({
    "area", "base", "br", "col", "embed", "hr", "img", "input",
    "link", "meta", "param", "source", "track", "wbr",
})

WORKSPACE_EN: dict[str, str] = {
    "ws.title": "Workspace · Second Brain",
    "ws.skip": "Skip to content",
    "ws.sections_prefix": "Sections · ",
    "ws.nav.label": "Workspace",
    "ws.brand.aria": "Second Brain — vault overview",
    "ws.brand": '<span class="brand-symbol" aria-hidden="true"></span>Second Brain',
    "ws.nav.overview": "Overview",
    "ws.nav.inbox": "Inbox",
    "ws.nav.records": "Cards",
    "ws.nav.activity": "Projects and Gantt",
    "ws.nav.reports": "Reports",
    "ws.nav.people": "People",
    "ws.nav.map": "Relationship map",
    "ws.nav.environments": "Environments",
    "ws.nav.personalization": "Skills & Glossary",
    "ws.nav.about_href": "/about.html?lang=en",
    "ws.nav.about": "About",
    "ws.back": "Back",
    "ws.vault": "Vault",
    "ws.loading": "Opening vault…",
    "ws.noscript": "Enable JavaScript to open your workspace.",
}

ABOUT_EN: dict[str, str] = {
    "about.title": "How Second Brain works · About",
    "about.skip": "Skip to the guide",
    "about.home.href": "/?lang=en",
    "about.brand": '<span class="brand-symbol" aria-hidden="true"></span>Second Brain',
    "about.home": '<span aria-hidden="true">←&nbsp;</span> Back to the app',
    "about.intro.h1": "How Second Brain works",
    "about.intro.p": (
        "Second Brain keeps decisions, tasks and agreements in ordinary files on your computer. "
        "Save a meeting record today. A month later, ask what you decided and who took responsibility. "
        "Codex finds the answer in your files, and you can open the line that supports it."
    ),
    "about.map.title": "How information moves through the vault",
    "about.map.desc": (
        "Follow a decision from its meeting record to the people and plans that use it. "
        "Select a box with a bold heading for details."
    ),
    "about.map.stage1.h3": "How incoming material is processed",
    "about.map.inbox.title": "Inbox",
    "about.map.inbox.desc": "Meeting notes, files and screenshots arrive in <code>Inbox/</code>.",
    "about.map.process.title": "Area rules",
    "about.map.process.desc": "When asked, Codex identifies the relevant card and checks the source passage.",
    "about.map.question.title": "Question for the owner",
    "about.map.question.desc": "If the project or person is unclear, the owner’s answer informs the next review.",
    "about.map.branches.aria": "Records saved during processing",
    "about.map.sources.title": "Original and processing record",
    "about.map.sources.desc": "The exact original and a record of what was processed are stored in <code>Sources/</code>.",
    "about.map.project.title": "Project card",
    "about.map.project.desc": "Under the area’s rules, a quotation supports a project field, event or current summary.",
    "about.map.person.title": "Person card",
    "about.map.person.desc": "A recorded role carries its evidence. For Lydia, the source is line 3 of the Beacon meeting record.",
    "about.map.vault.title": "Shared vault",
    "about.map.vault.desc": "The owner also keeps notes, team membership, tasks and plans here. Each question calls for different records.",
    "about.map.stage2.h3": "How the records are used",
    "about.map.route.team.basis": "Selected team<br>+ role from the meeting",
    "about.map.route.team.title": "Answer from Codex",
    "about.map.route.team.desc": "Who should I ask? One link identifies the team member, another gives the evidence for their role.",
    "about.map.route.gantt.basis": "Task card<br>+ its ID in plans",
    "about.map.route.gantt.title": "Plans and Gantt",
    "about.map.route.gantt.desc": "Several plans can show one task. Changing its forecast in Gantt updates the task itself.",
    "about.map.route.weekly.basis": "Closed plan snapshot<br>+ events in the period",
    "about.map.route.weekly.title": "Weekly review",
    "about.map.route.weekly.desc": "Findings cite their sources. At the owner’s request, an issue is saved in <code>Reports/</code>.",
    "about.map.route.okr.basis": "Key result card<br>+ measurement record",
    "about.map.route.okr.title": "OKR measurement",
    "about.map.route.okr.desc": "Database recovery took 18 minutes according to the test record. The target on the card is 15 minutes.",
    "about.map.feedback.title": "Owner corrections reach the source card",
    "about.map.feedback.desc": (
        "The owner checks a finding in a review, opens the task and corrects its forecast. "
        "Active plans show the new date. The closed cycle retains the forecast known at closure."
    ),
    "about.toc.aria": "Guide contents",
    "about.toc.h2": "Contents",
    "about.toc.map": "How information moves",
    "about.toc.layers": "Layers of the system",
    "about.toc.flow": "Follow one record",
    "about.toc.records": "Where records live",
    "about.toc.interfaces": "Codex, Obsidian and the browser",
    "about.toc.answers": "How an answer is verified",
    "about.toc.plans": "Plans, history and objectives",
    "about.toc.integrity": "Edits, moves and recovery",
    "about.toc.walkthrough": "Show someone how it works",
    "about.layers.h2": "Layers of the system",
    "about.layers.p": (
        "In a fictional meeting, the team records that Lydia Belova is responsible for testing the Beacon cutover. "
        "The original preserves the statement, Lydia’s card connects it to her, and the team roster helps determine whom to ask."
    ),
    "about.layers.sources.dt": "Sources and knowledge",
    "about.layers.sources.dd": (
        "The original preserves the participant’s words. A note can record the owner’s conclusion. "
        "A person card can record a confirmed role and cite the original quotation."
    ),
    "about.layers.areas.dt": "Areas and rules",
    "about.layers.areas.dd": (
        "IT project management, personal life and perfumery are ongoing areas of interest. "
        "For each area the owner chooses how incoming material is processed, which project fields it may update, "
        "and which facts about people are shared or personal."
    ),
    "about.layers.people.dt": "People and relationships",
    "about.layers.people.dd": (
        "Lydia has one card even if she belongs to both the launch team and a travel group. "
        "Team membership, project responsibility and a personal observation are distinct records, each with its own evidence."
    ),
    "about.layers.work.dt": "Organizing work",
    "about.layers.work.dd": (
        "A project has a finite outcome. A task has its own card. A period plan can have objectives with measurable key results. "
        "Its Gantt chart brings together tasks linked to those results and work added directly to the plan."
    ),
    "about.layers.views.dt": "Views",
    "about.layers.views.dd": (
        "The overview shows project status, the map shows links between records and the Gantt chart shows dates. "
        "A saved weekly report preserves findings for the period and links each one to evidence."
    ),
    "about.layers.skills.dt": "Skills for assistants",
    "about.layers.skills.dd": (
        "A skill is a short set of instructions for a specific request. For a question about a person, Codex reads their card "
        "and the relevant quotation. To move a forecast, it reads the task, affected plans and current revision."
    ),
    "about.layers.core.dt": "Shared operations",
    "about.layers.core.dd": (
        "Python modules read and write files and check link types, revisions and evidence. The CLI and local web server call "
        "those operations. A due date changed in the browser is visible the next time Codex reads the task."
    ),
    "about.flow.h2": "Follow one record",
    "about.flow.capture.title": "Capture the material.",
    "about.flow.capture.p": (
        "In Inbox, paste text, drag a file or paste a screenshot. Text is stored as Markdown in <code>Inbox/</code>. "
        "Attachments keep their original format. Files with the same name and different content get separate paths. "
        "The material waits for review."
    ),
    "about.flow.review.title": "Identify the meaning and destination.",
    "about.flow.review.p": (
        "Ask Codex to process the new material. It reads the queue and area rules. In the Beacon example it identifies the area, "
        "finds Lydia’s card and verifies the wording of her role against the meeting record. An assistant with image-reading "
        "support can transcribe a legible screenshot and link back to the attachment."
    ),
    "about.flow.clarification.title": "Resolve ambiguity.",
    "about.flow.clarification.p": (
        "If the notes say “moved to Friday” without identifying the project, the passage becomes a question for the owner. "
        "After the owner answers, the next review updates the appropriate card. Confirmed parts of the meeting can be processed earlier."
    ),
    "about.flow.sources.title": "Save the result and the evidence.",
    "about.flow.sources.p": (
        "An exact copy of the material is saved in <code>Sources/Originals/</code>. A receipt in <code>Sources/Processed/</code> "
        "records what was processed. Lydia’s card gains the role, its quotation and a line number. Once review is complete, "
        "the file moves to <code>Archive/Inbox/</code>. Re-uploading the same content checks its SHA-256 and returns the path "
        "of the processed original."
    ),
    "about.flow.reuse.title": "Use the information in another conversation.",
    "about.flow.reuse.p": (
        "When asked who on the team can help with the cutover, Codex reads current membership and verifies the role against "
        "the meeting record. The owner can follow separate links to check both claims."
    ),
    "about.records.h2": "Where records live",
    "about.records.p1": (
        "A <em>vault</em> is an ordinary folder. Managed Markdown cards start with YAML fields including <code>type</code>, "
        "<code>id</code> and <code>title</code>. The readable text follows. A stable ID identifies the card after a rename. "
        "Titles and aliases let you find it in your own words."
    ),
    "about.records.table.aria": "Vault folders and contents",
    "about.records.col.folder": "Folder",
    "about.records.col.desc": "What it contains",
    "about.records.inbox": "Incoming text, documents, images and transcripts. Capture and review are separate steps.",
    "about.records.sources": "Originals and processing records that trace a statement to its source.",
    "about.records.directions": (
        "Ongoing areas and standalone notes. You can keep a household reminder or fragrance observation without creating a project."
    ),
    "about.records.people": "Person cards. Groups in <code>People/Groups/</code> link to their members.",
    "about.records.projects": (
        "A project has a summary and a history of decisions and events. By default, intake can add information from a cited source. "
        "The owner can change this in the area rules. Individual tasks keep their own dates, summaries and events."
    ),
    "about.records.plans": (
        "Plan membership, closed-cycle snapshots and saved reports. Key result cards and their measurement histories live in "
        "<code>Plans/OKR/</code>. Objectives in <code>Plans/OKR/Objectives/</code> link to their period plans."
    ),
    "about.records.settings": (
        "Intake rules in <code>Intake/</code>, the weekly report format in <code>Formats/Weekly.md</code>, "
        "and the owner and selected team in <code>Owner.md</code>."
    ),
    "about.records.archive": "Archived material. A closed plan’s snapshot stays in the plan file.",
    "about.records.p2": (
        "In Obsidian, start with <code>Home.md</code> and <code>Start-Here.md</code>. The internal directory "
        "<code>.second-brain/</code> holds the rebuildable search index and other service data."
    ),
    "about.interfaces.h2": "Three ways to work with one folder",
    "about.interfaces.caption": "How an action reaches the vault",
    "about.interfaces.ai.dt": "Question in an AI client",
    "about.interfaces.ai.dd": "Skill → CLI command → read the card and source → excerpt for the assistant.",
    "about.interfaces.web.dt": "Dashboard edit from a browser or Obsidian",
    "about.interfaces.web.dd": "Editor → local HTTP server → Python operation → Markdown file.",
    "about.interfaces.obsidian.dt": "Direct edit in Obsidian",
    "about.interfaces.obsidian.dd": "Note editor → Markdown file. The next operation reads the revised text.",
    "about.interfaces.cli.h3": "Questions and requests via skills and the CLI",
    "about.interfaces.cli.p": (
        "Ask a question in your own words. Your AI assistant selects the matching instructions in <code>.agents/skills/</code> "
        "and runs the <code>second-brain --vault …</code> CLI. Commands return structured data with paths, IDs and line numbers. "
        "The model uses that evidence to compose its answer. The CLI works even when the web server is stopped."
    ),
    "about.interfaces.browser.h3": "Capture, navigation, Gantt and editing in the browser",
    "about.interfaces.browser.p": (
        "The <code>work</code> command starts a local HTTP server on <code>127.0.0.1</code> for the selected folder. "
        "Interface controls call the operations under <code>/api/</code> — for example choosing “My team,” editing cards, "
        "or sharing a Gantt chart in presentation mode."
    ),
    "about.interfaces.direct.h3": "Direct Markdown editing in Obsidian",
    "about.interfaces.direct.p": (
        "Open the folder as an Obsidian vault, follow Markdown links and edit files directly. From the web dashboard and Gantt "
        "inspector, <code>obsidian://</code> links jump straight to the underlying note in Obsidian Desktop."
    ),
    "about.answers.h2": "How an answer is verified",
    "about.answers.p1": (
        "<code>vault_search</code> (and the CLI <code>search</code> command) matches terms, titles, section headings, and aliases "
        "through one SQLite FTS5 index covering areas, projects, notes, tasks, plans, OKRs, reports, inbox items, originals, "
        "and confirmed shared facts about people. The index lives in <code>.second-brain/search.sqlite3</code>. Search checks "
        "which files exist and refreshes changed cards; you can rebuild the entire index from Markdown if the cache is removed."
    ),
    "about.answers.p2": (
        "Each hit returns a file path and line number; the assistant verifies exact wording with <code>read_lines</code> and "
        "<code>record_get</code>, and uses dedicated read tools for project updates, tasks, team membership, and OKR measurements. "
        "Verify a project’s status, due date, next step, or owner directly in its Markdown header."
    ),
    "about.answers.env.h3": "How to compare several sources",
    "about.answers.env.p1": (
        "For a one-off question, open Cards → Compare notes. For recurring checks, open "
        '<a href="/en/#environments">Environments</a> and select Create environment. Find source settings on the '
        '<a href="/en/#gateway">Connections</a> tab. Specify the scope, documents and related projects. For a trip, '
        "you could compare two booking confirmations using the flight number and time zone."
    ),
    "about.answers.env.p2": (
        "Prepare a question shows a prompt for your AI client. It uses only vault records by default. Use Gateway in a separate "
        "session for approved external MCP servers. Save the findings as a separate analysis with links to verified source lines. "
        "If the source version changes, check the quotation again."
    ),
    "about.answers.team.h3": "Why the answer changes when you choose another team",
    "about.answers.team.p": (
        "In the practice vault, <code>Settings/Owner.md</code> identifies the launch team (“Команда запуска”). Its group card "
        "lists Lydia Belova (“Лидия Белова”). Line 3 of the planning meeting says she is responsible for the Beacon (“Маяк”) "
        "cutover test. The first two records establish membership. The third explains why to ask her. Her current availability "
        "would need its own evidence."
    ),
    "about.answers.workshop.summary": "What changes if I select the workshop team?",
    "about.answers.workshop.p": (
        "The workshop (“Мастерская”) lists Eva Lanskaya. Her confirmed role involves diluting fragrance samples. This team has "
        "no recorded responsibility for the Beacon cutover. Lydia’s role stays on the meeting record. Changing the selected team "
        "changes who is in scope for the question."
    ),
    "about.answers.people.p": (
        "In a work context, reading a person’s card returns shared facts. Personal observations require an explicit choice. "
        "For a role, the <code>evidence</code> command checks the quotation against the original and returns the permitted "
        "passage. The owner can still open the entire file in Obsidian."
    ),
    "about.plans.h2": "One task across plans and over time",
    "about.plans.p1": (
        "The database recovery test (“Проверить восстановление базы”) can belong to both the launch plan and the weekly plan. "
        "Each references the same task ID. Its card independently records the agreed due date <code>due</code>, the current "
        "forecast <code>forecast</code> and the confirmed completion date <code>completed</code>. If the forecast moves, "
        "both active plans reflect the new estimate. The agreed date changes through a separate action."
    ),
    "about.plans.p2": (
        "For linked tasks and milestones, preview how a forecast change would affect successors. The preview leaves the files "
        "intact. Closing a cycle saves its membership and known dates in the plan’s Markdown. If the forecast changes again "
        "next week, the previous plan still shows what was known at closure."
    ),
    "about.plans.p3": (
        "Codex can prepare a weekly review from a closed plan and save the issue at the owner’s request in <code>Reports/</code>. "
        "The review identifies events during the selected dates and the state of work at closure."
    ),
    "about.plans.p4": (
        "Objectives and key results (OKRs) track measurable outcomes. In the example KR the target for database recovery is "
        "<strong>15 minutes</strong>. The meeting record for 22 November gives the actual time as <strong>18 minutes</strong>. "
        "The KR card holds the value, unit, date and quotation. A qualitative criterion can record a sourced yes/no check."
    ),
    "about.plans.p5": (
        "In Projects and Gantt, open the full project or choose a period plan. An annual project chart shows all its tasks, "
        "while a quarter can include work from several projects. Both views use the same task card for dates, forecasts and "
        "confirmed completion."
    ),
    "about.plans.p6": (
        "For a plan with OKRs, the period board displays outcome checks alongside the progress of the linked work. Initiative "
        "weights and recorded percentages determine progress. Open the corresponding Gantt branch from a KR card."
    ),
    "about.integrity.h2": "Edits, moves and recovery",
    "about.integrity.correction.h3": "The owner corrects a finding",
    "about.integrity.correction.p": (
        "Follow the report citation to the event or task to verify the evidence. To correct a forecast, edit the task card "
        "through Gantt or Codex. The history records the change and active plans use the new date. The closed plan still shows "
        "the state captured at the end of the cycle."
    ),
    "about.integrity.conflict.h3": "Two editors open the same card",
    "about.integrity.conflict.p": (
        "On reading a file the service computes a revision from its contents. Saving checks that revision. If the owner has "
        "edited the card in Obsidian, the stale write reports a conflict. Reopen the card, compare the edits and retry. "
        "Program commands share a write lock and publish new file contents by atomic replacement."
    ),
    "about.integrity.rename.h3": "A source file was renamed or its line moved",
    "about.integrity.rename.p": (
        "A citation includes the record ID, line number and a checksum of the text. After a rename the record is found by ID. "
        "If the text moved, the service looks for the same line. When it cannot identify the passage uniquely, the reference "
        "needs review."
    ),
    "about.integrity.move.h3": "Moving the vault to another disk",
    "about.integrity.move.p": (
        "Finish any writes, then copy the entire folder, including attachments, settings and hidden files. Select the new folder "
        "in Obsidian and pass its path when starting the program. On drives without hard-link support, saving creates a separate "
        "copy of the file. The <code>rebuild</code> command rebuilds the search index from surviving files. Restoring a missing "
        "note or attachment requires a backup of that file."
    ),
    "about.integrity.scope.p": (
        "The prototype works with a single owner’s local vault. Material sent to an AI client is handled under that client’s "
        "settings. Clean macOS and Windows installation and recovery tests are part of the open-alpha acceptance plan."
    ),
    "about.walkthrough.h2": "Show someone how it works",
    "about.walkthrough.p": (
        "Start with a question and let the other person check the answer. This example uses fictional people, roles and records. "
        "Run the commands from the program folder, using Python 3.9+ with SQLite FTS5."
    ),
    "about.walkthrough.step1": (
        "<strong>Prepare a separate example.</strong> The generator creates a new vault containing IT projects, personal notes "
        "and perfumery. Choose an unused folder name."
    ),
    "about.walkthrough.step2": (
        "<strong>Ask Codex a question.</strong> “In <code>local/InfoPractice</code>, who on my team should I ask about readiness "
        "for the Маяк cutover? Show me the membership record and the evidence for the role.” Open both links and explain which "
        "claim each record supports."
    ),
    "about.walkthrough.step3": (
        "<strong>Change one condition.</strong> Start the dashboard for the copy and open the URL printed in the terminal. "
        "In People, select Мастерская as your team and ask the same question. The meeting record stays the same, but the "
        "selected team is different. Choose an available port when starting the server."
    ),
    "about.walkthrough.impl.h3": "Where to find the implementation",
    "about.walkthrough.impl.p": (
        "In <code>second_brain/</code>, the <code>core/storage.py</code> module handles basic cards. "
        "<code>inbox/capture.py</code> and <code>inbox/batch.py</code> handle intake and processing. "
        "<code>search/query.py</code> and <code>search/search.py</code> implement excerpts and search. "
        "People operations live in <code>people/people.py</code> and <code>people/teams.py</code>, and planning in "
        "<code>planning/planning.py</code>. CLI commands are connected in <code>__main__.py</code> and local HTTP routes in "
        "<code>interfaces/web/webserver.py</code>. Codex instructions are under <code>.agents/skills/</code> and test "
        "scenarios under <code>tests/</code>."
    ),
}

HTML_TRANSLATIONS: dict[str, dict[str, str]] = {
    "workspace.html": WORKSPACE_EN,
    "about.html": ABOUT_EN,
}


def _line_offsets(source: str) -> list[int]:
    offsets = [0]
    for line in source.splitlines(keepends=True):
        offsets.append(offsets[-1] + len(line))
    return offsets


def _format_start_tag(tag: str, attrs: list[tuple[str, str | None]], *, self_closing: bool = False) -> str:
    parts = [tag]
    for name, value in attrs:
        if value is None:
            parts.append(name)
        else:
            parts.append(f'{name}="{escape(value, quote=True)}"')
    suffix = " />" if self_closing else ">"
    return "<" + " ".join(parts) + suffix


class _I18nKeyCollector(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self.keys: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._collect(attrs)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._collect(attrs)

    def _collect(self, attrs: list[tuple[str, str | None]]) -> None:
        for name, value in attrs:
            if not value:
                continue
            if name in (_TEXT_ATTR, _HTML_ATTR) or name.startswith(_I18N_ATTR_PREFIX):
                self.keys.append(value)


class _I18nHtmlRenderer(HTMLParser):
    def __init__(self, source: str, messages: Mapping[str, str], *, translate: bool) -> None:
        super().__init__(convert_charrefs=False)
        self._source = source
        self._offsets = _line_offsets(source)
        self._messages = messages
        self._translate = translate
        self._cursor = 0
        self._out: list[str] = []
        self._skip_tag: str | None = None
        self._skip_depth = 0
        self._pending_inner: str | None = None

    def _pos_index(self) -> int:
        line, col = self.getpos()
        return self._offsets[line - 1] + col

    def _handle_open(self, tag: str, attrs: list[tuple[str, str | None]], *, self_closing: bool) -> None:
        if self._skip_tag is not None:
            if not self_closing and tag == self._skip_tag:
                self._skip_depth += 1
            return

        start = self._pos_index()
        raw_tag = self.get_starttag_text() or ""
        end = start + len(raw_tag)

        attr_overrides: dict[str, str] = {}
        inner_key: tuple[str, str] | None = None
        has_marker = False
        cleaned_attrs: list[tuple[str, str | None]] = []

        for name, value in attrs:
            if name == _TEXT_ATTR:
                has_marker = True
                if value:
                    inner_key = ("text", value)
            elif name == _HTML_ATTR:
                has_marker = True
                if value:
                    inner_key = ("html", value)
            elif name.startswith(_I18N_ATTR_PREFIX):
                has_marker = True
                target_attr = name[len(_I18N_ATTR_PREFIX):]
                if self._translate and value and value in self._messages:
                    attr_overrides[target_attr] = self._messages[value]
            else:
                cleaned_attrs.append((name, value))

        if tag == "html" and self._translate:
            attr_overrides["lang"] = "en"

        if not has_marker and not attr_overrides:
            return

        final_attrs: list[tuple[str, str | None]] = []
        seen_attrs: set[str] = set()
        for name, value in cleaned_attrs:
            seen_attrs.add(name)
            final_attrs.append((name, attr_overrides.get(name, value)))
        for name, value in attr_overrides.items():
            if name not in seen_attrs:
                final_attrs.append((name, value))

        self._out.append(self._source[self._cursor:start])
        self._out.append(_format_start_tag(tag, final_attrs, self_closing=self_closing))
        self._cursor = end

        if self._translate and inner_key is not None and not self_closing and tag not in _VOID_TAGS:
            mode, key = inner_key
            if key in self._messages:
                translated = self._messages[key]
                self._pending_inner = translated if mode == "html" else escape(translated)
                self._skip_tag = tag
                self._skip_depth = 1

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._handle_open(tag, attrs, self_closing=False)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._handle_open(tag, attrs, self_closing=True)

    def handle_endtag(self, tag: str) -> None:
        if self._skip_tag is None or tag != self._skip_tag:
            return
        self._skip_depth -= 1
        if self._skip_depth == 0:
            end_pos = self._pos_index()
            if self._pending_inner is not None:
                self._out.append(self._pending_inner)
            self._cursor = end_pos
            self._skip_tag = None
            self._pending_inner = None

    def render(self) -> str:
        self.feed(self._source)
        self.close()
        self._out.append(self._source[self._cursor:])
        return "".join(self._out)


def extract_html_i18n_keys(html: str) -> list[str]:
    """Return every data-i18n* key referenced in an HTML template in document order."""
    collector = _I18nKeyCollector()
    collector.feed(html)
    collector.close()
    return collector.keys


def translate_html(name: str, html: str, language: str) -> str:
    """Render static HTML for the requested language and strip template i18n marker attributes."""
    messages = HTML_TRANSLATIONS.get(name)
    if messages is None:
        return html
    return _I18nHtmlRenderer(html, messages, translate=(language == "en")).render()
