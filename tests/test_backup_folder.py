"""Tests for the configurable backup folder and the connection test (issues #2, #3)."""

from __future__ import annotations

from unittest.mock import patch

import pytest
from homeassistant import config_entries
from homeassistant.components.backup import async_get_manager
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import ServiceValidationError
from homeassistant.setup import async_setup_component

from custom_components.internxt.aiointernxt import DriveFile, InternxtConnectionError
from custom_components.internxt.const import (
    CONF_FOLDER_NAME,
    CONF_MNEMONIC,
    CONF_TOKEN,
    DEFAULT_FOLDER_NAME,
    DOMAIN,
)
from custom_components.internxt.paths import (
    InvalidFolderPath,
    backup_folder_path,
    clean_folder_path,
    is_inside,
)

from .common import MockConfigEntry
from .conftest import EMAIL, MNEMONIC, PASSWORD, USER, FakeClient
from .test_init_backup import BACKUP, _agent, _upload

OLD_PREFLIGHT_NAME = "ha-internxt-connection-test.txt"


def _paths(fake_client: FakeClient) -> set[str]:
    """Full path of every folder in the fake drive."""
    by_uuid = fake_client.folders

    def path(uuid: str) -> str:
        folder = by_uuid[uuid]
        parent = by_uuid.get(folder.parent_uuid)
        return f"{path(parent.uuid)}/{folder.name}" if parent else folder.name

    return {path(uuid) for uuid in by_uuid}


def _put_file(fake_client: FakeClient, folder_uuid: str, name: str) -> DriveFile:
    plain, _, ext = name.rpartition(".")
    n = len(fake_client.files) + 100
    file = DriveFile(
        uuid=f"file-{n}", file_id=f"{n:024x}", plain_name=plain, type=ext, size=1,
        folder_uuid=folder_uuid, modification_time=None,
    )  # fmt: skip
    fake_client.files[file.uuid] = file
    fake_client.data[file.uuid] = b"x"
    return file


async def _login(hass: HomeAssistant):
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    return await hass.config_entries.flow.async_configure(
        result["flow_id"], {"email": EMAIL, "password": PASSWORD}
    )


def _entry(folder: str | None) -> MockConfigEntry:
    """An entry as the integration stores it; folder None = created before the option."""
    data = {"email": EMAIL, CONF_TOKEN: "token-stored", CONF_MNEMONIC: MNEMONIC}
    if folder is not None:
        data[CONF_FOLDER_NAME] = folder
    return MockConfigEntry(
        domain=DOMAIN,
        title=EMAIL,
        unique_id=USER.uuid,
        data=data,
        entry_id="01JINTERNXTENTRY000000000",
    )


async def _setup(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    with patch("homeassistant.components.backup.is_hassio", return_value=False):
        assert await async_setup_component(hass, "backup", {})
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)


@pytest.fixture
def no_setup():
    with patch("custom_components.internxt.async_setup_entry", return_value=True):
        yield


# ------------------------------------------------------------------ path helpers


@pytest.mark.parametrize(
    ("raw", "clean"),
    [
        ("Home Assistant Backups", "Home Assistant Backups"),
        ("Backups/Haus 1", "Backups/Haus 1"),
        ("  /Backups\\ Haus 1 //x/ ", "Backups/Haus 1/x"),
        ("", ""),
        (" / ", ""),
    ],
)
def test_clean_folder_path(raw: str, clean: str) -> None:
    assert clean_folder_path(raw) == clean


@pytest.mark.parametrize("raw", ["..", "a/../b", "./a", "a/./b", "a\\..\\b"])
def test_clean_folder_path_rejects_dots(raw: str) -> None:
    with pytest.raises(InvalidFolderPath):
        clean_folder_path(raw)


def test_backup_folder_path_of_old_and_new_entries() -> None:
    assert backup_folder_path({}) == DEFAULT_FOLDER_NAME  # entry without the value
    assert backup_folder_path({CONF_FOLDER_NAME: DEFAULT_FOLDER_NAME}) == (
        DEFAULT_FOLDER_NAME
    )
    assert backup_folder_path({CONF_FOLDER_NAME: "Backups/Haus 1"}) == "Backups/Haus 1"
    for bad in ("", " / ", "a/../b"):
        with pytest.raises(InvalidFolderPath):
            backup_folder_path({CONF_FOLDER_NAME: bad})


def test_is_inside_compares_whole_parts() -> None:
    folder = "Backups/Haus 1"
    assert is_inside("Backups/Haus 1/x.tar", folder)
    assert is_inside("Backups/Haus 1/sub/deeper/x.tar", folder)
    assert not is_inside("Backups/Haus 2/x.tar", folder)
    assert not is_inside("Backups/Haus 10/x.tar", folder)
    assert not is_inside("Backups/x.tar", folder)
    assert not is_inside("Haus 1/x.tar", folder)
    assert not is_inside("Other/Backups/Haus 1/x.tar", folder)


