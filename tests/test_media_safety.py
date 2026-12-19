"""What the media source must not hand to a browser."""

from __future__ import annotations

from pathlib import Path

import pytest
from homeassistant.components.media_source import (
    URI_SCHEME,
    Unresolvable,
    async_browse_media,
    async_resolve_media,
)
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component

from custom_components.internxt.const import DOMAIN, MEDIA_VIEW_URL

from .common import MockConfigEntry
from .conftest import FakeClient
from .test_extras import _upload

SVG = b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'


@pytest.mark.parametrize("name", ["drawing.svg", "DRAWING.SVG", "drawing.svgz"])
async def test_svg_is_neither_listed_nor_served(
    hass: HomeAssistant,
    loaded: MockConfigEntry,
    fake_client: FakeClient,
    tmp_path: Path,
    hass_client,
    name: str,
) -> None:
    """An SVG opened as a page runs its scripts with access to Home Assistant."""
    assert await async_setup_component(hass, "media_source", {})
    (tmp_path / name).write_bytes(SVG)
    (tmp_path / "photo.png").write_bytes(b"\x89PNG")
    await _upload(
        hass,
        loaded,
        [str(tmp_path / name), str(tmp_path / "photo.png")],
        destination_folder="Medien",
    )
    svg = next(f for f in fake_client.files.values() if f.name == name)

    root = await async_browse_media(hass, f"{URI_SCHEME}{DOMAIN}")
    folder = next(c for c in root.children if c.title == "Medien")
    browsed = await async_browse_media(hass, folder.media_content_id)
    assert [c.title for c in browsed.children] == ["photo.png"]

    with pytest.raises(Unresolvable):
        await async_resolve_media(
            hass, f"{URI_SCHEME}{DOMAIN}/{loaded.entry_id}/i/{svg.uuid}/{name}", None
        )

    client = await hass_client()
    for shown_as in ("media.svg", "media.png"):
        response = await client.get(
            f"{MEDIA_VIEW_URL}/{loaded.entry_id}/{svg.uuid}/{shown_as}"
        )
        assert response.status == 404


async def test_media_is_served_as_its_type_only(
    hass: HomeAssistant,
    loaded: MockConfigEntry,
    fake_client: FakeClient,
    tmp_path: Path,
    hass_client,
) -> None:
    """A file with a media name and other content must not be sniffed into a page.

    Home Assistant adds the header only after the handler returns; a stream has
    sent its headers by then, so the view sets it itself.
    """
    assert await async_setup_component(hass, "media_source", {})
    (tmp_path / "photo.png").write_bytes(b"<html><script>alert(1)</script></html>")
    await _upload(hass, loaded, [str(tmp_path / "photo.png")])
    file = next(f for f in fake_client.files.values() if f.name == "photo.png")
    await async_browse_media(hass, f"{URI_SCHEME}{DOMAIN}")  # registers the view

    client = await hass_client()
    url = f"{MEDIA_VIEW_URL}/{loaded.entry_id}/{file.uuid}/media.png"
    for response in (
        await client.get(url),
        await client.get(url, headers={"Range": "bytes=0-9"}),
        await client.head(url),
    ):
        assert response.status in (200, 206)
        assert response.headers["Content-Type"] == "image/png"
        assert response.headers["X-Content-Type-Options"] == "nosniff"
