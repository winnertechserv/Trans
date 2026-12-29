# SPDX-License-Identifier: Apache-2.0
"""Backup and restore on a machine that has never had a database.

That is the case restore exists for: a new laptop, a fresh clone, snapshots waiting in
Drive. It is also the one a developer never sees, because their own clone always has a
portfolio.db.
"""
import os, sqlite3, unittest
from tests.fixtures import TempDB
import backup as B


class FreshMachine(unittest.TestCase):
    def test_restore_works_with_no_database_yet(self):
        with TempDB() as src:
            src.tx("PHONECO", "2026-01-05", "buy", 10, 100.0)
            src.tx("CLOUDCO", "2026-02-10", "buy", 5, 400.0)
            src._c.commit()
            drive = os.path.join(src.dir, "drive")
            os.makedirs(drive)
            snap = "portfolio-20260301T120000.db"
            src._c.execute("VACUUM INTO ?", (os.path.join(drive, snap),))

            # Point at a database file that does not exist, as on a new machine.
            fresh = os.path.join(src.dir, "new-machine", "portfolio.db")
            os.makedirs(os.path.dirname(fresh))
            D = src.D
            D.DB_PATH = fresh

            st = B.status(drive)              # used to raise: no such table: transactions
            self.assertTrue(st["ready"])
            self.assertEqual([b["file"] for b in st["backups"]], [snap])
            self.assertEqual(st["resume"]["n_transactions"], 0)

            r = B.restore(snap, drive, force=True)
            self.assertEqual(r["n_transactions"], 2)
            self.assertEqual(r["last_transaction_date"], "2026-02-10")
            con = sqlite3.connect(fresh)
            try:
                n = con.execute("SELECT COUNT(*) FROM transactions").fetchone()[0]
            finally:
                con.close()
            self.assertEqual(n, 2)


if __name__ == "__main__":
    unittest.main()