# ------------------------------------------------------------------ setup flow


async def test_setup_asks_for_folder_before_creating_anything(
    hass: HomeAssistant, fake_client: FakeClient, no_setup: None
) -> None:
    result = await _login(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "folder"
    # the default is suggested, but nothing exists in Internxt yet
    suggested = {
        str(key): key.description["suggested_value"]
        for key in result["data_schema"].schema
        if key.description
    }
    assert suggested == {CONF_FOLDER_NAME: DEFAULT_FOLDER_NAME}
    assert fake_client.folders == {}
    assert fake_client.files == {}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_FOLDER_NAME: " /Backups/Haus 1/ "}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {
        "email": EMAIL,
        CONF_FOLDER_NAME: "Backups/Haus 1",
        CONF_TOKEN: "token-login",
        CONF_MNEMONIC: MNEMONIC,
    }
    # only the chosen path exists, not the default folder
    assert _paths(fake_client) == {"Backups", "Backups/Haus 1"}
    assert fake_client.files == {}  # connection test file is gone again


@pytest.mark.parametrize("raw", ["", "  ", " / ", "..", "Backups/../x"])
async def test_setup_rejects_invalid_folder(
    hass: HomeAssistant, fake_client: FakeClient, no_setup: None, raw: str
) -> None:
    result = await _login(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_FOLDER_NAME: raw}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "folder"
    assert result["errors"] == {"base": "invalid_folder"}
    assert fake_client.folders == {}
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_FOLDER_NAME: "Backups/Haus 1"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_setup_keeps_login_when_folder_test_fails(
    hass: HomeAssistant, fake_client: FakeClient, no_setup: None
) -> None:
    result = await _login(hass)
    fake_client.upload_error_for = ".txt"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_FOLDER_NAME: "Backups/Haus 1"}
    )
    assert result["step_id"] == "folder"
    assert result["errors"] == {"base": "cannot_connect"}
    fake_client.upload_error_for = None
    # no second login needed (a failed login would count towards Internxt's lock)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_FOLDER_NAME: "Backups/Haus 1"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_connection_test_survives_leftover_file_of_another_instance(
    hass: HomeAssistant, fake_client: FakeClient, no_setup: None
) -> None:
    """Issue #3: a second instance sets up while the shared folder already has files.

    The old fixed test file name ended in HTTP 409 (-> "preflight_failed") whenever a
    file of that name was still there.
    """
    folder = await fake_client.ensure_folder("root", DEFAULT_FOLDER_NAME)
    leftover = _put_file(fake_client, folder.uuid, OLD_PREFLIGHT_NAME)
    backup = _put_file(fake_client, folder.uuid, "Automatic_backup_1.tar")

    result = await _login(hass)
    if result["type"] is FlowResultType.FORM and result["step_id"] == "folder":
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_FOLDER_NAME: DEFAULT_FOLDER_NAME}
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY, result.get("errors")
    # nothing of the other instance was touched
    assert set(fake_client.files) == {leftover.uuid, backup.uuid}


async def test_connection_test_uses_a_new_name_every_time(
    hass: HomeAssistant, fake_client: FakeClient, no_setup: None
) -> None:
    names = set()
    for _ in range(3):
        result = await _login(hass)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_FOLDER_NAME: DEFAULT_FOLDER_NAME}
        )
        assert result["type"] is FlowResultType.CREATE_ENTRY
        names.update(fake_client.uploaded_names)
        # the entry is not kept, so the next flow may create the same account again
        for entry in hass.config_entries.async_entries(DOMAIN):
            await hass.config_entries.async_remove(entry.entry_id)
    assert len(names) == 3
    assert all(n.startswith("ha-internxt-connection-test-") for n in names)


async def test_reauth_does_not_ask_for_folder(
    hass: HomeAssistant, fake_client: FakeClient
) -> None:
    config_entry = _entry("Backups/Haus 1")
    config_entry.add_to_hass(hass)
    with patch("custom_components.internxt.async_setup_entry", return_value=True):
        result = await config_entry.start_reauth_flow(hass)
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"password": PASSWORD}
        )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert config_entry.data[CONF_FOLDER_NAME] == "Backups/Haus 1"
    assert fake_client.folders == {}


# ------------------------------------------------------------------ entries


