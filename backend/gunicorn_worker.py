"""Gunicorn worker that runs the app on Python's standard asyncio event loop.

uvicorn's default worker picks uvloop when it is installed. During testing on 2026-11-18, Playwright
driver connections failed intermittently under uvloop ("WriteUnixTransport closed"); the standard asyncio
loop is the safer, well-tested choice for a workload that is dominated by browser subprocesses anyway.
"""
from uvicorn.workers import UvicornWorker


class AsyncioUvicornWorker(UvicornWorker):
    CONFIG_KWARGS = {"loop": "asyncio", "http": "auto"}
