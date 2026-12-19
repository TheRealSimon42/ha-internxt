"""Home Assistant says so when an integration uses something it is retiring. Listen.

When a custom integration calls a deprecated API, Home Assistant logs a report
that names the integration and the release in which the call stops working, and
asks the user to open a bug report here:

    Detected that custom integration 'internxt' calls <something>. This will
    stop working in Home Assistant 2027.12.0, please create a bug report at
    https://github.com/TheRealSimon42/ha-internxt/issues

This test uses the integration the way a user does and fails if Home Assistant
reported anything about it. CI also runs the newest Home Assistant, betas
included, so such a report shows up here months before the call breaks for users.

It does not catch an API that is removed without a deprecation period, or code
this walk-through never reaches.
"""

from __future__ import annotations

import logging
import re
from pathlib import Path
from unittest.mock import patch

import pytest
from homeassistant import config_entries
from homeassistant.components.media_source import (
    URI_SCHEME,
    async_browse_media,
    async_resolve_media,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component

from custom_components.internxt.const import DEFAULT_FOLDER_NAME, DOMAIN
from custom_components.internxt.diagnostics import async_get_config_entry_diagnostics

from .conftest import EMAIL, PASSWORD, FakeClient
from .test_extras import _upload as _upload_files
from .test_init_backup import BACKUP, DATA, _agent
from .test_init_backup import _upload as _upload_backup

# Home Assistant words these in a few ways; all of them carry the integration's
# name and one of these phrases.
_REPORT = re.compile(
    r"deprecated|will stop working|is being removed|will be removed|breaks? in",
    re.IGNORECASE,
)


def _reports_about_us(records: list[logging.LogRecord]) -> list[str]:
    return [
        record.getMessage()
        for record in records
        if record.levelno >= logging.WARNING
        # asyncio's warning about a slow task quotes the running test, and this
        # test's own name and path contain both the domain and "deprecated"
        and record.name != "asyncio"
        and DOMAIN in record.getMessage()
        and _REPORT.search(record.getMessage())
    ]


async def test_home_assistant_reports_no_deprecated_usage(
    hass: HomeAssistant,
    fake_client: FakeClient,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Set up, back up, upload, browse, diagnose and unload; then read the log."""
    caplog.set_level(logging.WARNING)
    hass.config.allowlist_external_dirs = {str(tmp_path)}
    with patch("homeassistant.components.backup.is_hassio", return_value=False):
        assert await async_setup_component(hass, "backup", {})
    assert await async_setup_component(hass, "media_source", {})

    # set up through the config flow: login, backup folder, connection test
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"email": EMAIL, "password": PASSWORD}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"folder_name": DEFAULT_FOLDER_NAME}
    )
    entry = result["result"]
    await hass.async_block_till_done(wait_background_tasks=True)
    assert entry.state is ConfigEntryState.LOADED
    sensors = er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
    assert len(sensors) == 4

    # the backup agent
    agent = _agent(hass, entry)
    await _upload_backup(agent)
    assert await agent.async_list_backups() == [BACKUP]
    stream = await agent.async_download_backup(BACKUP.backup_id)
    assert b"".join([chunk async for chunk in stream]) == DATA
    await agent.async_delete_backup(BACKUP.backup_id)

    # the actions and the media source
    photo = tmp_path / "photo.jpg"
    photo.write_bytes(b"image")
    await _upload_files(hass, entry, [str(photo)], destination_folder="Photos")
    root = await async_browse_media(hass, f"{URI_SCHEME}{DOMAIN}")
    folder = next(child for child in root.children if child.title == "Photos")
    files = (await async_browse_media(hass, folder.media_content_id)).children
    assert (await async_resolve_media(hass, files[0].media_content_id, None)).url
    await hass.services.async_call(
        DOMAIN,
        "delete",
        {"config_entry_id": entry.entry_id, "path": ["Photos/photo.jpg"]},
        blocking=True,
        return_response=True,
    )

    await async_get_config_entry_diagnostics(hass, entry)
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()

    reported = _reports_about_us(caplog.records)
    assert not reported, (
        "Home Assistant reported deprecated usage by this integration:\n  - "
        + "\n  - ".join(reported)
        + "\n\nEach message names what to use instead and the release in which the "
        "old call stops working. If the replacement does not exist on the oldest "
        "Home Assistant in hacs.json yet, keep the old call for that version."
    )


def test_the_matcher_recognises_a_real_report() -> None:
    """Guard the guard: a pattern that matches nothing proves nothing."""

    def record(
        message: str, name: str = "homeassistant.helpers.frame"
    ) -> logging.LogRecord:
        return logging.LogRecord(
            name, logging.WARNING, __file__, 1, message, None, None
        )

    report = record(
        f"Detected that custom integration '{DOMAIN}' sets DeviceInfo['model']; "
        "set the attribute instead, which is deprecated. This will stop working "
        "in Home Assistant 2027.12.0, please create a bug report"
    )
    untested = record(
        f"We found a custom integration {DOMAIN} which has not been tested by "
        "Home Assistant"
    )
    slow_task = record(
        f"Executing <Task coro=<test_home_assistant_reports_no_deprecated_usage() "
        f"running at custom_components/{DOMAIN}/x.py>> took 0.2 seconds",
        name="asyncio",
    )
    assert _reports_about_us([report, untested, slow_task]) == [report.getMessage()]
