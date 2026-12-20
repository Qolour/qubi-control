"""Entangle two Qubis and measure them.

    python example_bell.py            # the two nearest Qubis
    python example_bell.py E4F5 0A1B  # these two, by id
"""

import asyncio
import sys

import qubi_control as qc


async def main(ids: list[str]) -> None:
    qubis = await qc.connect(ids=ids) if ids else await qc.connect(count=2)
    async with qubis:
        a, b = qubis.ids
        print(f"connected to {a} and {b}")

        # Show the full state on the LEDs ("Full Reveal" in the Qubi app).
        for device_id in (a, b):
            await qubis.set_visualizer(device_id, "rainbow")
        for device_id in (a, b):
            await qubis.reset(device_id)

        await qubis.h(a)
        await qubis.cx(a, b)
        ids_in_block, amplitudes = await qubis.state(a)
        print("state:", ids_in_block, [f"{x:.2f}" for x in amplitudes])

        print("measured:", await qubis.measure(a), await qubis.measure(b))


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1:]))
