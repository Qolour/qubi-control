# Controlling Qubis from your own program

Everything you need to drive Qubis over Bluetooth LE: apply gates, measure,
reset, change the visualizer, and read the quantum state back.

| File | What it is |
|---|---|
| `README.md` | This guide. The whole protocol. |
| `qubi_control.proto` | The messages, as one self-contained protobuf file. |
| `python/qubi_control.py` | A reference client in one file (bleak + protobuf). Read it, run it, or port it. |
| `python/example_bell.py` | Entangle two Qubis and measure them. |
| `LICENSE` | MIT. Use it, change it, build on it. |

Written against Qubi firmware 1.4.

> **This is a beta.** It is shared as is. The protocol can change with new
> firmware, and there is no guarantee that this guide or the code will be
> maintained. Questions: [andrew@qolour.com](mailto:andrew@qolour.com).

## The protocol in one minute

A Qubi is a BLE peripheral with one service and one characteristic that matter:

| | UUID |
|---|---|
| Service | `8115691f-20d8-49d0-9d35-714b42c5e056` |
| Events characteristic (write, notify) | `575db167-a24e-45b9-acc4-94f7b56d3050` |

Everything travels through that characteristic as a **frame**:

```
[ 1 type byte ][ protobuf message ]
```

You **write** frames to send commands. You **subscribe** to notifications to
receive events. One frame per write, one frame per notification, 510 bytes at
most. There is no handshake, no session and no login.

Each Qubi holds the state of its own qubit and does its own quantum
simulation. When two qubits become entangled, one Qubi holds the joint state
for both. Your program never holds state: it sends commands and listens.

## Connecting

1. Scan for the service UUID. Qubis advertise as `QUBI_` plus 12 hex digits,
   for example `QUBI_A0B1C2D3E4F5`.
2. A Qubi's **id** is the last 4 characters of that name (`E4F5`). Every
   message addresses Qubis by id, as ASCII bytes.
3. Connect, then subscribe to notifications on the events characteristic.
4. Close the Qubi app first. One controller at a time.

The name is in the scan response, which some platforms deliver late or not at
all. If you get no name, read the id from the first `DeviceInfoEvent` (type
`0x0D`) the Qubi sends you: every Qubi announces itself about three times a
second.

Ids come back from a Qubi padded to 10 bytes with zero bytes. Strip them
before comparing.

## Commands (you write these)

| Byte | Message | Firmware name | Effect |
|---|---|---|---|
| `0x01` | `UserOneQubitGateEvent` | `EVENT_TYPE_ONE_QUBIT` | Apply a 2x2 unitary to one qubit. |
| `0x02` | `UserTwoQubitGateEvent` | `EVENT_TYPE_TWO_QUBIT` | Apply a 4x4 unitary to two qubits. |
| `0x03` | `UserMeasurementEvent` | `EVENT_TYPE_USER_MEASUREMENT` | Measure one qubit along a direction. |
| `0x14` | `UserInitializationEvent` | `EVENT_TYPE_USER_INITIALIZATION` | Reset one qubit to \|0>. |
| `0x1B` | `SettingsUpdateMessage` | `EVENT_TYPE_SETTINGS_UPDATE` | Change a setting (visualizer, brightness, relay). |
| `0x13` | `PauseIdleEvent` | `EVENT_TYPE_PAUSE_IDLE` | Hold off the screensaver. |
| `0x32` | `StatevectorSnapshotRequestEvent` | `EVENT_TYPE_STATEVECTOR_SNAPSHOT_REQUEST` | Ask for a qubit's state. |

## Events (Qubis notify you of these)

| Byte | Message | Firmware name | Meaning |
|---|---|---|---|
| `0x05` | `ManagerEventHeader` | `EVENT_TYPE_MANAGER_SINGLE_QUBIT` | A one-qubit gate was applied. |
| `0x06` | `ManagerEventHeader` | `EVENT_TYPE_MANAGER_TWO_QUBIT` | A two-qubit gate was applied. |
| `0x07` | `ManagerMeasurementEvent` | `EVENT_TYPE_MANAGER_MEASUREMENT` | A measurement happened. Carries the outcome. |
| `0x11` | `ManagerEventHeader` | `EVENT_TYPE_MANAGER_STOP_STATEVECTOR_ACTION` | A qubit was reset. |
| `0x33` | `StatevectorSnapshotResponseEvent` | `EVENT_TYPE_STATEVECTOR_SNAPSHOT_RESPONSE` | The answer to a state request. |
| `0x0D` | `DeviceInfoEvent` | `EVENT_TYPE_DEVICE_INFO` | "I am here." About three per second per Qubi. |

