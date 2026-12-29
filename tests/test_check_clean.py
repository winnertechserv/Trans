# SPDX-License-Identifier: Apache-2.0
"""The personal-data gate: one owned ticker, folio or trade id anywhere is a refusal."""
import contextlib, io, json, os, sys, tempfile, unittest
from unittest import mock
from tests.fixtures import ROOT, TempDB

sys.path.insert(0, os.path.join(ROOT, "scripts"))
import check_clean as G


@contextlib.contextmanager
def owner(config=None):
    """A temp database and a folder holding only this config.json and the template."""
    with TempDB() as db, tempfile.TemporaryDirectory() as tmp:
        with open(os.path.join(ROOT, "config.example.json")) as fh: template = fh.read()
        with open(os.path.join(tmp, "config.example.json"), "w") as fh: fh.write(template)
        if config is not None:
            with open(os.path.join(tmp, "config.json"), "w") as fh:
                fh.write(template if config == "template" else json.dumps(config))
        with mock.patch.object(G, "ROOT", tmp):
            yield db, tmp


class Holdings(unittest.TestCase):
    def test_come_from_the_database_and_the_config(self):
        with owner({"ticker_aliases": {"OLDCO": "NEWCO"}, "demergers": {"KIDCO": "MUMCO"},
                    "ticker_sectors": {"MAPCO": "bank"}}) as (db, _):
            db.buy("OWNCO", "2024-01-02", 1, 1.0, oid="zt:12345678:2024-01-02:OWNCO")
            db.position("PM87654321-ABC", 1, 1.0)
            held, ids = G.holdings()
        self.assertLessEqual({"OLDCO", "NEWCO", "KIDCO", "MUMCO", "MAPCO", "OWNCO"}, held)
        self.assertEqual(ids, {"12345678", "87654321"})

    def test_a_fresh_clone_with_the_template_has_none(self):
        with owner("template"):
            self.assertEqual(G.holdings(), (set(), set()))

    def test_the_installed_demo_is_not_anyones_holdings(self):
        with owner() as (db, _):
            db.buy("PHONECO", "2024-01-02", 1, 1.0)
            db._c.execute("INSERT INTO meta VALUES('demo','1')"); db._c.commit()
            self.assertEqual(G.holdings(), (set(), set()))

    def test_short_symbols_and_dates_are_left_out(self):
        with owner() as (db, _):
            db.buy("AB", "2024-01-02", 1, 1.0, oid="x:20240102:1")
            self.assertEqual(G.holdings(), (set(), set()))


class Named(unittest.TestCase):
    HELD = {"OWNCO", "OWN&D", "DEMO-AUTO"}

    def test_one_mention_is_enough_with_any_suffix(self):
        for text in ("see OWNCO.", "OWNCO.NS", "OWNCO-BE", '"OWNCO"', "x/OWNCO/y"):
            with self.subTest(text=text):
                self.assertEqual(G.named(text, self.HELD), {"OWNCO"})
        self.assertEqual(G.named("OWN&D and DEMO-AUTO", self.HELD), {"OWN&D", "DEMO-AUTO"})

    def test_part_of_a_longer_word_is_not_a_mention(self):
        self.assertEqual(G.named("DOWNCO OWNCOS ownco", self.HELD), set())

    def test_ids_are_found_whole(self):
        self.assertEqual(G.named("folio 87654321, 187654321", set(), {"87654321"}), {"87654321"})


class Commit(unittest.TestCase):
    def test_a_file_and_a_message_are_both_refused(self):
        with owner() as (db, tmp):
            db.buy("OWNCO", "2024-01-02", 1, 1.0)
            f = os.path.join(tmp, "note.csv")
            with open(f, "w") as fh: fh.write("a,OWNCO\n")
            self.assertEqual(len(G.private([f], "Fix a bug")), 1)
            self.assertEqual(len(G.private([f], "Fix OWNCO")), 2)
            self.assertEqual(G.private([], "Fix a bug"), [])

    def test_the_hook_reads_the_message_file_and_ignores_comments(self):
        with owner() as (db, tmp):
            db.buy("OWNCO", "2024-01-02", 1, 1.0)
            m = os.path.join(tmp, "MSG")
            for text, code in (("Fix\n# on branch OWNCO\n", 0), ("Fix OWNCO\n", 1)):
                with open(m, "w") as fh: fh.write(text)
                with mock.patch.object(G, "tracked", lambda: []), \
                        contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(G.main(["--message", m]), code)


class Push(unittest.TestCase):
    def test_messages_are_read_on_push_only(self):
        with owner() as (db, _), mock.patch.object(
                G, "unpushed", lambda: [("commit message abc", "Fix OWNCO")]):
            db.buy("OWNCO", "2024-01-02", 1, 1.0)
            self.assertEqual(G.private([]), [])
            self.assertEqual(len(G.private([], push=True)), 1)


class DemoInstalled(unittest.TestCase):
    def test_only_the_stamped_demo_skips_the_replay(self):
        with TempDB() as db:
            db.tx("SOMECO", "2024-01-02", "sell", 5, 100.0)
            self.assertEqual(len(G.fifo()[0]), 1)
            db._c.execute("INSERT INTO meta VALUES('demo','1')")
            db._c.commit()
            self.assertEqual(G.fifo()[0], [])


if __name__ == "__main__":
    unittest.main()
