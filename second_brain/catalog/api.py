"""Public interface to the shared catalogue. Only search rebuilds its contents."""

from __future__ import annotations

from .manifest import (
    Manifest as Manifest,
    StateStamps as StateStamps,
    combined_stamp as combined_stamp,
    manifest as manifest,
    people_files as people_files,
    stamp as stamp,
)
from .reader import (
    SCHEMA_VERSION as SCHEMA_VERSION,
    catalogue_paths as catalogue_paths,
    connect as connect,
    database_path as database_path,
    find as find,
    fresh as fresh,
    optional as optional,
    organization_rows as organization_rows,
    record_path as record_path,
    records as records,
    signature as signature,
)
