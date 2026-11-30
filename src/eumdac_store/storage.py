# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: Copyright (c) 2026 TU Wien
# SPDX-FileContributor: For a full list of authors, see the AUTHORS file.

"""The store root: a local :class:`pathlib.Path`, or a :class:`upath.UPath` for a URL
such as ``s3://bucket/prefix``. Both have the same path API, so the rest of the code
handles them alike."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Union

StorePath = Union[Path, Any]  # Path, or upath.UPath for a URL root


def is_url(root: Union[str, Path]) -> bool:
    return "://" in str(root)


def open_root(root: Union[str, Path], storage_options: dict | None = None) -> StorePath:
    if not is_url(root):
        return Path(root)
    from upath import UPath

    options = {"use_listings_cache": False, **(storage_options or {})}
    return UPath(str(root), **options)


def is_remote(path: StorePath) -> bool:
    return not isinstance(path, Path)


def publish(partial: Path, final: StorePath) -> None:
    """Move a validated local partial file to its final place.

    Local: an atomic rename. Remote: one upload; the object appears only when it
    completes.
    """
    if is_remote(final):
        final.fs.put_file(str(partial), final.path)
        partial.unlink(missing_ok=True)
    else:
        partial.replace(final)
