"""Regression tests: unchanged metadata is reused when the listing is refreshed (#8)."""

from __future__ import annotations

import dataclasses
import json
from typing import Any

import pytest
from homeassistant.core import HomeAssistant

from custom_components.internxt.aiointernxt import DriveFile

from .common import MockConfigEntry
from .conftest import FakeClient
from .test_init_backup import BACKUP, _agent, setup_integration  # noqa: F401

PAIRS = 90


def _add_pair(fake_client: FakeClient, folder_uuid: str, n: int) -> str:
    """Put an archive and its metadata into Internxt, as an earlier run left them."""
    backup_id = f"backup{n:03d}"
    backup = dataclasses.replace(BACKUP, backup_id=backup_id, name=f"Backup {n}")
    base = f"Backup_{n:03d}"
    tar = DriveFile(
        uuid=f"tar-{n}", file_id=f"t{n:023x}", plain_name=base, type="tar",
        size=1000 + n, folder_uuid=folder_uuid,
        modification_time="2026-12-01T00:00:00.000Z",
    )  # fmt: skip
    raw = json.dumps(
        {
            "metadata_version": 1,
            "backup_id": backup_id,
            "backup_metadata": backup.as_dict(),
        }
    ).encode()
    meta = DriveFile(
        uuid=f"meta-{n}", file_id=f"m{n:023x}", plain_name=f"{base}.metadata",
        type="json", size=len(raw), folder_uuid=folder_uuid,
        modification_time="2026-12-01T00:00:00.000Z",
    )  # fmt: skip
    fake_client.files[tar.uuid] = tar
    fake_client.files[meta.uuid] = meta
    fake_client.data[meta.uuid] = raw
    return backup_id


def _count_downloads(
    monkeypatch: pytest.MonkeyPatch, fake_client: FakeClient
) -> list[str]:
    downloaded: list[str] = []
    original = fake_client.download_bytes

    async def download_bytes(file: DriveFile) -> bytes:
        downloaded.append(file.uuid)
        return await original(file)

    monkeypatch.setattr(fake_client, "download_bytes", download_bytes)
    return downloaded


async def _refresh(agent: Any) -> set[str]:
    """Let the cache expire and list again."""
    agent._cache_expires = 0
    return {backup.backup_id for backup in await agent.async_list_backups()}


async def test_refresh_reuses_unchanged_metadata(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
    fake_client: FakeClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    agent = _agent(hass, setup_integration)
    folder = setup_integration.runtime_data.folder_uuid
    ids = {_add_pair(fake_client, folder, n) for n in range(PAIRS)}
    downloaded = _count_downloads(monkeypatch, fake_client)

    # first listing of a fresh agent reads every metadata file once
    assert await _refresh(agent) == ids
    assert len(downloaded) == PAIRS

    # unchanged folder: no metadata download at all
    downloaded.clear()
    assert await _refresh(agent) == ids
    assert downloaded == []

    # one new pair: only its metadata is fetched
    new_id = _add_pair(fake_client, folder, PAIRS)
    assert await _refresh(agent) == ids | {new_id}
    assert downloaded == [f"meta-{PAIRS}"]

    # metadata replaced in place (new content, new object, new time): read again
    downloaded.clear()
    replaced = fake_client.files["meta-5"]
    raw = json.loads(fake_client.data["meta-5"])
    raw["backup_metadata"]["name"] = "Renamed backup"
    fake_client.data["meta-5"] = json.dumps(raw).encode()
    fake_client.files["meta-5"] = dataclasses.replace(
        replaced,
        file_id="f" * 24,
        size=len(fake_client.data["meta-5"]),
        modification_time="2026-12-09T00:00:00.000Z",
    )
    await _refresh(agent)
    assert downloaded == ["meta-5"]
    assert (await agent.async_get_backup("backup005")).name == "Renamed backup"

    # archive removed: its entry is gone, nothing is downloaded
    downloaded.clear()
    del fake_client.files["tar-7"]
    assert "backup007" not in await _refresh(agent)
    assert downloaded == []

    # archive replaced by a different file of the same name: size follows the new one
    fake_client.files["tar-9"] = dataclasses.replace(
        fake_client.files["tar-9"], uuid="tar-9-new", size=4242
    )
    fake_client.files["tar-9-new"] = fake_client.files.pop("tar-9")
    await _refresh(agent)
    assert (await agent.async_get_backup("backup009")).size == 4242