async def test_old_entry_without_folder_value_uses_default(
    hass: HomeAssistant, fake_client: FakeClient
) -> None:
    entry = _entry(None)
    await _setup(hass, entry)
    assert entry.state is ConfigEntryState.LOADED
    assert _paths(fake_client) == {DEFAULT_FOLDER_NAME}
    root_folder = next(iter(fake_client.folders.values()))
    assert root_folder.parent_uuid == USER.root_folder_uuid
    assert entry.runtime_data.folder_uuid == root_folder.uuid


async def test_entry_with_nested_folder_stores_backups_there(
    hass: HomeAssistant, fake_client: FakeClient
) -> None:
    entry = _entry("Backups/Haus 1")
    await _setup(hass, entry)
    assert _paths(fake_client) == {"Backups", "Backups/Haus 1"}
    await _upload(_agent(hass, entry))
    folder_uuid = entry.runtime_data.folder_uuid
    assert fake_client.folders[folder_uuid].name == "Haus 1"
    assert {f.folder_uuid for f in fake_client.files.values()} == {folder_uuid}


async def test_invalid_stored_folder_is_a_setup_error(
    hass: HomeAssistant, fake_client: FakeClient
) -> None:
    entry = _entry("a/../b")
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert fake_client.folders == {}


# ------------------------------------------------------------------ reconfigure


async def _reconfigure(hass: HomeAssistant, entry: MockConfigEntry, raw: str):
    result = await entry.start_reconfigure_flow(hass)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"
    return await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_FOLDER_NAME: raw}
    )


async def test_reconfigure_shows_current_folder(
    hass: HomeAssistant, loaded: MockConfigEntry
) -> None:
    result = await loaded.start_reconfigure_flow(hass)
    suggested = {
        str(key): key.description["suggested_value"]
        for key in result["data_schema"].schema
        if key.description
    }
    assert suggested == {CONF_FOLDER_NAME: DEFAULT_FOLDER_NAME}


async def test_reconfigure_reloads_and_uses_new_folder(
    hass: HomeAssistant, loaded: MockConfigEntry, fake_client: FakeClient
) -> None:
    await _upload(_agent(hass, loaded))
    old_folder = loaded.runtime_data.folder_uuid
    old_files = set(fake_client.files)
    old_runtime = loaded.runtime_data

    result = await _reconfigure(hass, loaded, " Backups / Haus 1 ")
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    await hass.async_block_till_done(wait_background_tasks=True)

    assert loaded.data[CONF_FOLDER_NAME] == "Backups/Haus 1"
    assert loaded.state is ConfigEntryState.LOADED
    assert loaded.runtime_data is not old_runtime  # the entry was reloaded
    new_folder = loaded.runtime_data.folder_uuid
    assert new_folder != old_folder
    assert fake_client.folders[new_folder].name == "Haus 1"
    # existing backups are neither moved nor deleted ...
    assert set(fake_client.files) == old_files
    assert {f.folder_uuid for f in fake_client.files.values()} == {old_folder}
    # ... and the agent now lists the new, empty folder and writes into it
    agent = _agent(hass, loaded)
    assert agent is not None and await agent.async_list_backups() == []
    await _upload(agent)
    new_files = set(fake_client.files) - old_files
    assert len(new_files) == 2
    assert {fake_client.files[u].folder_uuid for u in new_files} == {new_folder}
    assert [b.backup_id for b in await agent.async_list_backups()] == [BACKUP.backup_id]


async def test_reconfigure_back_to_old_folder_finds_old_backups(
    hass: HomeAssistant, loaded: MockConfigEntry, fake_client: FakeClient
) -> None:
    await _upload(_agent(hass, loaded))
    await _reconfigure(hass, loaded, "Elsewhere")
    await hass.async_block_till_done(wait_background_tasks=True)
    await _reconfigure(hass, loaded, DEFAULT_FOLDER_NAME)
    await hass.async_block_till_done(wait_background_tasks=True)
    agent = _agent(hass, loaded)
    assert [b.backup_id for b in await agent.async_list_backups()] == [BACKUP.backup_id]


async def test_reconfigure_same_folder_does_not_reload(
    hass: HomeAssistant, loaded: MockConfigEntry
) -> None:
    runtime = loaded.runtime_data
    result = await _reconfigure(hass, loaded, f" {DEFAULT_FOLDER_NAME}/ ")
    assert result["type"] is FlowResultType.ABORT
    await hass.async_block_till_done()
    assert loaded.runtime_data is runtime


@pytest.mark.parametrize("raw", ["", " / ", "..", "Backups/../x"])
async def test_reconfigure_rejects_invalid_folder(
    hass: HomeAssistant, loaded: MockConfigEntry, fake_client: FakeClient, raw: str
) -> None:
    runtime = loaded.runtime_data
    folders = set(fake_client.folders)
    result = await _reconfigure(hass, loaded, raw)
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "invalid_folder"}
    await hass.async_block_till_done()
    assert loaded.data[CONF_FOLDER_NAME] == DEFAULT_FOLDER_NAME
    assert loaded.runtime_data is runtime
    assert set(fake_client.folders) == folders


