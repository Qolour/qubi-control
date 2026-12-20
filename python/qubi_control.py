"""Minimal reference client for controlling Qubis over BLE.

One file, two dependencies (bleak, protobuf). It is the README's protocol
written down as code, and is meant to be read, copied and rewritten in
whatever language you use.

    async with await connect(count=2) as qubis:
        a, b = qubis.ids
        await qubis.h(a)
        await qubis.cx(a, b)
        print(await qubis.measure(a), await qubis.measure(b))
"""

from __future__ import annotations

import asyncio
import importlib
import math
import pathlib
import sys
from typing import Callable, Iterable, Sequence

HERE = pathlib.Path(__file__).resolve().parent


def _load_proto():
    """Import the generated proto module, compiling qubi_control.proto first if
    it is missing or was generated for a different protobuf version."""
    sys.path.insert(0, str(HERE))
    try:
        return importlib.import_module("qubi_control_pb2")
    except Exception:  # not generated yet, or gencode/runtime mismatch
        from grpc_tools import protoc

        proto_dir = HERE.parent
        rc = protoc.main(
            ["protoc", f"-I{proto_dir}", f"--python_out={HERE}", str(proto_dir / "qubi_control.proto")]
        )
        if rc != 0:
            raise RuntimeError("could not compile qubi_control.proto")
        sys.modules.pop("qubi_control_pb2", None)
        return importlib.import_module("qubi_control_pb2")


pb = _load_proto()

# ── GATT ────────────────────────────────────────────────────────────────────

SERVICE_UUID = "8115691f-20d8-49d0-9d35-714b42c5e056"
EVENTS_CHAR_UUID = "575db167-a24e-45b9-acc4-94f7b56d3050"  # write + notify

# ── Frame type bytes (frame = [type][protobuf payload]) ─────────────────────

MAX_FRAME = 510  # bytes, type byte included

ONE_QUBIT_GATE = 0x01  # UserOneQubitGateEvent
TWO_QUBIT_GATE = 0x02  # UserTwoQubitGateEvent
MEASURE = 0x03  # UserMeasurementEvent
PAUSE_IDLE = 0x13  # PauseIdleEvent
RESET = 0x14  # UserInitializationEvent
SETTINGS_UPDATE = 0x1B  # SettingsUpdateMessage
SNAPSHOT_REQUEST = 0x32  # StatevectorSnapshotRequestEvent

ONE_QUBIT_GATE_APPLIED = 0x05  # ManagerEventHeader
TWO_QUBIT_GATE_APPLIED = 0x06  # ManagerEventHeader
MEASURED = 0x07  # ManagerMeasurementEvent
RESET_APPLIED = 0x11  # ManagerEventHeader
DEVICE_INFO = 0x0D  # DeviceInfoEvent
SNAPSHOT_RESPONSE = 0x33  # StatevectorSnapshotResponseEvent

# Replies meant for the controller only. A relay forwards every frame EXCEPT
# these: pairing status, telemetry, snapshot response, hardware info, setting
# report, tap, chunked transfer, crash-log replies.
NOT_FORWARDED = frozenset({0x21, 0x31, 0x33, 0x35, 0x38, 0x3A, 0x3B, 0x59, 0x5B})

VISUALIZERS = (
    "rainbow",
    "more_rainbow",
    "realistic",
    "husimi",
    "aligned_husimi",
    "ripple",
    "aligned_ripple",
)

# ── Gate matrices, row-major ────────────────────────────────────────────────

_S = 1 / math.sqrt(2)
X = (0, 1, 1, 0)
Y = (0, -1j, 1j, 0)
Z = (1, 0, 0, -1)
H = (_S, _S, _S, -_S)
S = (1, 0, 0, 1j)
T = (1, 0, 0, complex(_S, _S))
CX = (1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 1, 0, 0, 1, 0)
CZ = (1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, -1)


def rotation(axis: str, radians: float) -> tuple[complex, ...]:
    """exp(-i * radians/2 * P) for P in x, y, z."""
    c, s = math.cos(radians / 2), math.sin(radians / 2)
    return {
        "x": (c, -1j * s, -1j * s, c),
        "y": (c, -s, s, c),
        "z": (complex(c, -s), 0, 0, complex(c, s)),
    }[axis]


# ── Encoding ────────────────────────────────────────────────────────────────


def _id(device_id: str) -> "pb.IDType":
    return pb.IDType(data=device_id.encode("ascii"))


def _id_str(id_type: "pb.IDType") -> str:
    # Qubis pad ids to 10 bytes with NULs on the way out.
    return id_type.data.rstrip(b"\x00").decode("ascii", "replace")


