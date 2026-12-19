"""One backup through Home Assistant's own backup manager.

The other tests call the agent themselves, with arguments they choose. Here Home
Assistant does the calling, over the websocket commands and HTTP views its
frontend uses. When a new Home Assistant calls agents differently or expects
something else from them, this test fails on the newest-version leg of the CI.
"""

from __future__ import annotations

import io
import json
import logging
from pathlib import Path
import tarfile
from unittest.mock import patch

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component

from .common import MockConfigEntry
from .conftest import FakeClient

BACKUP_ID = "0a1b2c3d"
PAYLOAD = bytes(range(256)) * 64


def _backup_file() -> bytes:
    """A backup as Home Assistant reads it: a tar archive with backup.json in it."""
    members = {
        "./backup.json": json.dumps(
            {
                "slug": BACKUP_ID,
                "name": "Through the manager",
                "date": "2026-10-20T12:00:00.000000+00:00",
                "type": "partial",
                "folders": [],
                "addons": [],
                "homeassistant": {"version": "2026.10.2", "exclude_database": False},
                "extra": {},
                "protected": False,
                "compressed": True,
            }
        ).encode(),
        "./homeassistant.tar.gz": PAYLOAD,
    }
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as archive:
        for name, content in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(content)
            archive.addfile(info, io.BytesIO(content))
    return buffer.getvalue()


@pytest.fixture
async def agent_id(
    hass: HomeAssistant,
    fake_client: FakeClient,
    config_entry: MockConfigEntry,
    tmp_path: Path,
) -> str:
    hass.config.config_dir = str(tmp_path)  # an upload is written to disk first
    with patch("homeassistant.components.backup.is_hassio", return_value=False):
        assert await async_setup_component(hass, "backup", {})
    config_entry.add_to_hass(hass)
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    return f"internxt.{config_entry.entry_id}"


async def test_backup_through_the_manager(
    hass: HomeAssistant,
    fake_client: FakeClient,
    agent_id: str,
    hass_client,
    hass_ws_client,
    caplog: pytest.LogCaptureFixture,
) -> None:
    backup_file = _backup_file()
    http = await hass_client()
    ws = await hass_ws_client(hass)

    async def command(**message: str) -> dict:
        await ws.send_json_auto_id(message)
        answer = await ws.receive_json()
        assert answer["success"], answer
        return answer["result"]

    # upload: a failed agent does not change the answer, so look at what arrived
    response = await http.post(
        f"/api/backup/upload?agent_id={agent_id}",
        data={"file": io.BytesIO(backup_file)},
    )
    assert response.status == 201
    assert (await response.json())["backup_id"] == BACKUP_ID
    await hass.async_block_till_done(wait_background_tasks=True)
    stored = {
        file.name: fake_client.data[uuid] for uuid, file in fake_client.files.items()
    }
    assert sorted(name.rsplit(".", 1)[-1] for name in stored) == ["json", "tar"]
    assert backup_file in stored.values()

    # list and details
    info = await command(type="backup/info")
    assert info["agent_errors"] == {}
    [listed] = info["backups"]
    assert listed["backup_id"] == BACKUP_ID
    assert listed["name"] == "Through the manager"
    assert listed["agents"][agent_id]["size"] == len(backup_file)
    details = await command(type="backup/details", backup_id=BACKUP_ID)
    assert details["agent_errors"] == {}
    assert details["backup"]["backup_id"] == BACKUP_ID

    # download
    response = await http.get(f"/api/backup/download/{BACKUP_ID}?agent_id={agent_id}")
    assert response.status == 200
    assert await response.read() == backup_file

    # delete, and what Home Assistant makes of a backup that is gone
    # newer versions add keys to these answers; only the ones needed are compared
    deleted = await command(type="backup/delete", backup_id=BACKUP_ID)
    assert deleted["agent_errors"] == {}
    assert fake_client.files == {}
    info = await command(type="backup/info")
    assert info["backups"] == []
    assert info["agent_errors"] == {}
    details = await command(type="backup/details", backup_id=BACKUP_ID)
    assert details["agent_errors"] == {}
    assert details["backup"] is None
    response = await http.get(f"/api/backup/download/{BACKUP_ID}?agent_id={agent_id}")
    assert response.status == 404

    problems = [
        record.getMessage()
        for record in caplog.records
        if record.levelno >= logging.WARNING
        and record.name.startswith(
            ("homeassistant.components.backup", "custom_components.internxt")
        )
    ]
    assert problems == []
