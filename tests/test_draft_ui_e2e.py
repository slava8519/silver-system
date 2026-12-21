from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from second_brain.core import draft_store, storage
from second_brain.interfaces.web import webserver, work_control
from second_brain.planning.api import Cycles, Planning
from second_brain.vault import api as vault_api

if __package__:
    from .browser_runner import chromium
else:
    from browser_runner import chromium

_CDP_SCRIPT = r"""
import assert from "node:assert/strict";
import {setTimeout as delay} from "node:timers/promises";
import {connectPage} from "./chromium.mjs";

const [portFile, ownerUrl, mode, planId, draftId] = process.argv.slice(2);
const {command, diagnostics, close} = await connectPage(portFile);

async function evalVal(expr) {
  const {result, exceptionDetails} = await command("Runtime.evaluate", {
    expression: expr, awaitPromise: true, returnByValue: true,
  });
  if (exceptionDetails) throw Error("Browser exception: " + (exceptionDetails.exception?.description || exceptionDetails.text));
  return result.value;
}

async function waitFor(pred, label, ms = 15000) {
  const end = Date.now() + ms;
  for (;;) {
    try {
      const val = await evalVal(pred);
      if (val) return val;
    } catch (err) {
      if (!String(err.message).includes("context")) throw err;
    }
    if (Date.now() >= end) throw Error("Timeout waiting for " + label + "\n" + diagnostics.join("\n"));
    await delay(40);
  }
}

try {
  await command("Page.navigate", {url: ownerUrl});
  await waitFor("Boolean(document.querySelector('main#content:not([aria-busy=true])'))", "owner overview");
  await waitFor("Boolean(document.querySelector('.overview-attention a[href=\"#drafts\"]'))", "pendingDrafts link");

  const overviewText = await evalVal("document.querySelector('.overview-attention')?.textContent || ''");
  if (mode === "en") assert.ok(overviewText.includes("Drafts for review"), overviewText);
  else assert.ok(overviewText.includes("Черновики на проверке"), overviewText);

  await evalVal("document.querySelector('.overview-attention a[href=\"#drafts\"]').click()");
  await waitFor(`Boolean(document.querySelector('a[href*="${draftId}"]'))`, "draft row in #drafts");
  await evalVal(`document.querySelector('a[href*="${draftId}"]').click()`);
  await waitFor("Boolean(document.querySelector('pre.ops-diff'))", "draft diff");

  const detail = await evalVal(`(() => ({
    ganttHref: document.querySelector('.draft-gantt-link a')?.getAttribute('href') || '',
    ganttText: document.querySelector('.draft-gantt-link a')?.textContent || '',
    diffText: document.querySelector('pre.ops-diff')?.textContent || '',
    commitDisabled: Boolean(document.querySelector('.draft-actions .button-primary')?.disabled),
  }))()`);
  assert.ok(detail.ganttHref.includes("#plan/" + encodeURIComponent(planId)), JSON.stringify(detail));
  assert.ok(detail.ganttHref.includes("tab=report"), detail.ganttHref);
  assert.ok(detail.diffText.includes("Reports/Collections/WeeklyReviews/"), detail.diffText);
  assert.equal(detail.commitDisabled, true);
  if (mode === "en") assert.ok(detail.ganttText.includes("Open plan report in Gantt"), detail.ganttText);

  await evalVal("document.querySelector('.draft-actions .button-secondary').click()");
  await waitFor("Boolean(document.querySelector('.ops-banner.is-ok')) && !document.querySelector('.draft-actions .button-primary')?.disabled", "validated draft");

  if (mode === "ru") {
    await evalVal("document.querySelector('.draft-actions .button-primary').click()");
    await waitFor("(document.querySelector('.ops-banner-title')?.textContent || '').includes('Черновик применён.')", "committed banner");
  } else {
    await evalVal(`(() => {
      const form = document.querySelector('.draft-discard-form');
      form.querySelector('input[name="reason"]').value = 'Deferred by owner';
      form.querySelector('button[type="submit"]').click();
    })()`);
    await waitFor("(document.querySelector('.ops-banner-title')?.textContent || '').includes('Draft discarded.')", "discarded banner");
  }

  assert.equal(diagnostics.length, 0, diagnostics.join("\n"));
  process.stdout.write(JSON.stringify({ok: true}));
} finally {
  await close();
}
"""


