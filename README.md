# XGIMI Titan

> Credit to the Home Assistant community post
> [Xgimi Titan Noir PJLink functionality is broken](https://community.home-assistant.io/t/xgimi-titan-noir-pjlink-functionality-is-broken/1039406)
> for documenting the PJLink issue and workaround that inspired this integration.

Local Home Assistant integration for the **XGIMI TITAN Noir Max**, with two modes:

- **PJLink power control:** one power switch, with configurable polling. Sends
  only PJLink Class 1 `POWR` commands and never performs input discovery.
- **Bluetooth feasibility test (experimental):** checks whether your local
  Home Assistant Bluetooth adapter can advertise and pair as a HID remote.
  A manual **Test down arrow** button checks whether the projector receives an
  actual HID key. **No wake or power commands are provided.**

**v0.2.0-beta.5 is a hardware feasibility build.** Pairing, bonding and HID
subscriptions have been observed on user hardware, but the manual navigation
test has failed. Working remote control remains unverified. Bluetooth power
control will follow only if the Home Assistant OS/BlueZ/adapter test succeeds.

PJLink enabled on the projector can keep its fans running in active standby.
The Bluetooth work aims to allow the same silent deep standby as the physical
remote, with PJLink and Serial Port Control disabled.

## Installation

Requires **Home Assistant 2026.10.4 or newer**. Automated integration tests use
2026.10.4; hardware compatibility remains unverified.

### HACS

1. Open HACS → menu → **Custom repositories**.
2. Add `https://github.com/kilianyp/xgimi-titan-pjlink`, category **Integration**.
3. Find **XGIMI Titan**, formerly named XGIMI Titan PJLink.
4. For the Bluetooth test, enable **Show beta versions** in the repository's
   download controls and select **v0.2.0-beta.5**.
5. Download and restart Home Assistant.

Existing PJLink entries keep their configuration and entity IDs. The repository
and component folder retain their original names, so this is an update to the
same HACS integration.

### Manual installation

Download the release ZIP, then copy its
`custom_components/xgimi_titan_pjlink` folder into your Home Assistant
configuration directory's `custom_components` folder and restart Home Assistant.
The resulting path is
`<config>/custom_components/xgimi_titan_pjlink/manifest.json`.

The `dbus-fast` dependency is installed automatically by Home Assistant. Operation
is local, with no external service or cloud account.

## Run the Bluetooth feasibility test

This mode requires a **local BlueZ adapter exposed to Home Assistant Core**.
For Home Assistant OS under Proxmox, pass the USB adapter through to the HA OS
VM. A remote ESPHome Bluetooth proxy cannot host this GATT server. The test does
not require an IP address, YAML, an add-on, or operating system modifications.

### Establish your baseline

1. Disable **PJLink** and **Serial Port Control** on the projector.
2. Shut down using the original remote and confirm that the fans stop after
   normal cooling. Measure standby consumption if you have an energy monitor.
3. Check whether your existing XGIMI integration can wake the projector from
   that state. Its wake function can remain in use during this experiment.
4. Record projector firmware, HA Core, HA OS, BlueZ version if available, and
   Bluetooth adapter model. Downloaded diagnostics include the HA Core version
   and adapter capabilities. BlueZ does not expose its daemon version through
   these D-Bus interfaces; the test leaves that value unknown.

### Pair and observe

1. Turn the projector on with its original remote.
2. Open **Settings → Devices & services → Add integration → XGIMI Titan**.
3. Choose **Bluetooth feasibility test (experimental)**. Enter the projector's
   **Bluetooth MAC address**, a test name, and the local adapter, normally
   `hci0`. Use the adapter shown by Home Assistant's Bluetooth integration or
   its diagnostics if you have multiple adapters.
4. Open the new device and press **Start test**. Setup alone never advertises.
5. Within **two minutes**, open the projector's Bluetooth accessory settings,
   discover **HA Titan Remote**, and select it. Keep the original remote paired.
6. Observe **Test status** and **HID ready** in Home Assistant. Keep the existing
   bond if pairing already succeeded. Check that the physical remote and your
   other Bluetooth integrations still work.
7. While HID ready is on, open a projector menu with multiple entries and place
   the highlight above its bottom item. Press **Test down arrow** in HA and
   observe whether the highlight moves down. This sends one 100 ms keyboard Down
   report followed by key release. It does not select an item or send power.
8. Press **Stop test**, or let the window expire. Download diagnostics from the
   Bluetooth test entry's menu under **Settings → Devices & services**.

The test registers HID, Device Information, and Battery services using the
captured Titan report map and PnP identity. Its battery characteristic is a fixed
100% value for the virtual remote, not a reading from the projector or remote.
It retains the adapter's own Bluetooth address. After its first successful
inspection, adapter selection follows that hardware address across `hci` number
changes.

### Interpret the result

| Observation | Meaning |
| --- | --- |
| Ready to test | Adapter inspection succeeded; press Start test |
| Advertising | BlueZ accepted GATT and advertisement registration; discovery still needs checking on the projector |
| Pairing with projector | An explicit BlueZ pairing request is pending; this does not yet confirm a bond |
| Projector connected | BlueZ sees the configured projector connected; HID readiness is not yet established |
| HID ready | Target is connected, paired and bonded, has accessed the test GATT server, both reports have notification subscriptions, and no other device is connected on that adapter |
| Test window ended / Stopped | This test's GATT objects and advertisement have been removed |
| Adapter unavailable / Test failed | Download diagnostics for the capability, permission, registration, or connection error |

**HID ready is a feasibility observation, not proof of working keys or projector
power state.** If the projector's accessory menu says disconnected while HA says
HID ready, the manual navigation test checks whether input actually arrives.
`navigation_test.result: queued` means press/release notifications were queued;
only the observed menu movement confirms the projector acted on them. A failed
movement can also reflect an unsuitable menu/focus position, so use a menu where
the physical remote's Down key visibly moves the highlight.

BlueZ's notification subscription callbacks do not identify their
peer. The test therefore withholds HID readiness while any other device is
connected on the selected adapter. An unrelated connection can produce a
conservative negative result even if the projector is subscribed.

Start test registers a temporary **NoInputNoOutput pairing agent** and opens a
bounded pairing window. When the configured projector connects, the integration
makes **one explicit BlueZ `Device1.Pair` request per test window** on that
existing connection. BlueZ uses this application's agent for its own request.
The agent accepts Just Works authorization only for that projector and window;
service authorization is limited to HID. PIN entry, passkey display and numeric
confirmation are rejected with a diagnostic event, rather than automatically
confirmed. PINs, passkeys and bond keys are never included in the export.

The integration never calls `RequestDefaultAgent`. BlueZ keeps an existing
default agent; if none exists, BlueZ can automatically select the registered
test agent as its temporary default. That agent rejects other devices. It is
unregistered when the test ends. The integration does not trust devices, remove
bonds, stop scanning, reset the controller, or unregister another application's
advertisements.

If the adapter is initially non-pairable, Start test sets a **120-second BlueZ
pairable timeout** before enabling incoming pairing. Stop, timeout, reload and
HA shutdown close that window and restore the previous timeout. BlueZ's timer
bounds incoming pairing if HA exits unexpectedly. An already-pairable adapter is
left under its existing settings. Restoration checks the BlueZ service owner,
adapter identity and timeout; changed hardware or policy is reported instead of
overwritten. If pairing cannot be closed, cleanup leaves the finite timeout.

A successful Pair method return is separate from observing `Paired`, `Bonded`
and both HID subscriptions. Already-bonded peers do not receive another Pair
request. `InProgress` and `AlreadyExists` are recorded without retrying or
cancelling another client's pairing. Other BlueZ errors preserve their exact
D-Bus error name and a redacted message. The local Pair wait is bounded to 30
seconds or the remaining test window. A local timeout does not establish that
the projector is unpaired: the test continues observing properties without
repeating Pair.

The manual navigation key requires a fresh connected/bonded target observation,
live HID subscriptions and no other connected adapter peers. Key tests are
serialized. Cancellation attempts key release; if the link or subscriptions
change, a skipped release is recorded. The cached report value is reset so a
later reconnect cannot read a stale key-down. Cleanup waits for an in-flight tap
to finish before removing services. Queued notifications are not delivery
confirmation; verify the menu movement on the projector.

Cleanup closes this application's D-Bus connection, allowing
BlueZ to dispose of a pending pairing request owned by that connection.

Beta 5 adds a bounded GATT operation trace to investigate failed navigation
despite HID subscriptions. It records the actual LE or BR/EDR transport reported
by BlueZ, characteristic/descriptor reads, and accepted or rejected protocol mode
and control-point writes. It leaves the advertised profile and key reports
unchanged. Keep an existing bond when updating; Start test, try one Down key in
a suitable menu, then download diagnostics.

Beta 4 added the manual navigation test, subscription transition events and a
retained last-active snapshot. Beta 3 added explicit bonding and application-agent
authorization. Beta 2 added the bounded adapter pairing window; beta 1 could
advertise and accept a connection while incoming pairing was disabled.

During the window, authenticated BlueZ device signals record short connections
and trigger bonding immediately. A two-second refresh also checks service and
adapter availability and subscription observations. There is no Bluetooth polling
or automatic advertising after the test ends or Home Assistant restarts.
A BlueZ restart, adapter loss, or D-Bus failure
ends the test and requires another manual Start test. Only one Titan test may use
an adapter at a time; a full advertising slot fails explicitly without evicting
another integration.

Diagnostics redact configured names, hostnames, Bluetooth addresses and BlueZ
device paths. They contain capabilities, live registration/connection flags,
checks observed during the window, and errors; no bonding keys or list of paired
devices is exported. `checks_observed` retains individual pairing, target GATT access, and keyboard
and consumer subscription milestones after the window ends, while live
registration and HID readiness flags return to false. `bluetooth_events` retains
up to 64 ordered events with elapsed milliseconds, including connection/bond
changes, Pair outcomes and agent callbacks. `bluez_errors` retains the operation,
D-Bus error name and redacted message. `bonding_status` and `bonding_attempts`
summarize the explicit request. `last_active_observation` retains the last
connection/subscription state and elapsed time before cleanup, while `end_reason`
records stopped, expired or failed test cleanup. This distinguishes a final false
flag caused by cleanup from an observed disconnect. Polling observations also
record connection transitions, and HID subscription losses are included in the
event history. `navigation_test` records queued press/release and action errors;
it does not claim delivery confirmation. `gatt_operations` retains up to 64
reads/writes with UUID, target-match flag, transport, offset, length and D-Bus
result. Only public HID Information, PnP ID and Report Reference metadata and
single-byte protocol/control modes are included as hex; input report payloads
and arbitrary client writes are excluded. `gatt_operations_dropped` counts
overflow, and `att_links_observed` lists the transports BlueZ reported for the
configured target. Reads served by BlueZ itself, such as its own Device
Information service, do not reach this application's trace. `pairing_window_opened`
reports whether this test enabled adapter pairing; `pairing_settings_restored`
reports cleanup of those settings (null when no change was required).

### What to report

Send the downloaded diagnostics together with:

- Projector firmware, HA OS and BlueZ versions where available, adapter model.
- Whether **HA Titan Remote** appeared and pairing completed.
- Whether **HID ready** appeared during the window.
- Whether **Test down arrow** moved a menu highlight, and whether the projector
  still labelled the remote disconnected at that time.
- Whether the original remote and normal HA Bluetooth devices kept working.
- Whether the physical remote baseline produced silent standby with PJLink and
  Serial Port Control disabled.

Successful registration alone does not pass the hardware gate. Discovery,
projector pairing, incoming connection, subscriptions, and scanning coexistence
must all be verified before implementing power commands. If this adapter cannot
support the required roles concurrently, the next options are a dedicated USB
Bluetooth adapter or an ESP32 backend. No extra hardware is required for this
initial test.

### Rollback

Stop the test and remove only its Bluetooth test entry. To revert the component,
select the previous version in HACS or restore the previous component folder,
then restart Home Assistant. Existing PJLink entries can remain configured.
Keep projector PJLink disabled if enabling it causes unwanted standby fan noise.
A bond created by the test is owned by BlueZ; removing the integration does not
delete it. You can forget **HA Titan Remote** in the projector's accessory menu.

## PJLink power control

Requires a projector reachable from Home Assistant over TCP, normally port
**4352**, with PJLink enabled and authentication disabled. For network power on,
PJLink must remain accessible in standby. This can prevent silent deep standby
on Titan firmware, independently of the polling interval.

Open **Settings → Devices & services → Add integration → XGIMI Titan** and
choose **PJLink power control**.

| Setting | Default | Description |
| --- | --- | --- |
| Projector name | Titan Noir Max | Name used for the device and switch |
| IP address or hostname | Required | Local address, without a URL or port |
| Port | 4352 | PJLink TCP port |
| Polling interval | 10 seconds | From 1 to 3600 seconds |

Setup queries the actual power state before saving. Add the integration again
for each additional projector. The same hostname and port cannot be added twice.
Use one consistent address per projector; a DHCP reservation is recommended.

The default entity is `switch.titan_noir_max_power`. Use standard
`switch.turn_on` and `switch.turn_off` actions in automations. Rename the device
and entity through Home Assistant as desired.

Change polling under **Settings → Devices & services → XGIMI Titan → Configure**
on the PJLink entry. Saving reloads it and retains the device, switch and entity
ID. To change the IP address or port, remove and add that entry again.

| PJLink state | Meaning | Switch |
| --- | --- | --- |
| 0 | Standby | Off |
| 1 | Running | On |
| 2 | Cooling down | Off |
| 3 | Warming up | On |
| Timeout, connection failure, or invalid response | State cannot be confirmed | Unavailable |

An `OK` acknowledgement does not change the switch by itself. After a successful
command, power is queried immediately. The integration polls every two seconds
while warming or cooling, and for up to 60 seconds while waiting for the requested
transition to begin. A configured interval shorter than two seconds is respected.

Physical remote changes appear on the next poll. Failed connections recover
through normal polling; unreachable startup retries automatically. Reload obtains
fresh state and unload stops polling. Requests are serialized, use
carriage-return framing and have a five-second timeout.

PJLink authentication is unsupported. Input switching, volume and other PJLink
features are not exposed. `ERR1` means unsupported command, `ERR2` invalid
parameter, `ERR3` temporarily unavailable, and `ERR4` projector failure; these
appear as action errors and preserve the last confirmed state.

## Development and protocol credits

Use Python **3.14.2 or newer** and [uv](https://docs.astral.sh/uv/).

```sh
uv sync --frozen
uv run --frozen ruff check .
uv run --frozen ruff format --check .
uv run --frozen pytest -q --cov --cov-report=term-missing
```

Tests use Home Assistant 2026.10.4, a loopback PJLink server and mocked BlueZ
D-Bus services. They check setup, entities, permissions, subscriptions, adapter
identity, exclusive adapter use, bounded cleanup, cancellation, reload and
redaction. Tests block external network access. GitHub Actions also run hassfest
and HACS validation. Passing automated tests does not establish physical Bluetooth
compatibility or silent standby.

Bluetooth protocol research is credited to:

- [mrmachine/esp32-remote](https://github.com/mrmachine/esp32-remote), especially
  the [Titan profile](https://github.com/mrmachine/esp32-remote/blob/main/docs/xgimi-titan-noir-profile.md)
  and [power/pairing research](https://github.com/mrmachine/esp32-remote/blob/main/docs/xgimi-power-and-pairing.md).
- [manymuch/Xgimi-4-Home-Assistant](https://github.com/manymuch/Xgimi-4-Home-Assistant)
  for the wake protocol reference; wake transmission is not in this feasibility build.
- [BlueZ D-Bus API documentation](https://github.com/bluez/bluez/tree/master/doc),
  including the Device1 Pair and Agent1 interfaces for the native bonding flow.

The GATT implementation was written independently from the documented API and
captured protocol facts; no GPL implementation code was incorporated. This
repository remains MIT licensed. It is an independent community integration,
unaffiliated with XGIMI. The projector icon is an original generic illustration.
