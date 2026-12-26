"""The workstation nginx sets its own open-file limit.

macOS starts a process with a limit of 256 files unless the shell that starts it asked for more. A nginx
started over SSH or at login then drops connections and answers 500 for static files under the load of the
end-to-end tests, while one started from a terminal with a higher limit does not.
"""

import re
import unittest
from pathlib import Path

CONFIG = Path(__file__).resolve().parents[2] / "os-mirror/development-macos/opt/homebrew/etc/nginx/nginx.conf"


class NginxFileLimitTest(unittest.TestCase):

    def test_the_limit_covers_every_connection_and_its_upstream(self):
        text = CONFIG.read_text()
        limit = re.search(r"^worker_rlimit_nofile\s+(\d+);", text, re.MULTILINE)
        connections = re.search(r"^\s*worker_connections\s+(\d+);", text, re.MULTILINE)
        self.assertIsNotNone(limit, "nginx takes the limit of whichever shell starts it")
        self.assertIsNotNone(connections)
        self.assertGreaterEqual(int(limit[1]), 2 * int(connections[1]))


if __name__ == "__main__":
    unittest.main()