async def test_reconfigure_reports_unreachable_internxt(
    hass: HomeAssistant, loaded: MockConfigEntry, fake_client: FakeClient
) -> None:
    fake_client.ensure_folder_error = InternxtConnectionError("down")
    result = await _reconfigure(hass, loaded, "Backups/Haus 1")
    assert result["errors"] == {"base": "cannot_connect"}
    assert loaded.data[CONF_FOLDER_NAME] == DEFAULT_FOLDER_NAME

    fake_client.ensure_folder_error = None
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_FOLDER_NAME: "Backups/Haus 1"}
    )
    assert result["reason"] == "reconfigure_successful"


# ------------------------------------------------------------------ delete protection


async def _delete(hass: HomeAssistant, entry: MockConfigEntry, path: str):
    return await hass.services.async_call(
        DOMAIN,
        "delete",
        {"config_entry_id": entry.entry_id, "path": path},
        blocking=True,
        return_response=True,
    )


async def test_delete_protects_nested_backup_folder_but_not_siblings(
    hass: HomeAssistant, fake_client: FakeClient
) -> None:
    config_entry = _entry("Backups/Haus 1")
    await _setup(hass, config_entry)

    for folder in ("Backups/Haus 1/sub", "Backups/Haus 2", "Backups/Haus 10", "Haus 1"):
        uuid = await fake_client.ensure_folder_path("root", folder)
        _put_file(fake_client, uuid, "x.tar")
    uuid = await fake_client.ensure_folder_path("root", "Backups")
    _put_file(fake_client, uuid, "notes.txt")
    _put_file(fake_client, config_entry.runtime_data.folder_uuid, "x.tar")

    for protected in (
        "Backups/Haus 1/x.tar",
        "/Backups/Haus 1/x.tar",
        "Backups/Haus 1/sub/x.tar",
    ):
        with pytest.raises(ServiceValidationError) as err:
            await _delete(hass, config_entry, protected)
        assert err.value.translation_key == "backup_folder_protected"
        assert err.value.translation_placeholders["folder"] == "Backups/Haus 1"
    assert fake_client.trashed == []

    for sibling in (
        "Backups/Haus 2/x.tar",
        "Backups/Haus 10/x.tar",
        "Backups/notes.txt",
        "Haus 1/x.tar",
    ):
        response = await _delete(hass, config_entry, sibling)
        assert response == {"deleted": [sibling]}
    assert len(fake_client.trashed) == 4


async def test_delete_protects_default_folder_of_old_entry(
    hass: HomeAssistant, fake_client: FakeClient
) -> None:
    entry = _entry(None)
    await _setup(hass, entry)
    with pytest.raises(ServiceValidationError) as err:
        await _delete(hass, entry, f"{DEFAULT_FOLDER_NAME}/x.tar")
    assert err.value.translation_key == "backup_folder_protected"


async def test_protection_follows_reconfigured_folder(
    hass: HomeAssistant, loaded: MockConfigEntry, fake_client: FakeClient
) -> None:
    await _reconfigure(hass, loaded, "Backups/Haus 1")
    await hass.async_block_till_done(wait_background_tasks=True)
    with pytest.raises(ServiceValidationError) as err:
        await _delete(hass, loaded, "Backups/Haus 1/x.tar")
    assert err.value.translation_key == "backup_folder_protected"
    # the former folder is no longer the backup folder
    uuid = await fake_client.ensure_folder_path("root", DEFAULT_FOLDER_NAME)
    _put_file(fake_client, uuid, "old.tar")
    assert await _delete(hass, loaded, f"{DEFAULT_FOLDER_NAME}/old.tar") == {
        "deleted": [f"{DEFAULT_FOLDER_NAME}/old.tar"]
    }


async def test_diagnostics_count_files_of_the_chosen_folder(
    hass: HomeAssistant, loaded: MockConfigEntry, fake_client: FakeClient
) -> None:
    from custom_components.internxt.diagnostics import (
        async_get_config_entry_diagnostics,
    )

    await _upload(_agent(hass, loaded))
    await _reconfigure(hass, loaded, "Backups/Haus 1")
    await hass.async_block_till_done(wait_background_tasks=True)
    diag = await async_get_config_entry_diagnostics(hass, loaded)
    assert diag["entry"]["data"][CONF_FOLDER_NAME] == "Backups/Haus 1"
    assert diag["backup_folder"]["files"] == 0  # the old backups are in the old folder
