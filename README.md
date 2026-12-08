# click-bridge

Use a **Zwift Click v2** (the two-pod controller) for virtual shifting in **MyWhoosh** on a Mac.

click-bridge reads the Click pods over Bluetooth and presents itself to MyWhoosh as an
[OpenBikeControl](https://github.com/OpenBikeControl/openbikecontrol-protocol) controller over
the local network (mDNS + TCP). Your smart trainer pairs with MyWhoosh directly as usual; the
bridge only sends button presses. No cloud, no account, no telemetry, no trainer control.

It comes as a small macOS app with a status window, and as a command line tool.

> Not affiliated with Zwift or MyWhoosh. "Zwift" and "Zwift Click" are trademarks of Zwift, Inc.

## What works

Tested with Zwift Click v2, MyWhoosh 5.7.0 and macOS:

| Click button | Sends | MyWhoosh 5.7.0 |
|---|---|---|
| **+** (right pod) | shift up | works |
| **−** (left pod) | shift down | works |
| ◀ ▶ (left pod) | steer left / right | seems to work |
| ▲ ▼, A, B, Y, Z | nav, select, back, camera, menu | sent, but MyWhoosh does not act on them yet |

Buttons are configurable in [`mapping.toml`](mapping.toml).

**The lock challenge.** About 5 s after connecting, the left pod sends a challenge that the
official Zwift app answers with a reply signed by Zwift's servers. click-bridge never answers it
(forging that reply is deliberately out of scope). In testing the pods kept working anyway; the
count is shown in the app and the log so you can see if that ever changes.

## Requirements

- macOS (the code uses only portable libraries, but only macOS has been tested)
- Python 3.12 or newer
- MyWhoosh 5.7+ on any device in the same network (Mac, iPad, Apple TV, phone)
- Close the Zwift app and Zwift Companion: a Click pod talks to one app at a time

## Install

```bash
git clone https://github.com/MelvinTwoZero/click-bridge.git
cd click-bridge
python3 -m venv .venv && .venv/bin/pip install -e '.[dev]'
```

### The app

```bash
macos/build_app.sh            # builds /Applications/Click Bridge.app
```

Building needs the Xcode command line tools (`xcode-select --install`). The app is a thin
launcher around this folder and its `.venv`: code edits take effect on the next start without
rebuilding. Rebuild only if you move the folder or recreate the venv. Pass another folder to
install elsewhere, e.g. `macos/build_app.sh ~/Applications`.

On first start macOS asks for **Bluetooth** and **local network** access. Allow both.

## Use

1. Start **Click Bridge** and press a button on each pod to wake them. The pod lights in the
   window turn cyan when connected.
2. In MyWhoosh open the device/connection screen, tap the **OpenBikeControl** icon (top right)
   and answer **Yes** to "an OpenBikeControl instance was found…". MyWhoosh remembers it and
   reconnects by itself later.
3. Ride. The window shows every press on the drawn pods, what was sent, and a shift counter.

The window also has buttons to open the current log (in Console), the logs folder and
`mapping.toml`. Pods that drop reconnect on their own; a pod that disconnects has its held
buttons released, so nothing gets stuck.

### Command line

The same bridge without a window:

```bash
.venv/bin/python -m clickbridge serve                 # the bridge
.venv/bin/python -m clickbridge serve --debug         # plus raw frames
.venv/bin/python -m clickbridge serve --only left     # one pod only
.venv/bin/python -m clickbridge serve --demo          # keyboard instead of the Click
.venv/bin/python -m clickbridge scan                  # list Click pods nearby
.venv/bin/python -m clickbridge monitor --duration 240  # print every frame, no OBC server
.venv/bin/python -m clickbridge gui --fake            # the window with random presses
```

Run either the app or `serve`, not both: they use the same port (21587).

When run from a terminal, the terminal app needs Bluetooth permission (System Settings >
Privacy & Security > Bluetooth). Without it the process is killed with exit code 134 and no
output.

Logs go to `logs/serve-<time>.log`, with a status line every 5 minutes (pods, battery, lock
challenges, connected apps, last press).

## Button mapping

`mapping.toml` maps Click buttons to OpenBikeControl button IDs. Values are names or numbers; a
list sends several IDs per press; `[]` disables a button; unlisted buttons keep the defaults.

```toml
[buttons]
shift_right = ["shift_up"]     # the + button
shift_left  = ["shift_down"]   # the − button
Z           = ["menu"]
```

Click buttons: `shift_left shift_right up down left right A B Y Z`.
OBC names: see `BUTTON_NAMES` in [`clickbridge/obc.py`](clickbridge/obc.py).
Restart the app (or `serve`) after editing.

## How it works

- **Click v2 over BLE:** each pod advertises service `FC82` with Zwift's manufacturer ID
  (`0x094A`; first byte `0x0B` left, `0x0A` right). The bridge subscribes, sends the `RideOn`
  handshake and a keepalive every 3 s, and decodes button frames (`0x23`, a protobuf varint
  bitmap where a cleared bit means pressed).
- **Two pods, one controller:** the left pod repeats every right-pod press. A button counts as
  pressed while any connected pod reports it, so each press is sent once.
- **OpenBikeControl:** advertised as `_openbikecontrol._tcp.local.`; sends button state
  (`0x01`) and battery/connection status (`0x02`), reads app info, haptic requests and
  MyWhoosh's heartbeat.

Code: `protocol.py` (Click frames), `monitor.py` (BLE sessions), `obc.py` (OBC framing),
`server.py` (OBC server), `mapping.py` (mapping and pod merging), `bridge.py` (the wiring),
`gui.py` (the window), `macos/` (app bundle).

## Tests

```bash
.venv/bin/pytest
```

Unit tests cover bitmap decoding, edge detection, OBC framing and the mapping/merging logic.

## Credits

Protocol knowledge from these projects (no code copied):

- [OpenBikeControl protocol](https://github.com/OpenBikeControl/openbikecontrol-protocol) (MIT)
- [zwiftboard](https://github.com/thomaschampagne/zwiftboard) (MIT)
- [zwiftclickpair](https://github.com/JustFabi/zwiftclickpair) (MIT)
- [zwiftplay](https://github.com/ajchellew/zwiftplay)

## Licence

[MIT](LICENSE)