def _matrix(values: Sequence[complex], size: int) -> list["pb.Complex"]:
    if len(values) != size:
        # A wrong-sized matrix can make the Qubi restart, so never send one.
        raise ValueError(f"matrix needs exactly {size} entries, got {len(values)}")
    return [pb.Complex(real=complex(v).real, imag=complex(v).imag) for v in values]


def _us(seconds: float) -> int:
    return int(seconds * 1_000_000)


def frame(type_byte: int, message) -> bytes:
    data = bytes([type_byte]) + message.SerializeToString()
    if len(data) > MAX_FRAME:
        raise ValueError(f"frame is {len(data)} bytes; Qubis drop anything over {MAX_FRAME}")
    return data


def one_qubit_gate_frame(device_id, matrix, gate_type=pb.GATE_U, seconds=0.3) -> bytes:
    return frame(
        ONE_QUBIT_GATE,
        pb.UserOneQubitGateEvent(
            device_id=_id(device_id),
            op=pb.OneQubitOperator(matrix=_matrix(matrix, 4), gate_type=gate_type),
            animation_duration_us=_us(seconds),
        ),
    )


def two_qubit_gate_frame(id_1, id_2, matrix, gate_type=pb.GATE_U, num_controls=0, seconds=0.3) -> bytes:
    return frame(
        TWO_QUBIT_GATE,
        pb.UserTwoQubitGateEvent(
            device_id_1=_id(id_1),
            device_id_2=_id(id_2),
            op=pb.TwoQubitOperator(matrix=_matrix(matrix, 16), gate_type=gate_type, num_controls=num_controls),
            animation_duration_us=_us(seconds),
        ),
    )


def measure_frame(device_id, direction=(0.0, 0.0, 1.0), seconds=0.3) -> bytes:
    x, y, z = direction
    return frame(
        MEASURE,
        pb.UserMeasurementEvent(
            device_id=_id(device_id),
            direction=pb.Direction(x=x, y=y, z=z),
            animation_duration_us=_us(seconds),
        ),
    )


def reset_frame(device_id, seconds=0.3) -> bytes:
    return frame(RESET, pb.UserInitializationEvent(device_id=_id(device_id), animation_duration_us=_us(seconds)))


def setting_frame(name: str, value, device_id: str | None = None) -> bytes:
    msg = pb.SettingsUpdateMessage(setting_name=name)
    if isinstance(value, bool):
        msg.bool_value = value
    elif isinstance(value, int):
        msg.int_value = value
    elif isinstance(value, float):
        msg.float_value = value
    else:
        msg.string_value = str(value)
    if device_id:
        msg.device_id.CopyFrom(_id(device_id))
    return frame(SETTINGS_UPDATE, msg)


def pause_idle_frame(seconds: int = 30) -> bytes:
    return frame(PAUSE_IDLE, pb.PauseIdleEvent(duration_seconds=min(seconds, 255)))


def snapshot_request_frame(device_id) -> bytes:
    return frame(SNAPSHOT_REQUEST, pb.StatevectorSnapshotRequestEvent(device_id=_id(device_id)))


# ── Links: one connected Qubi each ──────────────────────────────────────────


class Link:
    """One connected Qubi. Subclasses provide open/close and _write.

    Outgoing frames go through a queue drained by one writer task, so writes
    to a Qubi never overlap. DeviceInfo frames being relayed are coalesced per
    sender: if the link is busy only the newest one is kept.
    """

    def __init__(self, device_id: str | None = None):
        self.device_id = device_id
        self._queue: asyncio.Queue = asyncio.Queue()
        self._latest_info: dict[str, bytes] = {}
        self._writer: asyncio.Task | None = None

    async def open(self, on_frame: Callable[[bytes], None]) -> None:
        raise NotImplementedError

    async def close(self) -> None:
        raise NotImplementedError

    async def _write(self, data: bytes) -> None:
        raise NotImplementedError

    def start_writer(self) -> None:
        self._writer = asyncio.create_task(self._drain())

    async def stop_writer(self) -> None:
        if self._writer:
            self._writer.cancel()
            await asyncio.gather(self._writer, return_exceptions=True)
            self._writer = None

    def send(self, data: bytes, info_from: str | None = None) -> asyncio.Future:
        """Queue a frame. The returned future resolves once it is written."""
        done = asyncio.get_running_loop().create_future()
        if info_from is not None:
            queued = info_from in self._latest_info
            self._latest_info[info_from] = data
            if queued:
                done.set_result(None)
                return done
        self._queue.put_nowait((data, info_from, done))
        return done

    async def _drain(self) -> None:
        while True:
            data, info_from, done = await self._queue.get()
            if info_from is not None:
                data = self._latest_info.pop(info_from)
            try:
                await self._write(data)
                if not done.done():
                    done.set_result(None)
            except Exception as error:  # a dropped link must not kill the writer
                if not done.done():
                    done.set_exception(error)


