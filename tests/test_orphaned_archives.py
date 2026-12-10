"""Regression tests: archives without metadata are reported, never deleted (#6)."""

from __future__ import annotations

from datetime import timedelta
import logging
from typing import Any

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from custom_components.internxt.aiointernxt import DriveFile

from .common import MockConfigEntry
from .conftest import FakeClient
from .test_init_backup import BACKUP, _agent, _stream, setup_integration  # noqa: F401


def _add_archive(
    fake_client: FakeClient, folder_uuid: str, name: str, age: timedelta | None
) -> DriveFile:
    """Put an archive without metadata into Internxt."""
    tar = DriveFile(
        uuid=f"tar-{name}", file_id="a" * 24, plain_name=name, type="tar",
        size=987_654_321, folder_uuid=folder_uuid,
        modification_time=None
        if age is None
        else (dt_util.utcnow() - age).isoformat().replace("+00:00", "Z"),
    )  # fmt: skip
    fake_client.files[tar.uuid] = tar
    return tar


def _fresh(agent: Any) -> None:
    """Make the agent behave like one that just started."""
    agent._cache_expires = 0
    agent._cache.clear()
    agent._recent.clear()


def _warnings(caplog: pytest.LogCaptureFixture, name: str) -> list[str]:
    return [
        r.getMessage()
        for r in caplog.records
        if r.levelno == logging.WARNING and name in r.getMessage()
    ]


async def test_old_archive_without_metadata_is_reported_once_and_kept(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
    fake_client: FakeClient,
    caplog: pytest.LogCaptureFixture,
) -> None:
    agent = _agent(hass, setup_integration)
    folder = setup_integration.runtime_data.folder_uuid
    tar = _add_archive(fake_client, folder, "Left_behind", timedelta(days=2))
    _fresh(agent)

    with caplog.at_level(logging.WARNING):
        assert await agent.async_list_backups() == []
        agent._cache_expires = 0
        assert await agent.async_list_backups() == []

    messages = _warnings(caplog, "Left_behind.tar")
    assert len(messages) == 1
    assert "987654321" in messages[0] or "987.7 MB" in messages[0]
    assert tar.uuid in fake_client.files
    assert fake_client.deleted == []
    assert fake_client.trashed == []


async def test_fresh_archive_without_metadata_is_not_reported_yet(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
    fake_client: FakeClient,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Another uploader may still be writing the metadata (listing delay)."""
    agent = _agent(hass, setup_integration)
    folder = setup_integration.runtime_data.folder_uuid
    _add_archive(fake_client, folder, "Still_uploading", timedelta(minutes=2))
    _fresh(agent)

    with caplog.at_level(logging.WARNING):
        await agent.async_list_backups()
    assert _warnings(caplog, "Still_uploading") == []


async def test_archive_without_time_is_reported_after_grace(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
    fake_client: FakeClient,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Without a modification time, the agent counts from when it first saw it."""
    from custom_components.internxt import backup as backup_module

    agent = _agent(hass, setup_integration)
    folder = setup_integration.runtime_data.folder_uuid
    _add_archive(fake_client, folder, "No_time", None)
    _fresh(agent)
    clock = [1000.0]
    monkeypatch.setattr(backup_module, "monotonic", lambda: clock[0])

    with caplog.at_level(logging.WARNING):
        await agent.async_list_backups()
        assert _warnings(caplog, "No_time") == []
        clock[0] += backup_module.ORPHAN_GRACE + 1
        agent._cache_expires = 0
        await agent.async_list_backups()
    assert len(_warnings(caplog, "No_time.tar")) == 1


async def test_own_upload_in_progress_is_not_reported(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
    fake_client: FakeClient,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """While the archive is stored and the metadata not yet, nothing is reported."""
    agent = _agent(hass, setup_integration)
    original = fake_client.upload_bytes

    async def upload_bytes(data: bytes, **kwargs: Any) -> DriveFile:
        # the archive is already in Drive, its metadata not yet: list in between
        tar = next(f for f in fake_client.files.values() if f.type == "tar")
        # pretend the archive is old, so only the in-progress check can hold it back
        fake_client.files[tar.uuid] = DriveFile(
            uuid=tar.uuid, file_id=tar.file_id, plain_name=tar.plain_name,
            type="tar", size=tar.size, folder_uuid=tar.folder_uuid,
            modification_time="2026-01-01T00:00:00.000Z",
        )  # fmt: skip
        _fresh(agent)
        await agent.async_list_backups()
        return await original(data, **kwargs)

    fake_client.upload_bytes = upload_bytes  # type: ignore[method-assign]

    async def open_stream() -> Any:
        return _stream()

    with caplog.at_level(logging.WARNING):
        await agent.async_upload_backup(
            open_stream=open_stream, backup=BACKUP, on_progress=lambda **kw: None
        )
    assert [r for r in caplog.records if "without metadata" in r.getMessage()] == []


async def test_complete_pairs_are_not_reported(
    hass: HomeAssistant,
    setup_integration: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    agent = _agent(hass, setup_integration)

    async def open_stream() -> Any:
        return _stream()

    await agent.async_upload_backup(
        open_stream=open_stream, backup=BACKUP, on_progress=lambda **kw: None
    )
    _fresh(agent)
    with caplog.at_level(logging.WARNING):
        assert await agent.async_list_backups() == [BACKUP]
    assert [r for r in caplog.records if "without metadata" in r.getMessage()] == []
