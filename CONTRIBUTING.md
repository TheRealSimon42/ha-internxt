# Contributing

Pull requests are welcome. Want to help long-term? Open a [maintainer issue](../../issues/new?template=maintainer.yml).

## Layout

- `aiointernxt/`: async client for Internxt Drive (no Home Assistant code). Tests run against a local fake of the Internxt API.
- `custom_components/internxt/`: the integration. It ships a copy of `aiointernxt` until the library is on PyPI; after changing the library run `scripts/sync_lib.sh`.
- `tests/`: integration tests with `pytest-homeassistant` (Home Assistant 2026.11+) or `pytest-homeassistant-custom-component` (older); `tests/common.py` picks whichever is installed.
- `poc/poc.py`: end-to-end check against a real account (asks for credentials, stores none).

## Ground rules

- **Never retry logins automatically.** Internxt locks an account after 10 failed attempts, wrong 2FA codes included.
- **Only the CLI login endpoint.** Third-party access is limited to Internxt Ultimate and Pro Business; working around that limit would break Internxt's terms.
- **No secrets in logs, errors or diagnostics** (password, token, mnemonic, presigned URLs).
- **Keep memory flat.** Backups can be many GB and many users run Home Assistant on a Raspberry Pi; stream, don't buffer.
- New behaviour comes with a test. Both test suites must stay green:

```bash
python3 -m venv .venv && .venv/bin/pip install aiohttp cryptography pytest pytest-asyncio pytest-timeout
(cd aiointernxt && ../.venv/bin/pip install -e . && ../.venv/bin/python -m pytest)
python3 -m venv .venv-ha && .venv-ha/bin/pip install "pytest-homeassistant==2026.11.2"
.venv-ha/bin/python -m pytest
```

CI runs the integration tests on the oldest Home Assistant that `hacs.json` declares, on two pinned releases and on the newest one from PyPI, betas included. If you raise the minimum in `hacs.json`, change the first leg in `.github/workflows/tests.yaml` with it; `tests/test_min_ha_version_tested.py` fails otherwise. A red `latest` leg on an untouched branch means a new Home Assistant changed something, which is what that leg is for.

When Internxt changes something, [internxt/rclone-adapter](https://github.com/internxt/rclone-adapter) usually follows first; it is the reference this client was ported from.