class BleLink(Link):
    def __init__(self, ble_device, name: str | None = None):
        name = name or ble_device.name or ""
        super().__init__(name[-4:] if name.startswith("QUBI_") else None)
        self._ble_device = ble_device
        self._client = None

    async def open(self, on_frame):
        from bleak import BleakClient

        self._client = BleakClient(self._ble_device)
        await self._client.connect()
        await self._client.start_notify(EVENTS_CHAR_UUID, lambda _char, data: on_frame(bytes(data)))
        self.start_writer()

    async def close(self):
        await self.stop_writer()
        if self._client and self._client.is_connected:
            await self._client.disconnect()

    async def _write(self, data):
        await self._client.write_gatt_char(EVENTS_CHAR_UUID, data, response=True)


# ── Controller ──────────────────────────────────────────────────────────────


class NoAck(Exception):
    """No Qubi confirmed the command."""


class Qubis:
    """Drives a set of connected qubis.

    relay=True (default): the program carries all Qubi-to-Qubi traffic. Works
    for 1 to 4 Qubis whether or not they are paired with each other.
    relay=False: the Qubis must talk to each other directly, which only works
    for exactly two Qubis that are paired with each other (or one alone).
    """

    # A Qubi that receives a two-qubit gate while it is missing one of the two
    # states keeps the gate queued for up to 10 s. Sending it again inside that
    # window would apply it twice, so wait the window out instead.
    JOINT_TIMEOUT = 11.0

    def __init__(self, links: Iterable[Link], relay: bool = True, timeout: float = 2.0, attempts: int = 3):
        self.links = list(links)
        self.relay = relay
        self.timeout = timeout
        self.attempts = attempts
        self.resends = 0
        self._waiters: list[tuple[Callable[[bytes], bool], asyncio.Future]] = []
        self._listeners: list[Callable[[str | None, bytes], None]] = []
        self._ids_known = asyncio.Event()
        self._introduced: set[tuple[str, str]] = set()  # (sender, receiver) of a relayed DeviceInfo
        self._all_introduced = asyncio.Event()
        self._keepalive: asyncio.Task | None = None

    @property
    def ids(self) -> list[str]:
        return sorted(link.device_id for link in self.links if link.device_id)

    def on_frame(self, listener: Callable[[str | None, bytes], None]) -> None:
        """Observe every frame a Qubi sends: listener(sender_id, frame)."""
        self._listeners.append(listener)

    async def open(self) -> "Qubis":
        for link in self.links:
            await link.open(lambda data, link=link: self._received(link, data))
        # A link without a usable BLE name learns its id from the Qubi's own
        # DeviceInfo, which arrives within a second of subscribing.
        self._check_ids()
        await asyncio.wait_for(self._ids_known.wait(), timeout=5.0)
        # Say explicitly who carries Qubi-to-Qubi traffic: the setting is
        # stored on the Qubi and survives from whoever connected last.
        await self._set_relay(self.relay)
        # Qubis refuse to hand state to a Qubi they have not heard from, so do
        # not send a two-qubit gate until each has received the others'
        # DeviceInfo. Relaying, we see that happen; otherwise give the direct
        # link a second (Qubis announce themselves every 0.3 s).
        if len(self.links) > 1:
            if self.relay:
                await asyncio.wait_for(self._all_introduced.wait(), timeout=5.0)
            else:
                await asyncio.sleep(1.0)
        self._keepalive = asyncio.create_task(self._stay_awake())
        return self

    async def close(self) -> None:
        if self._keepalive:
            self._keepalive.cancel()
            await asyncio.gather(self._keepalive, return_exceptions=True)
        if self.relay:
            try:
                await self._set_relay(False)
            except Exception:
                pass
        for link in self.links:
            await link.close()

    async def __aenter__(self) -> "Qubis":
        return await self.open()

    async def __aexit__(self, *exc) -> None:
        await self.close()

    # ── gates ──

    async def gate(self, device_id, matrix, gate_type=pb.GATE_U, seconds=0.3) -> None:
        await self._command(
            one_qubit_gate_frame(device_id, matrix, gate_type, seconds), ONE_QUBIT_GATE_APPLIED, [device_id]
        )
        await asyncio.sleep(seconds)

    async def x(self, device_id, seconds=0.3):
        await self.gate(device_id, X, pb.GATE_X, seconds)

    async def y(self, device_id, seconds=0.3):
        await self.gate(device_id, Y, pb.GATE_Y, seconds)

    async def z(self, device_id, seconds=0.3):
        await self.gate(device_id, Z, pb.GATE_Z, seconds)

    async def h(self, device_id, seconds=0.3):
        await self.gate(device_id, H, pb.GATE_H, seconds)

    async def s(self, device_id, seconds=0.3):
        await self.gate(device_id, S, pb.GATE_S, seconds)

    async def t(self, device_id, seconds=0.3):
        await self.gate(device_id, T, pb.GATE_T, seconds)

    async def two_qubit_gate(self, id_1, id_2, matrix, gate_type=pb.GATE_U, num_controls=0, seconds=0.3) -> None:
        await self._command(
            two_qubit_gate_frame(id_1, id_2, matrix, gate_type, num_controls, seconds),
            TWO_QUBIT_GATE_APPLIED,
            [id_1, id_2],
            timeout=self.JOINT_TIMEOUT,
            attempts=1,
        )
        await asyncio.sleep(seconds)

    async def cx(self, control, target, seconds=0.3):
        await self.two_qubit_gate(control, target, CX, pb.GATE_X, 1, seconds)

    async def cz(self, control, target, seconds=0.3):
        await self.two_qubit_gate(control, target, CZ, pb.GATE_Z, 1, seconds)

    # ── measurement, reset, state ──

    async def measure(self, device_id, direction=(0.0, 0.0, 1.0), seconds=0.3) -> int:
        """Measure along `direction`. Returns 0 (found along it) or 1 (against)."""

        def is_outcome(data: bytes) -> bool:
            if data[0] != MEASURED:
                return False
            event = pb.ManagerMeasurementEvent.FromString(data[1:])
            measured = [_id_str(i) for i in event.action.measured_device_ids]
            return measured == [device_id] and [_id_str(i) for i in event.device_ids] == measured

        data = await self._send_until(measure_frame(device_id, direction, seconds), is_outcome)
        await asyncio.sleep(seconds)
        return int(pb.ManagerMeasurementEvent.FromString(data[1:]).action.is_result_1)

    async def reset(self, device_id, seconds=0.3) -> None:
        """Put device_id back in |0>."""
        await self._command(reset_frame(device_id, seconds), RESET_APPLIED, [device_id])
        await asyncio.sleep(seconds)

    async def state(self, device_id) -> tuple[list[str], list[complex]]:
        """The block holding device_id: (ids, amplitudes). ids[0] is the high
        bit. One id and two amplitudes unless the qubit is entangled."""
        data = await self._send_until(snapshot_request_frame(device_id), lambda d: d[0] == SNAPSHOT_RESPONSE)
        sv = pb.StatevectorSnapshotResponseEvent.FromString(data[1:]).statevector
        return [_id_str(i) for i in sv.device_ids], [complex(c.real, c.imag) for c in sv.amplitudes]

    # ── settings ──

    async def set_setting(self, device_id, name: str, value) -> None:
        """Set one named setting on one Qubi (written to that Qubi only)."""
        await self._link(device_id).send(setting_frame(name, value, device_id))

    async def set_visualizer(self, device_id, name: str) -> None:
        if name not in VISUALIZERS:
            raise ValueError(f"unknown visualizer {name!r}; choose from {VISUALIZERS}")
        await self.set_setting(device_id, "default_quantum_visualizer", name)

    async def set_brightness(self, device_id, level: float) -> None:
        await self.set_setting(device_id, "dimming_factor", float(min(max(level, 0.0), 1.0)))

    # ── internals ──

    def _link(self, device_id) -> Link:
        for link in self.links:
            if link.device_id == device_id:
                return link
        raise KeyError(f"no connected Qubi with id {device_id!r}")

    def _check_ids(self) -> None:
        if all(link.device_id for link in self.links):
            self._ids_known.set()

    async def _stay_awake(self) -> None:
        # A Qubi on its charger starts its screensaver after 30 s of stillness,
        # and the screensaver changes the state. Keep pushing that back.
        while True:
            for link in self.links:
                link.send(pause_idle_frame(30))
            await asyncio.sleep(10)

    async def _set_relay(self, enabled: bool) -> None:
        await asyncio.gather(*(link.send(setting_frame("app_relay_enabled", enabled)) for link in self.links))

    def _received(self, source: Link, data: bytes) -> None:
        if not data:
            return
        kind = data[0]
        if kind == DEVICE_INFO and source.device_id is None:
            source.device_id = _id_str(pb.DeviceInfoEvent.FromString(data[1:]).device_id)
            self._check_ids()
        for matches, future in list(self._waiters):
            if not future.done() and matches(data):
                future.set_result(data)
        for listener in self._listeners:
            listener(source.device_id, data)
        # The relay: hand every frame to every OTHER Qubi, untouched.
        if self.relay and kind not in NOT_FORWARDED:
            for link in self.links:
                if link is source:
                    continue
                if kind == DEVICE_INFO:
                    written = link.send(data, info_from=source.device_id)
                    written.add_done_callback(lambda f, pair=(source.device_id, link.device_id): self._note_intro(f, pair))
                else:
                    link.send(data)

    def _note_intro(self, written: asyncio.Future, pair: tuple[str, str]) -> None:
        if written.cancelled() or written.exception():
            return
        self._introduced.add(pair)
        n = len(self.links)
        if len(self._introduced) >= n * (n - 1):
            self._all_introduced.set()

    async def _command(self, data: bytes, ack_type: int, device_ids: list[str], **retry) -> None:
        wanted = set(device_ids)

        def is_ack(received: bytes) -> bool:
            if received[0] != ack_type:
                return False
            header = pb.ManagerEventHeader.FromString(received[1:])
            return wanted <= {_id_str(i) for i in header.device_ids}

        await self._send_until(data, is_ack, **retry)

    async def _send_until(
        self,
        data: bytes,
        matches: Callable[[bytes], bool],
        timeout: float | None = None,
        attempts: int | None = None,
    ) -> bytes:
        """Write a command to EVERY Qubi (whichever one holds the qubit acts on
        it) and wait for the confirming event.

        For a one-qubit command, no confirmation means no Qubi applied it
        (usually the qubit's state was moving between Qubis at that moment), so
        it is sent again. Two-qubit gates are never resent: see JOINT_TIMEOUT.
        """
        timeout = self.timeout if timeout is None else timeout
        attempts = self.attempts if attempts is None else attempts
        for attempt in range(attempts):
            self.resends += attempt > 0
            future = asyncio.get_running_loop().create_future()
            entry = (matches, future)
            self._waiters.append(entry)
            try:
                await asyncio.gather(*(link.send(data) for link in self.links))
                return await asyncio.wait_for(future, timeout)
            except asyncio.TimeoutError:
                continue
            finally:
                self._waiters.remove(entry)
        raise NoAck(f"no confirmation for frame type 0x{data[0]:02x} after {attempts} attempt(s)")


