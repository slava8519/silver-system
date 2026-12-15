"""Line visibility for shared original excerpts, including identical source copies."""

from __future__ import annotations

import re

from ..inbox.api import private_source_lines as private_source_lines


PRIVATE_MARKER = "[…]"
_CONTENT_ADDRESS = re.compile(r"Sources/Originals/([0-9a-f]{64})\.(?:txt|md)", re.IGNORECASE)


def original_matches(relative: str, source_id: str) -> bool:
    """A changed content-addressed original cannot inherit a different file's visibility."""
    match = _CONTENT_ADDRESS.fullmatch(relative)
    return not match or match[1].lower() == source_id