You will see other type bytes too. Ignore the ones you do not use, apart from
forwarding them if you are relaying (below).

These events are not only replies to you. People can still shake a Qubi to
measure it or flick it to apply a gate, and you will be told when they do.

## The five rules

**1. Write every quantum command to every Qubi you are connected to.**
A qubit's state may be held by a different Qubi than the one it belongs to
(that is what entanglement looks like here). The Qubi that holds the state
acts; the others ignore the command. So for gates, measurements, resets and
state requests, write the same frame to all of them. Settings and
`PauseIdleEvent` are the exception: they apply to the Qubi that receives them.

**2. Wait for the confirming event before sending the next command.**
After `0x01` wait for `0x05` naming your qubit. After `0x02`, `0x06` naming
both. After `0x03`, `0x07`. After `0x14`, `0x11`. All four begin with the list
of ids they apply to, which is what `ManagerEventHeader` reads.

If the confirmation does not come:

- One-qubit gate, measurement, reset: nothing was applied. This happens when
  the qubit's state was moving between two Qubis at that instant. Wait about
  2 seconds, then send it again.
- Two-qubit gate: **do not resend for 10 seconds.** A Qubi that is waiting
  for its partner's state keeps the gate queued that long, and a second copy
  would be applied as well. After 10 seconds it has been dropped.

**3. Send matrices with exactly the right length.**
4 entries for a one-qubit gate, 16 for a two-qubit gate, row by row, unitary.
A matrix of the wrong length can make the Qubi restart.

For a two-qubit gate, `device_id_1` is the high bit. With `device_id_1` as
control, CX is:

```
1 0 0 0
0 1 0 0
0 0 0 1
0 0 1 0
```

`gate_type` is only a label for the Qubi app's circuit view (`GATE_U` is fine
for anything). The matrix is what is applied.

**4. After connecting, wait for the Qubis to hear each other before the first
two-qubit gate.** A Qubi will not hand its state to a Qubi it has not heard
from. One second is enough. If you relay, it is the moment you have forwarded
one `DeviceInfoEvent` from each Qubi to each of the others.

**5. Keep the screensaver away.** A Qubi resting on its charger goes idle
after 30 seconds without movement, and its screensaver then changes the
state. Write `PauseIdleEvent { duration_seconds: 30 }` to each Qubi every 10
seconds while your program is running.

## Two Qubis or four: who carries the traffic between them

Entangling two qubits means one Qubi sends its state to the other. Something
has to carry that. There are two options.

**Direct.** Qubis that are paired with each other have their own radio link.
Pairing forms a star: one Qubi is the hub and the others connect to it. Two
Qubis that are both connected to the hub cannot reach each other.

**Relay.** Your program carries it. You tell each Qubi to send everything to
you, and you pass each frame on to the other Qubis.

| You are controlling | Direct works? | What to do |
|---|---|---|
| 1 Qubi | nothing to carry | Nothing. |
| 2 Qubis that are paired with each other | yes | Nothing. Set `app_relay_enabled` to `false` on both. |
| 2 Qubis that are not paired | no | Relay. |
| 3 or 4 Qubis | only between the hub and each other Qubi | Relay. |

If in doubt, relay. It works in every row, it is what the Qubi app does, and
it is about fifteen lines of code.

### How to relay

1. After subscribing, write `SettingsUpdateMessage { setting_name:
   "app_relay_enabled", bool_value: true }` to every Qubi.
2. From then on, whenever a frame arrives from one Qubi, write the same bytes
   to every other Qubi. Do not parse it. Do not change it.
3. Skip the frames that are replies to you:

   | Byte | Firmware name | |
   |---|---|---|
   | `0x21` | `EVENT_TYPE_PAIRING_STATUS` | pairing status |
   | `0x31` | `EVENT_TYPE_TELEMETRY` | battery and temperature |
   | `0x33` | `EVENT_TYPE_STATEVECTOR_SNAPSHOT_RESPONSE` | state answer |
   | `0x35` | `EVENT_TYPE_DEVICE_HARDWARE_INFO_RESPONSE` | hardware info |
   | `0x38` | `EVENT_TYPE_SETTING_BROADCAST` | setting report |
   | `0x3A` | `EVENT_TYPE_USER_TAP` | tap input |
   | `0x3B` | `EVENT_TYPE_CHUNKED_MESSAGE` | multi-part reply |
   | `0x59` | `EVENT_TYPE_CRASH_LOG_STATUS` | diagnostics |
   | `0x5B` | `EVENT_TYPE_CRASH_LOG_CHUNK` | diagnostics |

