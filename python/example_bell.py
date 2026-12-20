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

        # Hold the Bell pair so you can look at it. The program keeps relaying
        # between the Qubis while it waits.
        print("holding the Bell state for 5 seconds")
        await asyncio.sleep(5)

        # Measuring one half collapses the other, so both Qubis react here.
        first = await qubis.measure(a)
        print(f"measured {a}: {first}")
        await asyncio.sleep(3)
        # The partner has already collapsed: this always agrees with the first.
        second = await qubis.measure(b)
        print(f"measured {b}: {second}")


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1:]))
