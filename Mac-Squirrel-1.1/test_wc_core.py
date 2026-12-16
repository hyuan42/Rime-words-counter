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


class CsvCursorTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.csv = self.root / "input.csv"
        self.csv.write_bytes(HEADER)
        self.history = self.root / "history.json"
        config = self.root / "config.json"
        config.write_text(json.dumps({"json_path": str(self.history), "csv_path": str(self.csv)}))
        patcher = patch.object(core, "config_path", return_value=config)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.processor = core.DataProcessor(self.csv, self.history, "mac")

    def append(self, count):
        with self.csv.open("ab") as output:
            output.write(row(count))

    def test_replacement_with_same_length_then_longer_file(self):
        self.append(3)
        self.processor.process_data()
        replacement = self.root / "replacement.csv"
        replacement.write_bytes(HEADER + row(7))
        replacement.replace(self.csv)
        self.assertEqual(self.processor.process_data()["total"], 10)
        replacement.write_bytes(HEADER + row(4) + row(2))
        replacement.replace(self.csv)
        self.assertEqual(self.processor.process_data()["total"], 16)

    def test_in_place_rewrite_then_append(self):
        self.append(3)
        self.processor.process_data()
        self.csv.write_bytes(HEADER + row(7))
        self.assertEqual(self.processor.process_data()["total"], 10)
        self.append(9)
        self.assertEqual(self.processor.process_data()["total"], 19)

    def test_partial_row_across_restart(self):
        self.csv.write_bytes(HEADER + row(2) + row(7)[:-3])
        self.assertEqual(self.processor.process_data()["total"], 2)
        with self.csv.open("ab") as output:
            output.write(row(7)[-3:])
        restarted = core.DataProcessor(self.csv, self.history, "mac")
        self.assertEqual(restarted.process_data()["total"], 9)
        self.assertEqual(restarted.process_data()["total"], 9)

    def test_multiline_text_split_inside_utf8(self):
        quoted = row(2)[:-1] + '"你\n好"\r\n'.encode()
        self.csv.write_bytes(HEADER + quoted[:-5])
        self.assertEqual(self.processor.process_data()["total"], 0)
        with self.csv.open("ab") as output:
            output.write(quoted[-5:])
        self.assertEqual(self.processor.process_data()["total"], 2)

    def test_old_cursor_does_not_recount(self):
        self.append(5)
        self.processor.process_data()
        state = self.processor.read_state()
        node = state["devices"]["mac"]
        stat = self.csv.stat()
        node["csv_inode"] = f"{stat.st_ino}-{int(stat.st_ctime)}-{stat.st_size}"
        node.pop("csv_checkpoint")
        self.history.write_text(json.dumps(state))
        self.append(6)
        self.assertEqual(self.processor.process_data()["total"], 11)