class DraftUIE2ETests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.state_home = self.base / "state_home"
        env_patch = patch.dict(os.environ, {"SECOND_BRAIN_STATE_HOME": str(self.state_home)})
        env_patch.start()
        self.addCleanup(env_patch.stop)

    def _prepare_vault_with_draft(self, language: str) -> tuple[Path, str, str]:
        root = storage.initialize(self.base / f"vault_{language}", language=language)
        plan_svc = Planning(root)
        cycles = Cycles(root)
        task = plan_svc.create_task("Сверить итоги недели" if language == "ru" else "Verify weekly deliverables", due="2026-11-20")
        plan = plan_svc.create_plan("Закрытый план" if language == "ru" else "Closed weekly plan")
        plan_svc.add_task(plan["id"], task["id"])
        stamp = datetime(2026, 11, 16, 10, tzinfo=timezone.utc)

        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                return stamp.astimezone(tz)

        with patch("second_brain.planning.cycles.datetime", Clock):
            cycles.close(plan["id"], cycles.preview(plan["id"])["revision"])

        draft = vault_api.create_draft(root, scenario="weekly-review", intent="E2E обзор")
        vault_api.stage_weekly_review_draft(root, plan["id"], draft_id=draft["draftId"], generation=0)
        return root, str(plan["id"]), str(draft["draftId"])

    def _run_cdp(self, root: Path, *, language: str, plan_id: str, draft_id: str) -> None:
        node = shutil.which("node") or ("/opt/homebrew/bin/node" if Path("/opt/homebrew/bin/node").is_file() else None)
        if not node:
            self.skipTest("Node.js is required for browser E2E verification.")
        httpd, thread = webserver.start_background(root, port=0, language=language)
        self.addCleanup(webserver.stop_background, httpd, thread)
        owner_url = work_control.owner_url(httpd.server_port, httpd.owner.key, f"?lang={language}")
        with chromium() as profile, profile.cdp() as port_file:
            res = subprocess.run(
                [node, "--input-type=module", "-", str(port_file), owner_url, language, plan_id, draft_id],
                input=_CDP_SCRIPT,
                cwd=Path(__file__).parent / "browser",
                capture_output=True,
                text=True,
                timeout=45,
            )
            if res.returncode == 77:
                self.skipTest("Node.js WebSocket support is unavailable.")
            self.assertEqual(res.returncode, 0, res.stderr + res.stdout)
            self.assertTrue(json.loads(res.stdout)["ok"])

    def test_ru_overview_pending_drafts_validate_and_commit_e2e(self) -> None:
        root, plan_id, draft_id = self._prepare_vault_with_draft("ru")
        self._run_cdp(root, language="ru", plan_id=plan_id, draft_id=draft_id)

        loaded = draft_store.get_draft(root, draft_id)
        self.assertIsNotNone(loaded)
        self.assertEqual(loaded["status"], "committed")
        reports = list((root / "Reports/Collections/WeeklyReviews").glob("*.md"))
        self.assertEqual(len(reports), 1)
        ops = vault_api.ops_list(root)
        self.assertEqual(ops["total"], 1)
        self.assertEqual(ops["items"][0]["status"], "COMMITTED")

    def test_en_overview_pending_drafts_validate_and_discard_e2e(self) -> None:
        root, plan_id, draft_id = self._prepare_vault_with_draft("en")
        self._run_cdp(root, language="en", plan_id=plan_id, draft_id=draft_id)

        loaded = draft_store.get_draft(root, draft_id)
        self.assertIsNotNone(loaded)
        self.assertEqual(loaded["status"], "discarded")
        self.assertEqual(loaded["discardReason"], "Deferred by owner")
        self.assertFalse((root / "Reports/Collections/WeeklyReviews").exists())


if __name__ == "__main__":
    unittest.main()
