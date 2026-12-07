"""Publish related vault edits atomically under the vault lock.

While a transaction is pending, readers see the previous generation.
After a process interruption the next writer restores that generation. The
journal exists only until every replacement has succeeded.

Delegates directly to storage's Layer-1 transaction primitives (one-way import:
plan_transaction -> storage).
"""

from __future__ import annotations

from . import storage

_PENDING = storage.PENDING_JOURNAL
_journal = storage.tx_journal
_allowed_path = storage.tx_allowed_path
_read_journal = storage.tx_read_journal
previous_versions = storage.previous_versions
recover = storage.recover_transaction
publish = storage.publish_transaction
