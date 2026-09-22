import asyncio
import threading

from platescan.bus import Bus


def test_publish_from_thread_reaches_async_subscriber():
    bus = Bus()

    async def main():
        async with bus.subscribe() as q:
            assert bus.subscribers == 1
            threading.Thread(target=lambda: bus.publish("alert", {"plate": "AXJL595"})).start()
            msg = await asyncio.wait_for(q.get(), 2)
            assert msg["type"] == "alert" and msg["data"] == {"plate": "AXJL595"} and msg["t"] > 0
        assert bus.subscribers == 0

    asyncio.run(main())


def test_slow_subscriber_drops_oldest():
    bus = Bus()

    async def main():
        async with bus.subscribe(maxsize=3) as q:
            for i in range(5):
                bus.publish("n", {"i": i})
            await asyncio.sleep(0.05)
            got = [q.get_nowait()["data"]["i"] for _ in range(q.qsize())]
            assert got == [2, 3, 4]

    asyncio.run(main())


def test_publish_without_subscribers_is_a_no_op():
    Bus().publish("x", {})
