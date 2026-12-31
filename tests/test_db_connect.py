# SPDX-License-Identifier: Apache-2.0
"""Opening the database from several requests at once."""
import threading, time, unittest
from unittest import mock
from tests.fixtures import TempDB

import db as D


class Connect(unittest.TestCase):
    def test_connections_are_set_up_one_at_a_time(self):
        """Two at once met "database is locked", and the first page opened showed an error."""
        inside, most, failed = [], [], []

        def slow(c):
            inside.append(1)
            most.append(len(inside))
            time.sleep(0.02)
            inside.pop()

        def ask():
            try:
                D.connect().close()
            except Exception as e:
                failed.append(e)

        with TempDB(), mock.patch.object(D, "migrate", slow):
            ts = [threading.Thread(target=ask) for _ in range(6)]
            for t in ts: t.start()
            for t in ts: t.join()
        self.assertEqual((failed, len(most), max(most)), ([], 6, 1))

    def test_a_failed_setup_does_not_block_the_next(self):
        with TempDB():
            with mock.patch.object(D, "migrate", side_effect=OSError("disk")):
                with self.assertRaises(OSError):
                    D.connect()
            self.assertTrue(D._opening.acquire(timeout=1))
            D._opening.release()


if __name__ == "__main__":
    unittest.main()
