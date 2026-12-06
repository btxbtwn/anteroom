"""Serve the hosted API on Fly: ``python -m anteroom.hosted_server``.

One socket takes both IPv4, from Fly's proxy, and IPv6, from another Machine
on Fly's private network forwarding a Mac or Chrome command. Uvicorn's own
``--host ::`` would refuse IPv4. A stop signal starts handing scheduled work
and devices to the next Machine before open requests finish draining.
"""
from __future__ import annotations

import asyncio
import os
import socket
import sys
import time
from types import FrameType

import uvicorn

from anteroom.services import process_handoff

# Keep accepting late requests from Fly's edge proxies after SIGTERM while
# blue-green routing converges to the new Machine (issue #2519). Combined with
# uvicorn's 120 s request drain, 120 s handoff/worker wait, and 20 s loop stop,
# total shutdown stays well under Fly's 300 s kill_timeout.
CUTOVER_DRAIN_S = 10.0


def dual_stack_socket(port: int) -> socket.socket:
    sock = socket.socket(socket.AF_INET6, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
    sock.bind(('::', port))
    sock.set_inheritable(True)
    return sock


class HostedServer(uvicorn.Server):
    def __init__(self, config: uvicorn.Config, *, cutover_drain_s: float | None = None) -> None:
        super().__init__(config)
        self.worker_failed = False
        if cutover_drain_s is None:
            role = os.environ.get('ANTEROOM_PROCESS_ROLE', 'all')
            cutover_drain_s = 0.0 if role == 'worker' else CUTOVER_DRAIN_S
        self.cutover_drain_s = max(0.0, float(cutover_drain_s))

    def handle_exit(self, sig: int, frame: FrameType | None) -> None:
        process_handoff.begin_draining()
        super().handle_exit(sig, frame)

    async def shutdown(self, sockets: list[socket.socket] | None = None) -> None:
        # Leave the listening socket open briefly before calling uvicorn's
        # shutdown() (which closes sockets immediately) so edge proxies still
        # routing to this Machine during blue-green cutover do not hit ECONNREFUSED/503.
        if not self.force_exit and not self.worker_failed and self.cutover_drain_s > 0:
            deadline = time.monotonic() + self.cutover_drain_s
            while not self.force_exit and not self.worker_failed:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                await asyncio.sleep(min(0.1, remaining))
        await super().shutdown(sockets=sockets)

    def exit_on_worker_failure(self, _exc: BaseException | None = None) -> None:
        # Fly checks route and gate deploys, but do not restart a running Machine
        # until its process exits. Drain leases and exit non-zero so Fly restarts it.
        self.worker_failed = True
        process_handoff.begin_draining()
        self.should_exit = True


def main() -> None:
    from anteroom import hosted
    from anteroom.services import worker_pressure

    role = worker_pressure.safe_kind(os.environ.get('ANTEROOM_PROCESS_ROLE', 'all'))
    worker_pressure.install()
    # A start with no stop line before it means the previous process was killed.
    worker_pressure.log.info('hosted process started role=%s', role)

    config = uvicorn.Config(
        'anteroom.hosted:app', access_log=False, timeout_graceful_shutdown=120,
    )
    server = HostedServer(config)
    hosted.set_worker_stopped_handler(server.exit_on_worker_failure)
    try:
        server.run(sockets=[dual_stack_socket(8080)])
    finally:
        hosted.set_worker_stopped_handler(None)
        reason = 'worker_failed' if server.worker_failed else 'signal' if server.should_exit else 'returned'
        worker_pressure.log.info('hosted process stopped role=%s reason=%s', role, reason)
    if server.worker_failed:
        sys.exit(1)


if __name__ == '__main__':
    main()
