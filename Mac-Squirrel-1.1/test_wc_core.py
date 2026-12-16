import json
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

import wc_core as core


HEADER = b"timestamp,chinese_count,text\n"


def row(count):
    return f"{date.today()} 12:00:00,{count},\n".encode()


class CounterTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.csv = self.root / "input.csv"
        self.csv.write_bytes(HEADER)
        self.history = self.root / "history.json"
        self.processor = core.DataProcessor(self.csv, self.history, "mac")

    def append(self, count):
        with self.csv.open("ab") as output:
            output.write(row(count))

    def test_clear_accounts_for_last_commit_and_new_file(self):
        self.append(3)
        self.processor.process_data()
        self.append(2)
        self.assertTrue(self.processor.clear_csv())
        self.assertEqual(self.csv.read_bytes(), HEADER)
        self.append(4)
        for _ in range(2):
            self.assertEqual(self.processor.process_data()["total"], 9)

    def test_rotation_during_write_keeps_both_files(self):
        marker = self.csv.with_suffix(".csv.writing")
        marker.touch()
        with self.csv.open("ab") as old:
            self.assertFalse(self.processor.clear_csv())
            old.write(row(2))
        marker.unlink()
        self.csv.write_bytes(HEADER + row(3))
        self.assertEqual(self.processor.process_data()["total"], 5)

    def test_retry_after_history_write_failure(self):
        self.append(7)
        with patch.object(core, "_atomic_json", side_effect=OSError("disk full")):
            self.assertFalse(self.processor.clear_csv())
        self.assertEqual(self.processor.process_data()["total"], 7)
        self.assertEqual(self.processor.process_data()["total"], 7)
