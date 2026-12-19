"""The error paths of the config flow: every one must lead back to a form.

A flow that ends in an unhandled error leaves the user with "Unknown error"
and, for a login, with a failed attempt that counts towards Internxt's lock.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from custom_components.internxt.aiointernxt import (
    InternxtConnectionError,
    InternxtError,
)
from custom_components.internxt.const import CONF_FOLDER_NAME, DEFAULT_FOLDER_NAME

from .common import MockConfigEntry
from .conftest import EMAIL, PASSWORD, FakeClient
from .test_backup_folder import _entry, _login, _reconfigure
from .test_config_flow import _start


@pytest.fixture
def no_setup():
    with patch("custom_components.internxt.async_setup_entry", return_value=True):
        yield


@pytest.mark.parametrize(
    ("error", "key"),
    [
        (InternxtConnectionError("down"), "cannot_connect"),
        (InternxtError("odd answer"), "unknown"),
    ],
)
async def test_error_before_the_login_attempt(
    hass: HomeAssistant, fake_client: FakeClient, error: Exception, key: str
) -> None:
    """Reading whether 2FA is on fails: no login attempt is made, the form stays."""
    result = await _start(hass)
    login = AsyncMock(wraps=fake_client.login)
    with (
        patch.object(fake_client, "security_details", AsyncMock(side_effect=error)),
        patch.object(fake_client, "login", login),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"email": EMAIL, "password": PASSWORD}
        )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {"base": key}
    login.assert_not_called()

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"email": EMAIL, "password": PASSWORD}
    )
    assert result["step_id"] == "folder"


async def test_unexpected_login_error(
    hass: HomeAssistant, fake_client: FakeClient
) -> None:
    fake_client.login_error = InternxtError("odd answer")
    result = await _start(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"email": EMAIL, "password": PASSWORD}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "unknown"}


async def test_wrong_password_with_two_factor_asks_for_the_password_again(
    hass: HomeAssistant, fake_client: FakeClient
) -> None:
    """The code was right, the password was not: back to where it is entered."""
    fake_client.two_factor = True
    result = await _start(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"email": EMAIL, "password": "nope"}
    )
    assert result["step_id"] == "two_factor"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"code": "123456"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {"base": "invalid_auth"}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"email": EMAIL, "password": PASSWORD}
    )
    assert result["step_id"] == "two_factor"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"code": "123456"}
    )
    assert result["step_id"] == "folder"


async def test_wrong_password_with_two_factor_during_reauth(
    hass: HomeAssistant, fake_client: FakeClient, config_entry: MockConfigEntry
) -> None:
    fake_client.two_factor = True
    config_entry.add_to_hass(hass)
    result = await config_entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"password": "nope"}
    )
    assert result["step_id"] == "two_factor"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"code": "123456"}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_confirm"
    assert result["errors"] == {"base": "invalid_auth"}


async def test_connection_test_file_comes_back_different(
    hass: HomeAssistant, fake_client: FakeClient, no_setup: None
) -> None:
    """The round trip returns other bytes: setup stops, the test file is removed."""
    result = await _login(hass)
    with patch.object(fake_client, "download_bytes", AsyncMock(return_value=b"x")):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_FOLDER_NAME: DEFAULT_FOLDER_NAME}
        )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "folder"
    assert result["errors"] == {"base": "preflight_failed"}
    assert fake_client.files == {}
    assert len(fake_client.deleted) == 1

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_FOLDER_NAME: DEFAULT_FOLDER_NAME}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_reconfigure_reports_a_folder_internxt_refuses(
    hass: HomeAssistant, loaded: MockConfigEntry, fake_client: FakeClient
) -> None:
    fake_client.ensure_folder_error = InternxtError("HTTP 400: bad name")
    result = await _reconfigure(hass, loaded, "Backups/Haus 1")
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "folder_failed"}
    assert loaded.data[CONF_FOLDER_NAME] == DEFAULT_FOLDER_NAME

    fake_client.ensure_folder_error = None
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_FOLDER_NAME: "Backups/Haus 1"}
    )
    assert result["reason"] == "reconfigure_successful"


async def test_reconfigure_repairs_an_invalid_stored_folder(
    hass: HomeAssistant, fake_client: FakeClient
) -> None:
    """An entry that cannot load because of its folder is fixed by Reconfigure."""
    entry = _entry("a/../b")
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_ERROR

    result = await _reconfigure(hass, entry, "Backups")
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    await hass.async_block_till_done(wait_background_tasks=True)
    assert entry.data[CONF_FOLDER_NAME] == "Backups"
    assert entry.state is ConfigEntryState.LOADED
