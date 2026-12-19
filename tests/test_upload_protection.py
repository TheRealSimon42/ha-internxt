"""The upload action stays out of the backup folder, like the delete action does."""

from __future__ import annotations

from pathlib import Path

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError

from custom_components.internxt.const import DOMAIN

from .conftest import FakeClient
from .test_backup_folder import _entry, _paths, _put_file, _setup


async def test_upload_stays_out_of_the_backup_folder(
    hass: HomeAssistant, fake_client: FakeClient, tmp_path: Path
) -> None:
    """With overwrite, an upload there would replace a backup or its metadata."""
    config_entry = _entry("Backups/Haus 1")
    await _setup(hass, config_entry)
    backup = _put_file(fake_client, config_entry.runtime_data.folder_uuid, "x.tar")
    local = tmp_path / "x.tar"
    local.write_bytes(b"not a backup")
    hass.config.allowlist_external_dirs = {str(tmp_path)}

    async def upload(destination: str):
        return await hass.services.async_call(
            DOMAIN,
            "upload",
            {
                "config_entry_id": config_entry.entry_id,
                "filename": [str(local)],
                "destination_folder": destination,
                "overwrite": True,
            },
            blocking=True,
            return_response=True,
        )

    before = _paths(fake_client)
    for protected in ("Backups/Haus 1", "/Backups/Haus 1/", "Backups/Haus 1/sub"):
        with pytest.raises(ServiceValidationError) as err:
            await upload(protected)
        assert err.value.translation_key == "backup_folder_upload"
        assert err.value.translation_placeholders["folder"] == "Backups/Haus 1"
    assert _paths(fake_client) == before  # not even the subfolder was created
    assert fake_client.files[backup.uuid] == backup
    assert fake_client.trashed == []

    for sibling in ("Backups/Haus 2", "Backups/Haus 10", "Backups", "Haus 1"):
        result = await upload(sibling)
        assert result["files"][0]["path"] == f"{sibling}/x.tar"
