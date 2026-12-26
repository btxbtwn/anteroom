from __future__ import annotations

import os
import stat
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest.mock import patch

from anteroom.services import claude_auth


FAKE_LOGIN = textwrap.dedent("""\
    #!/bin/sh
    [ -t 0 ] && echo "on a terminal: $*"
    printf "Paste code here if prompted > "
    read code
    if [ "$code" = "good#state" ]; then echo "Login successful."; exit 0; fi
    echo "Login failed"
    exit 1
""")


class ClaudeLoginTerminalTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.mkdtemp()
        self.cli = Path(tmp) / "claude"
        self.cli.write_text(FAKE_LOGIN)
        self.cli.chmod(self.cli.stat().st_mode | stat.S_IXUSR)
        patcher = patch.object(claude_auth, "claude_cli_path", return_value=os.fspath(self.cli))
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_other_origins_cannot_open_it(self):
        from fastapi.testclient import TestClient
        from starlette.websockets import WebSocketDisconnect

        from anteroom.main import app

        with self.assertRaises(WebSocketDisconnect):
            with TestClient(app).websocket_connect(
                "/api/settings/claude/terminal", headers={"origin": "https://example.com"}
            ) as ws:
                ws.receive()
