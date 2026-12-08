"""Folder paths in Internxt Drive: normalizing, validating and comparing."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from .const import CONF_FOLDER_NAME, DEFAULT_FOLDER_NAME


class InvalidFolderPath(ValueError):
    """The path contains '.' or '..' parts, or is empty where a folder is required."""


def clean_folder_path(raw: str) -> str:
    """Normalize a slash-separated folder path; reject '.' and '..' parts.

    Returns "" for the Drive root (an empty path).
    """
    parts = [p.strip() for p in raw.replace("\\", "/").split("/") if p.strip()]
    if any(p in (".", "..") for p in parts):
        raise InvalidFolderPath(raw)
    return "/".join(parts)


def backup_folder_path(data: Mapping[str, Any]) -> str:
    """Backup folder of a config entry: a path below the Drive root.

    Entries created before the folder could be chosen hold a single folder name
    (or no value at all) and keep working: that is the default folder.
    """
    path = clean_folder_path(data.get(CONF_FOLDER_NAME, DEFAULT_FOLDER_NAME))
    if not path:
        raise InvalidFolderPath(path)
    return path


def is_inside(path: str, folder: str) -> bool:
    """True if `path` lies in `folder` or one of its subfolders (or is `folder` itself).

    Compares whole path parts, so "Backups/Haus 10/x" is not inside "Backups/Haus 1",
    and a sibling like "Backups/Haus 2/x" is not either.
    """
    path_parts = [p for p in path.split("/") if p]
    folder_parts = [p for p in folder.split("/") if p]
    return path_parts[: len(folder_parts)] == folder_parts