async def scan(seconds: float = 5.0, enough: Callable[[list[str]], bool] | None = None) -> list:
    """Nearby Qubis as (BLEDevice, name) pairs, strongest signal first.

    Listens for `seconds`, or stops early once enough(names) is true. A Qubi
    advertises a few times a second, but one short scan can still miss it.
    """
    from bleak import BleakScanner

    seen: dict[str, tuple] = {}  # address -> (device, name, rssi)
    done = asyncio.Event()

    def on_advert(device, advert) -> None:
        # The name is in the scan response, which can arrive after the first
        # advert: keep a name once we have one.
        name = advert.local_name or device.name or seen.get(device.address, (None, ""))[1]
        seen[device.address] = (device, name, advert.rssi)
        if enough and enough([n for _, n, _ in seen.values()]):
            done.set()

    async with BleakScanner(on_advert, service_uuids=[SERVICE_UUID]):
        try:
            await asyncio.wait_for(done.wait(), timeout=seconds)
        except asyncio.TimeoutError:
            pass
    ranked = sorted(seen.values(), key=lambda entry: entry[2], reverse=True)
    return [(device, name) for device, name, _ in ranked]


async def connect(count: int | None = None, ids: Sequence[str] | None = None, relay: bool = True) -> Qubis:
    """Scan and build a Qubis (not yet opened; use `async with`).

    ids: connect to exactly these 4-character ids. count: the nearest N.
    """
    if ids is not None:
        wanted = set(ids)
        found = await scan(15.0, enough=lambda names: wanted <= {n[-4:] for n in names})
        chosen = [(d, n) for d, n in found if n[-4:] in wanted]
        if len(chosen) != len(wanted):
            raise RuntimeError(f"wanted {list(ids)}, found {[n for _, n in found]}")
    else:
        found = await scan()  # a full listen, so "nearest" means something
        if count and len(found) < count:
            found = await scan(10.0, enough=lambda names: len(names) >= count)
        chosen = found[:count]
        if not chosen or (count and len(chosen) < count):
            raise RuntimeError(f"wanted {count} Qubis, found {[n for _, n in found]}")
    return Qubis([BleLink(d, n) for d, n in chosen], relay=relay)
