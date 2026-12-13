# XGIMI Titan PJLink

> Credit to the Home Assistant community post
> [Xgimi Titan Noir PJLink functionality is broken](https://community.home-assistant.io/t/xgimi-titan-noir-pjlink-functionality-is-broken/1039406)
> for documenting the PJLink issue and workaround that inspired this integration.

A small, local Home Assistant integration for **XGIMI Titan projector power
control**. It provides one dashboard switch per projector, configured in the UI.
It sends only PJLink Class 1 `POWR` commands and never performs input discovery.

The initial target is the **XGIMI TITAN Noir Max**. Hardware compatibility,
including wake from standby, still needs verification. Version 0.1.0 is prepared
for testing; it is not a hardware-validated release.

## Requirements

- Home Assistant **2026.10.4 or newer**.
- A projector reachable from Home Assistant over TCP, normally on port **4352**.
- PJLink enabled, with PJLink authentication disabled.
- For network power on, the projector must keep PJLink accessible in standby.

The integration adds no Python dependencies. It runs inside Home Assistant using
its existing APIs and Python's standard library.

## Installation

### HACS

1. In HACS, open **Custom repositories** from the menu.
2. Add `https://github.com/kilianyp/xgimi-titan-pjlink`, category **Integration**.
3. Find **XGIMI Titan PJLink** and download it.
4. Restart Home Assistant.

The repository is intended for HACS custom repositories; inclusion in HACS's
default catalog is a separate process.

### Manual installation

1. Copy `custom_components/xgimi_titan_pjlink` into your Home Assistant
   configuration directory's `custom_components` folder.
2. Restart Home Assistant.

The resulting path should be
`<config>/custom_components/xgimi_titan_pjlink/manifest.json`.

## Configuration

Open **Settings → Devices & services → Add integration → XGIMI Titan PJLink**.

| Setting | Default | Description |
| --- | --- | --- |
| Projector name | Titan Noir Max | Name used for the device and switch |
| IP address or hostname | Required | Local address, without a URL or port |
| Port | 4352 | PJLink TCP port |
| Polling interval | 10 seconds | From 1 to 3600 seconds |

Setup queries the actual power state before saving the configuration. Add the
integration again for each additional projector. The same hostname and port
cannot be added twice. Hostname aliases and IP addresses are distinct endpoints;
use one consistent address for each projector. A DHCP reservation is recommended.

The default entity is `switch.titan_noir_max_power`. Add this switch to your
dashboard or use Home Assistant's standard `switch.turn_on` and `switch.turn_off`
actions in automations. You can rename the device and entity in Home Assistant.

To change the polling interval after setup, open **Settings → Devices & services
→ XGIMI Titan PJLink → Configure**. The form shows the current interval and
accepts values from 1 to 3600 seconds. Saving automatically reloads the integration
with the new interval and retains the existing device, switch, and entity ID.

To change the IP address or port, remove and add the integration again.

## State and reliability

| PJLink state | Meaning | Switch |
| --- | --- | --- |
| 0 | Standby | Off |
| 1 | Running | On |
| 2 | Cooling down | Off |
| 3 | Warming up | On |
| Timeout, connection failure, or invalid response | State cannot be confirmed | Unavailable |

Only queried states are shown. An `OK` acknowledgement does not change the switch
by itself. After a successful power command, state is queried immediately. The
integration then polls every two seconds while warming or cooling, and for up to
60 seconds while waiting for the requested transition to begin. A configured
interval shorter than two seconds is respected.

Changes made with the physical remote appear on the next poll. Failed connections
recover automatically through normal polling. If the projector is unreachable
when Home Assistant starts, setup retries automatically. A reload obtains fresh
state, and unloading stops polling. Requests to each projector are serialized,
use carriage-return framing, and have a five-second network timeout.

## Limitations and troubleshooting

- **Standby wake is unverified.** If the projector shuts down its network
  interface in standby, PJLink cannot turn it on. The switch becomes unavailable
  rather than claiming that a timeout means off. Bluetooth wake is outside this
  version's scope.
- **Authentication is unsupported.** Setup shows a specific error when PJLink
  authentication is required. Disable it in the projector's PJLink settings to
  use this integration.
- **No input commands.** The community reports malformed input discovery on Titan
  firmware 1.33.4. This integration avoids the command entirely. It does not
  provide input switching, volume control, or other projector features.
- **Command rejected:** PJLink `ERR1` means unsupported command, `ERR2` invalid
  parameter, `ERR3` temporarily unavailable, and `ERR4` a projector failure. These
  are surfaced as action errors. An explicit rejection preserves the last
  confirmed switch state.
- **Cannot connect:** verify the address, PJLink setting, port, firewall, and
  connectivity from the Home Assistant host. Turn the projector on manually for
  the initial setup if necessary.

To remove the integration, delete its entry under **Settings → Devices &
services**, then remove it through HACS or delete its custom component folder.

## Development

Use Python **3.14.2 or newer** and [uv](https://docs.astral.sh/uv/).

```sh
uv sync --frozen
uv run --frozen ruff check .
uv run --frozen ruff format --check .
uv run --frozen pytest -q --cov --cov-report=term-missing
```

The tests use Home Assistant 2026.10.4, its custom-component test fixtures, and a
loopback TCP projector simulator. Test dependencies are development-only and are
not installed by Home Assistant. Tests block external network access. GitHub
Actions run tests, lint, formatting, hassfest, and HACS validation.

Before publishing a hardware-validated release, check the following on a real
TITAN Noir Max:

- [ ] Install through a HACS custom repository and configure through the UI.
- [ ] Turn off, wait for standby, and wake over PJLink.
- [ ] Confirm remote-control changes appear in Home Assistant.
- [ ] Disconnect the network: the switch becomes unavailable.
- [ ] Restore the network: the switch recovers automatically.
- [ ] Restart Home Assistant and reload the integration: actual state returns.

## References

- [Reported Titan PJLink issue](https://community.home-assistant.io/t/xgimi-titan-noir-pjlink-functionality-is-broken/1039406)
- [Home Assistant coordinator architecture](https://developers.home-assistant.io/docs/integration_fetching_data/)
- [HACS integration requirements](https://hacs.xyz/docs/publish/integration/)

MIT licensed. This is an independent community integration, unaffiliated with
XGIMI. The included projector icon is an original generic illustration.
