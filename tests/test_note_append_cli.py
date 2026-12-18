"""Append one paragraph without sending the old note to the agent."""

from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from typing import Any
from unittest.mock import patch

from second_brain.__main__ import command_line, main, run
from second_brain.core.api import ConflictError


class NoteAppendCLI(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve() / "vault"
        self.parser = command_line()
        self.args = ["--vault", str(self.root), "--json"]
        self.cli("init")

    def cli(self, *args: str) -> dict[str, Any]:
        return run(self.parser.parse_args([*self.args, *args]))

    def measured(self, *args: str) -> tuple[dict[str, Any], int]:
        # Include the actual CLI JSON formatting without depending on OS argv limits.
        stream = io.StringIO()
        with patch.object(sys, "argv", ["second-brain", *self.args, *args]), redirect_stdout(stream):
            self.assertEqual(main(), 0)
        return json.loads(stream.getvalue()), len(stream.getvalue().encode())

    def test_long_note_same_result_with_bounded_read_and_write(self) -> None:
        original = "".join(f"{i:04d} Ручная строка. Сохранить исходную формулировку.\n" for i in range(1000))
        extra = "Следующая сверка по просьбе владельца."
        for area in ("ИТ", "Дом", "Парфюмерия"):
            direction = self.cli("create", "direction", area)["id"]
            for append in (False, True):
                with self.subTest(area=area, append=append):
                    # Equal-length titles and paths keep the two receipts comparable.
                    title = "Журнал " + area + ("1000" if append else "2000")
                    note = self.cli("create", "note", title, "--direction", direction, "--body", original)
                    identifier = note["id"]
                    before, inbound = self.measured("show", identifier, *(("--brief",) if append else ()))
                    body = extra if append else before["body"] + "\n" + extra + "\n"
                    saved, outbound = self.measured("update", identifier, "--revision", before["revision"],
                                                    "--append" if append else "--body", body)
                    cost = inbound + outbound + len(body.encode())
                    self.assertNotIn("body", saved)
                    current = self.cli("show", identifier)
                    self.assertEqual(current["body"], original + "\n" + extra + "\n")
                    self.assertEqual(saved["revision"], current["revision"])
                    self.assertEqual(saved["direction"], direction)
                    if append:
                        self.assertNotIn("body", before)
                        self.assertTrue(saved["changed"])
                        self.assertLess(cost, 1200)
                        line = str(saved["line"])
                        self.assertEqual(self.cli("read", saved["path"], line, line)["text"], extra)
                        hit, = self.cli("search", "сверка", "--brief", "--direction", direction,
                                        "--path", saved["path"])["items"]
                        self.assertEqual((hit["id"], hit["start"]), (identifier, saved["line"]))
                    else:
                        self.assertGreater(cost, 188000)
                        self.assertTrue(saved["bodyMatches"])

    def test_manual_edits_conflict_and_repeated_paragraph_is_a_noop(self) -> None:
        note = self.cli("create", "note", "Сверка", "--body", "Строка.\r\nСтарая строка.\n")
        path = self.root / note["path"]
        old = path.read_bytes().replace(b"---\n", b"---\n# Owner\n", 1) + "Добавил вручную.".encode()
        path.write_bytes(old)
        args = ("update", note["id"], "--append", "Сверено.", "--revision")
        with self.assertRaises(ConflictError):
            self.cli(*args, note["revision"])
        self.assertEqual(path.read_bytes(), old)
        fresh = self.cli("show", note["id"], "--brief")
        saved = self.cli(*args, fresh["revision"])
        self.assertEqual(path.read_bytes(), old + "\r\n\r\nСверено.\r\n".encode())
        with self.assertRaises(ConflictError):
            self.cli(*args, fresh["revision"])
        self.assertEqual(self.cli(*args, saved["revision"]), {**saved, "changed": False})
        more = path.read_bytes() + "\r\nПоздняя ручная запись.\r\n".encode()
        path.write_bytes(more)
        fresh = self.cli("show", note["id"], "--brief")
        repeated = self.cli(*args, fresh["revision"])
        self.assertEqual(repeated, {**saved, "revision": fresh["revision"], "changed": False})
        self.assertEqual(path.read_bytes(), more)

    def test_receipt_uses_read_coordinates_with_unicode_breaks_in_the_header(self) -> None:
        note = self.cli("create", "note", "Ссылка", "--alias", "Псевдоним\u20282", "--body", "Начало.")
        for changed in (True, False):
            brief = self.cli("show", note["id"], "--brief")
            saved = self.cli("update", note["id"], "--revision", brief["revision"], "--append", "Добавлено.")
            self.assertEqual(saved["changed"], changed)
            line = str(saved["line"])
            self.assertEqual(self.cli("read", saved["path"], line, line)["text"], "Добавлено.")
            hit, = self.cli("search", "Добавлено", "--brief")["items"]
            self.assertEqual(hit["start"], saved["line"])

    def test_line_number_after_a_final_bare_cr_in_a_mixed_note(self) -> None:
        original = "Первый абзац.\nВторой абзац.\r"
        note = self.cli("create", "note", "Смешанные переносы", "--body", original)
        added = self.cli("update", note["id"], "--revision", note["revision"], "--append", "Третий.")
        self.assertEqual(self.cli("show", note["id"])["body"], original + "\r\nТретий.\n")
        line = added["line"]
        text = self.cli("read", added["path"], str(line - 1), str(line))["text"]
        self.assertEqual(text, "\nТретий.")

    def test_visible_text_only_and_no_hidden_append(self) -> None:
        for i, body in enumerate(("", "Текст.\n\n", "~~~\nФакт.\n~~~", "<!--\nФакт.\n-->", "Факт. Уточнение.")):
            note = self.cli("create", "note", f"Наблюдение {i}", "--body", body)
            saved = self.cli("update", note["id"], "--revision", note["revision"], "--append", "Факт.")
            expected = body + ("\n\n" if body and not body.endswith("\n") else "") + "Факт.\n"
            self.assertEqual(self.cli("show", note["id"])["body"], expected)
            self.assertTrue(saved["changed"])
        for i, body in enumerate(("~~~", "Вот <!--", "%%")):
            note = self.cli("create", "note", f"Блок {i}", "--body", body)
            with self.assertRaises(ValueError):
                self.cli("update", note["id"], "--revision", note["revision"], "--append", "Факт.")
            self.assertEqual(self.cli("show", note["id"])["body"], body)

    def test_no_other_records_or_fields(self) -> None:
        for kind, args in (("project", ()), ("direction", ()), ("note", ("--alias", "environment/v1")),
                           ("note", ("--alias", "analysis/v1"))):
            card = self.cli("create", kind, "Карточка", *args)
            before = self.cli("show", card["id"])
            with self.assertRaises(ValueError):
                self.cli("update", card["id"], "--revision", before["revision"], "--append", "Текст.")
            self.assertEqual(before, self.cli("show", card["id"]))
        note = self.cli("create", "note", "Журнал")
        args = ("update", note["id"], "--revision", note["revision"], "--append")
        for options in (("",), ("  ",), ("Один\nДва",), ("Текст", "--detach"), ("Текст", "--title", "Новое"),
                        ("Текст", "--append", "Другой текст"), ("<!--служебное-->",)):
            with self.assertRaises(ValueError):
                self.cli(*args, *options)
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            self.cli(*args, "Текст", "--body", "Замена")
        self.assertEqual(note["revision"], self.cli("show", note["id"])["revision"])