4. Before you disconnect, write `app_relay_enabled: false` to every Qubi.

```python
def on_frame(source, frame):                 # called for every notification
    if frame[0] in NOT_FORWARDED:
        return
    for qubi in connected:
        if qubi is not source:
            qubi.write(frame)
```

Three things to know:

- **Keep forwarding `DeviceInfoEvent` (`0x0D`).** It is most of the traffic
  (about three per second per Qubi), and it is how Qubis know the others are
  still there. If a Qubi hears nothing from another for 3 seconds it treats it
  as gone and collapses any entanglement it shared with it; you will see a
  `ManagerMeasurementEvent` with `is_due_to_non_contactable` set. If your
  writes back up, you may drop older `DeviceInfoEvent` frames from the same
  sender and keep only the newest. Never drop anything else.
- **A stalled program is a broken link.** While relay is on, the Qubis do not
  talk to each other directly. If your program hangs but stays connected, they
  lose each other after 3 seconds. If it disconnects, they go back to their
  own link by themselves.
- **Always write `app_relay_enabled` when you connect, true or false.** The
  setting is stored on the Qubi and keeps the value the last controller left.

## Measuring

Write `UserMeasurementEvent` with a `direction`: `{z: 1}` for the usual
computational basis, `{x: 1}` for the X basis, or any unit vector.

The outcome is in the `ManagerMeasurementEvent` whose `device_ids` equals
`action.measured_device_ids` equals your qubit. `action.is_result_1` is
`false` if the qubit was found along the direction (\|0> for z) and `true` if
found against it (\|1>).

If the qubit was entangled, a second `ManagerMeasurementEvent` follows for
the rest of its group. It describes how the others collapsed and is not an
outcome.

## Visualizers and other settings

A setting is a name and a value, written to the Qubi it should change:

```
SettingsUpdateMessage { setting_name: "default_quantum_visualizer", string_value: "husimi" }
```

| Setting | Value | |
|---|---|---|
| `default_quantum_visualizer` | string | `rainbow`, `more_rainbow`, `realistic`, `husimi`, `aligned_husimi`, `ripple`, `aligned_ripple`. Send the name as a string. |
| `dimming_factor` | float, 0 to 1 | Overall LED brightness. |
| `app_relay_enabled` | bool | See relay above. |

Settings are stored on the Qubi and survive a restart. They are the same
settings the Qubi app changes. The Qubi answers each change with a setting
report (`0x38`).

## Reading the state

Write `StatevectorSnapshotRequestEvent { device_id }` to every Qubi. The one
holding that qubit answers with `StatevectorSnapshotResponseEvent`:

- an unentangled qubit: one id, two amplitudes
- an entangled qubit: every id in its group, 2^n amplitudes

`device_ids[0]` is the high bit of the amplitude index. For ids `[A, B]` the
amplitudes are \|00>, \|01>, \|10>, \|11> with A written first.

A state that is not entangled is never stored jointly. After a two-qubit gate
that leaves a product state (CX on \|10>, say), each Qubi takes its own qubit
back, and you read two separate blocks. To get the state of several qubits,
ask for each one and tensor the blocks that are distinct.

## Limits

- **4 Qubis** per group, and each connection costs airtime.
- **510 bytes per frame.** Events carry the state they act on, so a large
  entangled state makes large events. Any state of up to 3 entangled qubits
  fits. With 4 entangled qubits, states with only a few non-zero amplitudes
  fit (Bell pairs, GHZ: anything built from H, X, Z, CX, CZ), but a state
  with all 16 amplitudes non-zero does not: some events are too big to send,
  and the Qubis that should have received them show a stale picture.
- **Timing.** A round trip over BLE is tens of milliseconds. Leave
  `sent_time_us` at 0; each Qubi stamps arrival on its own clock.
  `animation_duration_us` is how long the LEDs take to show a change
  (300000 is the app's default, 0 is instant).

## Python quick start

```
pip install -r python/requirements.txt
python python/example_bell.py
```

```python
import asyncio
import qubi_control as qc

async def main():
    async with await qc.connect(count=2) as qubis:   # relay is on by default
        a, b = qubis.ids
        await qubis.h(a)
        await qubis.cx(a, b)
        print(await qubis.measure(a), await qubis.measure(b))   # always equal

asyncio.run(main())
```

`qc.connect(count=4)` drives four. `qc.connect(count=2, relay=False)` uses the
Qubis' own link and needs them paired. The first import compiles
`qubi_control.proto` next to the client.

For another language: compile `qubi_control.proto` with `protoc`, use any BLE
library, and follow the rules above. `qubi_control.py` is under 600 lines and
does nothing else.
