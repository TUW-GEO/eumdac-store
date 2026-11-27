# SPDX-License-Identifier: MIT
# SPDX-FileCopyrightText: Copyright (c) 2026 TU Wien
# SPDX-FileContributor: For a full list of authors, see the AUTHORS file.

"""Where the store lives: a local directory or an fsspec URL (``s3://bucket/prefix``).

A local root is a plain :class:`pathlib.Path` and behaves exactly as before. A URL
root is a :class:`upath.UPath`, which offers the same path API (``/``, ``exists``,
``stat``, ``open``, ``rename``, ``glob``, ``unlink``) over the object store, so the
fetcher, quarantine sidecars and catalog use one code path for both. The S3 extra
(``eumdac-store[s3]``) provides ``universal-pathlib`` and ``s3fs``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Union

StorePath = Union[Path, Any]  # Path, or upath.UPath for a URL root


def is_url(root: Union[str, Path]) -> bool:
    return "://" in str(root)


def open_root(root: Union[str, Path], storage_options: dict | None = None) -> StorePath:
    if not is_url(root):
        return Path(root)
    try:
        from upath import UPath
    except ImportError as e:  # pragma: no cover - depends on the install
        raise ImportError(
            f"download_root_dir {root!s} is a URL; install eumdac-store[s3] "
            "(universal-pathlib + s3fs) to use an object-store root"
        ) from e
    options = {"use_listings_cache": False, **(storage_options or {})}
    return UPath(str(root), **options)


def is_remote(path: StorePath) -> bool:
    return not isinstance(path, Path)


def publish(partial: Path, final: StorePath) -> None:
    """Move a validated local partial file to its final place.

    Local: an atomic rename in the same directory. Remote: one upload — an object
    is only visible once its PUT (or multipart upload) completes, so a reader never
    sees a half-written file.
    """
    if is_remote(final):
        final.fs.put_file(str(partial), final.path)
        partial.unlink(missing_ok=True)
    else:
        partial.replace(final)
