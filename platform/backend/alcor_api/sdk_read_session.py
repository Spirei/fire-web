"""One bounded SDK import per Worker lane; observations are never cached here."""

import asyncio
import contextlib
import json
import os
import pwd
import sys
from pathlib import Path
from time import monotonic


class LatestSDKSession:
    argument = '--latest-stream'
    protocol = b'{"ready":true,"protocol":"futu-read-v1"}\n'
    actions = frozenset({'latest', 'futu.test', 'futu.quota', 'futu.live_trade'})
    # Coalesced latest batches carry up to 20 securities (plus optional
    # extended rt_data tails). Single-security provenance stays capped at 128KB
    # after LatestBatch splits each security back out.
    response_limit = 2 * 1024 * 1024

    def __init__(self, script=None, *, timeout=12, startup_timeout=45, maximum=128):
        self.script = script or Path(__file__).with_name('market_futu_sdk.py')
        self.timeout, self.startup_timeout, self.maximum = timeout, startup_timeout, maximum
        self.lock = asyncio.Lock()
        self.process, self.target, self.reads = None, None, 0
        self.last_used = 0
        self.starting = None

    async def stop(self):
        starting,self.starting=self.starting,None
        if starting is not None and starting is not asyncio.current_task():
            starting.cancel()
            with contextlib.suppress(BaseException):await starting
        process, self.process = self.process, None
        self.target, self.reads = None, 0
        self.last_used = 0
        if process is not None:
            if process.returncode is None:
                with contextlib.suppress(ProcessLookupError):
                    process.kill()
            await process.wait()

    async def ready(self, process):
        try:
            async with asyncio.timeout(self.startup_timeout):
                raw=await process.stdout.readline()
                if raw != self.protocol:
                    raise ValueError('sdk_startup_protocol_invalid')
        except BaseException:
            if process.returncode is None:
                with contextlib.suppress(ProcessLookupError):process.kill()
            await process.wait()
            if self.process is process:self.process=None
            raise

    async def close(self):
        async with self.lock:
            await self.stop()

    async def retire_idle(self):
        # Maintenance must not make the latest loop await an active historical
        # SDK request. The request itself updates last_used before releasing.
        if self.lock.locked():
            return
        async with self.lock:
            if self.process is not None and monotonic()-self.last_used >= 90:
                await self.stop()

    async def start(self):
        self.process = await asyncio.create_subprocess_exec(
            sys.executable, '-I', str(self.script), self.argument,
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL, limit=self.response_limit + 1,
            env={'PATH':'/usr/bin:/bin','PYTHONIOENCODING':'utf-8',
                 'HOME':pwd.getpwuid(os.getuid()).pw_dir},
        )
        self.last_used = monotonic()
        self.starting = asyncio.create_task(self.ready(self.process))
        self.starting.add_done_callback(lambda task: None if task.cancelled() else task.exception())

    async def prepare(self):
        # Warm the import only. The child opens a provider connection after a licensed read.
        async with self.lock:
            if self.process is None or self.process.returncode is not None:
                await self.stop()
                await self.start()

    async def read(self, payload, *, startup_wait=False):
        if payload.get('action') not in self.actions:
            raise ValueError('sdk_stream_action_invalid')
        target = (payload['host'], payload['port'])
        # Waiting for this lane is bounded too. A waiting observer must not kill
        # another observer's active request if it times out before acquiring it.
        async with asyncio.timeout(self.timeout+(self.startup_timeout if startup_wait else 0)):
            async with self.lock:
                sent=False
                try:
                    if (self.process is None or self.process.returncode is not None
                            or self.target not in (None, target) or self.reads >= self.maximum):
                        await self.stop()
                        await self.start()
                    self.target = target
                    # Before readiness no quote request has been sent. A short
                    # observer timeout may leave the one bounded import warming;
                    # late quote stdout still always retires the process below.
                    await asyncio.shield(self.starting)
                    encoded = json.dumps(payload, allow_nan=False, separators=(',',':')).encode()
                    if len(encoded) > 16384:
                        raise ValueError('sdk_request_too_large')
                    async with asyncio.timeout(self.timeout):
                        sent=True
                        self.process.stdin.write(encoded+b'\n')
                        await self.process.stdin.drain()
                        raw = await self.process.stdout.readline()
                    self.reads += 1
                    self.last_used = monotonic()
                    if not raw.endswith(b'\n') or not 1 < len(raw) <= self.response_limit:
                        raise ValueError('sdk_response_too_large_or_incomplete')
                    result = json.loads(raw)
                    if not isinstance(result, dict):
                        raise ValueError('sdk_response_invalid')
                    if result.get('error'):
                        # A refused security cannot poison later independent
                        # reads. The child closes that request's quote context.
                        raise SDKReadRejected('sdk_unavailable_or_read_failed')
                    return raw
                except SDKReadRejected:
                    raise
                except BaseException:
                    # No late stdout can become the next security's response.
                    if sent or self.starting is None or self.starting.done():await self.stop()
                    raise


class SDKReadRejected(ValueError):
    pass


class HistorySDKSession(LatestSDKSession):
    """A separate bounded history importer, never a latest-protocol expansion."""

    argument = '--history-stream'
    protocol = b'{"ready":true,"protocol":"futu-history-read-v1"}\n'
    actions = frozenset({'history'})
    response_limit = 131072
