# Running the bridge checks

Run commands from the repository root. [Validate](../.github/workflows/validate.yml) lists the versions used on GitHub.

To run the Python lint checks locally, install `ruff==0.16.8` in a development environment and run `python -m ruff check custom_components scripts tests_ha tests_core tests_shared`.

## Home Assistant contracts

Use a separate Linux Python 3.14 virtual environment for each row in the CI matrix. Install the three package pins together. `habluetooth` must match the Bluetooth manifest of that Core version for the pytest fixtures to load.

```sh
python -m pip install homeassistant==2026.8.0 pytest-homeassistant-custom-component==0.13.354 habluetooth==6.26.5
python -m pip check
python -m pytest -q tests_ha -o asyncio_mode=auto -o asyncio_default_fixture_loop_scope=function
```

## Live Core and browser checks

Use a fresh Linux Python 3.14 virtual environment without the pytest plugin. On a disposable Ubuntu runner, install the browser dependencies with `--with-deps`. Omit that option if the libraries are already installed.

```sh
python -m pip install -r tests_core/requirements.txt
python -m pip check
python -m playwright install --with-deps --only-shell chromium firefox webkit
python tests_core/smoke.py --history --browser --shell
```

The script copies the integration into a temporary directory, starts Core on loopback and uses disposable credentials and synthetic readings. It needs no running Home Assistant installation, real device or Cloud subscription. Run without options for the basic setup, POST, reload and removal check. Add any of these options for more coverage.

- `--history` verifies that Recorder stores timestamps and omits the large attribute value.
- `--browser` exercises the installed panel in Chromium, Firefox and WebKit through a test page connected to the real Home Assistant WebSocket. It checks text contrast for the primary and source settings actions in light and dark themes. It covers all three setup methods, custom timeouts, missing fields, draft recovery, keyboard navigation, entity editing and search, copying URLs and entity IDs, JSON testing, multiple admins and narrow screens. It also checks module loading after an upgrade, clock differences, long numeric text and focus when a new reading resolves a warning.
- `--shell` loads the Home Assistant dashboard in Chromium, including the mobile sidebar, first-screen readings and setup choices at 360 px, entity details, re-enabling a disabled sensor, JSON testing, live capture, webhook feedback and removal. Set `BRIDGE_SCREENSHOTS` to an output directory for screenshots of synthetic data.

## JavaScript and sender checks

Use Node 22.12 or later, Python 3, Bash, curl, PowerShell 7 and PHP CLI with the curl extension. The last check runs generated examples against a temporary loopback HTTP server. Use `--curl-only` to run the Bash subset.

```sh
node tests_js/test_panel.mjs
node tests_js/test_editor.mjs
python tests_shared/check_senders.py
```
