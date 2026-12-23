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


class HistoryPathSwitchTests(unittest.TestCase):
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

    def test_switch_existing_history_is_explicit_and_keeps_source(self):
        self.append(8)
        self.processor.process_data()
        original = self.history.read_bytes()
        target = self.root / "other.json"
        target.write_text('{"daily": {}, "total": 30}')
        config = self.root / "config.json"
        config.write_text(json.dumps({"json_path": str(self.history)}))
        with patch.object(core, "config_path", return_value=config):
            with self.assertRaises(FileExistsError):
                core.save_config({"json_path": str(target)})
            self.assertEqual(core.load_config().json_path, self.history)
            core.save_config({"json_path": str(target)}, use_existing=True)
            self.assertEqual(core.load_config().json_path, target)
        self.assertEqual(self.history.read_bytes(), original)
        self.assertEqual(json.loads(target.read_text())["total"], 30)

    def test_copy_and_failed_switch_keep_original(self):
        self.append(8)
        self.processor.process_data()
        original = self.history.read_bytes()
        config = self.root / "config.json"
        config.write_text(json.dumps({"json_path": str(self.history), "device_id": "mac"}))
        target = self.root / "new.json"
        with patch.object(core, "config_path", return_value=config):
            core.save_config({"json_path": str(target)})
            self.assertEqual(json.loads(target.read_text()), json.loads(original))
            invalid = self.root / "invalid.json"
            invalid.write_text("{}")
            with self.assertRaises(ValueError):
                core.save_config({"json_path": str(invalid)}, use_existing=True)
            self.assertEqual(core.load_config().json_path, target)
        self.assertEqual(self.history.read_bytes(), original)
