import json
import tempfile
import unittest
import zlib
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import Mock, patch

import wc_core as core


HEADER = b"timestamp,chinese_count,text\n"


def row(count):
    return f"{date.today()} 12:00:00,{count},\n".encode()


class CounterTestCase(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.enterContext(patch.object(Path, "home", return_value=self.root))
        self.csv = self.root / "input.csv"
        self.csv.write_bytes(HEADER)
        self.history = self.root / "history.json"
        self.processor = core.DataProcessor(self.csv, self.history, "mac")

    def append(self, count):
        with self.csv.open("ab") as output:
            output.write(row(count))


class HistoryPathSwitchTests(CounterTestCase):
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


class DeviceRenameTests(CounterTestCase):
    def setUp(self):
        super().setUp()
        config = self.root / "config.json"
        config.write_text(json.dumps({"json_path": str(self.history), "csv_path": str(self.csv),
                                      "device_id": "mac"}))
        self.enterContext(patch.object(core, "config_path", return_value=config))
        self.append(8)
        self.processor.process_data()
        state = self.processor.read_state()
        self.local = state["devices"]["mac"]
        state["devices"]["desk"] = {
            "today_count": 5, "today_hourly": {"09": 2, "12": 3},
            "csv_offset": 17, "csv_inode": "other", "csv_checkpoint": 99,
            "csv_prefix_crc": 42, "rotated": True,
        }
        self.history.write_text(json.dumps(state))
        self.original = self.history.read_bytes()

    def save_settings(self, target):
        import words_counter as gui

        window = Mock()
        window._cfg = core.load_config()
        window._save_config = core.save_config
        window._sync_lua.return_value = (True, "")
        window.var_json.get.return_value = str(target)
        window.var_device.get.return_value = "desk"
        window.var_hour.get.return_value = "0"
        window.var_minute.get.return_value = "0"
        window.var_interval_days.get.return_value = "1"
        with patch.object(gui, "processor", self.processor), patch.object(gui, "messagebox") as dialogs:
            dialogs.askyesno.return_value = True
            gui.SettingsWindow._on_save(window)
            dialogs.showerror.assert_not_called()
        self.assertEqual(self.processor.device_id, "desk")
        cfg = core.load_config()
        self.assertEqual((cfg.json_path, cfg.device_id), (target, "desk"))

    def check_merged(self, target):
        self.save_settings(target)
        restarted = core.DataProcessor(self.csv, target, "desk", managed=True)
        expected = {**self.local, "today_count": 13, "today_hourly": {"09": 2, "12": 11}}
        self.assertEqual(restarted.read_state()["devices"], {"desk": expected})
        self.assertEqual(restarted.process_data()["total"], 13)
        self.append(4)
        result = restarted.process_data()
        self.assertEqual(result["total"], 17)
        self.assertEqual(result["hourly"], {str(date.today()): {"09": 2, "12": 15}})
        stale = core.DataProcessor(self.csv, self.history, "mac", managed=True)
        with self.assertRaises(OSError):
            stale.process_data()
        self.assertFalse(stale.clear_csv())

    def test_rename_merges_existing_device_in_place(self):
        self.check_merged(self.history)

    def test_failed_rename_keeps_old_config_and_history(self):
        save = core._atomic_json

        def fail_history(path, data, **kwargs):
            if path.resolve() == self.history.resolve():
                raise OSError("disk full")
            save(path, data, **kwargs)

        with patch.object(core, "_atomic_json", side_effect=fail_history):
            with self.assertRaises(OSError):
                core.save_config({"device_id": "desk"})
        self.assertEqual(core.load_config().device_id, "mac")
        self.assertEqual(self.history.read_bytes(), self.original)
        self.assertEqual(self.processor.process_data()["total"], 13)

    def test_rename_merges_existing_device_on_new_copy(self):
        self.check_merged(self.root / "copy.json")
        self.assertEqual(self.history.read_bytes(), self.original)

    def test_failed_copy_with_rename_can_be_retried(self):
        target = self.root / "copy.json"
        with patch.object(core.os, "link", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                core.save_config({"json_path": str(target), "device_id": "desk"})
        self.assertFalse(target.exists())
        self.assertEqual(core.load_config().device_id, "mac")
        self.check_merged(target)
        self.assertEqual(self.history.read_bytes(), self.original)

    def test_switch_existing_with_rename_preserves_both_files_and_devices(self):
        target = self.root / "other.json"
        data = json.loads(self.original)
        data["devices"]["mac"].update(today_count=43, today_hourly={"10": 43})
        target.write_text(json.dumps(data))
        other = target.read_bytes()
        with patch.object(core, "rename_device", wraps=core.rename_device) as rename:
            self.save_settings(target)
            rename.assert_not_called()
        self.assertEqual(target.read_bytes(), other)
        self.assertEqual(self.history.read_bytes(), self.original)

    def test_rename_transfers_pending_rotation_and_is_idempotent(self):
        state = json.loads(self.original)
        state["devices"]["mac"]["rotated"] = True
        state["devices"]["desk"].pop("rotated")
        self.history.write_text(json.dumps(state))
        core.rename_device(str(self.history), "mac", "desk")
        merged = self.history.read_bytes()
        core.rename_device(str(self.history), "mac", "desk")
        self.assertEqual(self.history.read_bytes(), merged)
        self.assertTrue(json.loads(merged)["devices"]["desk"]["rotated"])
        restarted = core.DataProcessor(self.csv, self.history, "desk")
        self.assertEqual(restarted.process_data()["total"], 21)
        self.assertEqual(restarted.process_data()["total"], 21)

    def test_rename_preserves_destination_cursor_when_source_has_none(self):
        state = json.loads(self.original)
        state["devices"]["mac"] = {"today_count": 8}
        self.history.write_text(json.dumps(state))
        core.rename_device(str(self.history), "mac", "desk")
        expected = {**state["devices"]["desk"], "today_count": 13}
        self.assertEqual(json.loads(self.history.read_text())["devices"], {"desk": expected})


class CounterTests(CounterTestCase):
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

    def test_recover_after_pending_deleted_before_new_cursor_saved(self):
        self.append(7)
        self.csv.rename(self.root / "input.csv.pending")
        save = core._atomic_json

        def fail_after_rotation(path, state):
            if not state["devices"]["mac"].get("rotated"):
                raise OSError("disk full")
            save(path, state)

        with patch.object(core, "_atomic_json", side_effect=fail_after_rotation):
            with self.assertRaises(OSError):
                self.processor.process_data()
        self.assertEqual(self.processor.process_data()["total"], 7)
        node = self.processor.read_state()["devices"]["mac"]
        self.assertEqual((node["csv_offset"], node["csv_inode"]), (0, ""))
        for key in ("csv_checkpoint", "csv_prefix_crc", "rotated"):
            self.assertNotIn(key, node)
        self.csv.write_bytes(HEADER + row(7))
        self.assertEqual(self.processor.process_data()["total"], 14)

    def replace_csv(self, data):
        replacement = self.root / "replacement.csv"
        replacement.write_bytes(data)
        self.assertNotEqual(replacement.stat().st_ino, self.csv.stat().st_ino)
        replacement.replace(self.csv)

    def test_identical_copy_updates_identity_without_recounting(self):
        self.append(5)
        before = self.processor.process_data()
        old = self.processor.read_state()["devices"]["mac"]
        self.replace_csv(self.csv.read_bytes())
        restarted = core.DataProcessor(self.csv, self.history, "mac")
        self.assertEqual(restarted.process_data(), before)
        new = restarted.read_state()["devices"]["mac"]
        stat = self.csv.stat()
        self.assertNotEqual(old["csv_inode"], new["csv_inode"])
        self.assertEqual(new["csv_inode"], f"{stat.st_dev}:{stat.st_ino}:{getattr(stat, 'st_birthtime_ns', 0)}")
        self.assertEqual(new["csv_prefix_crc"], zlib.crc32(self.csv.read_bytes()))
        self.assertEqual(new["csv_offset"], old["csv_offset"])

    def test_replacement_with_identical_prefix_counts_only_new_records(self):
        self.append(5)
        self.processor.process_data()
        prefix = self.csv.read_bytes() + row(3)
        self.replace_csv(prefix + row(7)[:-1])
        self.assertEqual(self.processor.process_data()["total"], 8)
        node = self.processor.read_state()["devices"]["mac"]
        self.assertEqual(node["csv_offset"], len(prefix))
        self.assertEqual(node["csv_prefix_crc"], zlib.crc32(prefix))
        with self.csv.open("ab") as output:
            output.write(b"\n")
        self.assertEqual(self.processor.process_data()["total"], 15)

    def test_in_place_rewrite_before_last_256_bytes_resets_cursor(self):
        # 前缀横跨多个 CRC 读取块，改写位置远离末尾的 256 字节检查点。
        tail = (row(1)[:-1] + b"x" * 90_000 + b"\n") * 12
        self.csv.write_bytes(HEADER + row(3) + tail)
        self._simulate_upgrade()
        node = self.processor.read_state()["devices"]["mac"]
        self.assertEqual(node["csv_prefix_crc"], zlib.crc32(self.csv.read_bytes()))
        self.assertEqual(node["csv_checkpoint"], zlib.crc32(tail[-256:]))
        with self.csv.open("r+b") as output:
            output.seek(len(HEADER))
            output.write(row(7))
        with patch.object(core, "_prefix_hours", wraps=core._prefix_hours) as scan:
            agg = self.processor.process_data()
            scan.assert_not_called()
        self.assertEqual(agg["total"], 34)
        self.assertEqual(agg["hourly"], {str(date.today()): {"12": 19}})
        self.assertEqual(self.processor.process_data(), agg)

    def test_replacement_with_same_length_then_longer_file(self):
        self.append(3)
        self.processor.process_data()
        self.assertEqual(self.csv.stat().st_size, len(HEADER + row(7)))
        self.replace_csv(HEADER + row(7))
        self.assertEqual(self.processor.process_data()["total"], 10)
        self.replace_csv(HEADER + row(4) + row(2))
        self.assertEqual(self.processor.process_data()["total"], 16)

    def test_in_place_rewrite_then_append(self):
        self.append(3)
        self.processor.process_data()
        self.csv.write_bytes(HEADER + row(7))
        self.assertEqual(self.processor.process_data()["total"], 10)
        self.append(9)
        self.assertEqual(self.processor.process_data()["total"], 19)

    def test_partial_row_across_restart_and_clear(self):
        self.csv.write_bytes(HEADER + row(2) + row(7)[:-3])
        self.assertEqual(self.processor.process_data()["total"], 2)
        self.assertFalse(self.processor.clear_csv())
        with self.csv.open("ab") as output:
            output.write(row(7)[-3:])
        restarted = core.DataProcessor(self.csv, self.history, "mac")
        self.assertEqual(restarted.process_data()["total"], 9)
        self.assertEqual(restarted.process_data()["total"], 9)

    def test_multiline_text_split_inside_utf8(self):
        quoted = row(2)[:-1] + '"你\n好"\r\n'.encode()
        self.csv.write_bytes(HEADER + quoted[:-5])
        self.assertEqual(self.processor.process_data()["total"], 0)
        node = self.processor.read_state()["devices"]["mac"]
        self.assertEqual(node["csv_offset"], len(HEADER))
        self.assertEqual(node["csv_prefix_crc"], zlib.crc32(HEADER))
        with self.csv.open("ab") as output:
            output.write(quoted[-5:])
        self.assertEqual(self.processor.process_data()["total"], 2)
        self.assertNotIn("你", self.history.read_text())

    def test_old_cursor_does_not_recount(self):
        self.append(5)
        self.processor.process_data()
        state = self.processor.read_state()
        node = state["devices"]["mac"]
        stat = self.csv.stat()
        node["csv_inode"] = f"{stat.st_ino}-{int(stat.st_ctime)}-{stat.st_size}"
        node.pop("csv_checkpoint")
        node.pop("csv_prefix_crc")
        self.history.write_text(json.dumps(state))
        self.append(6)
        self.assertEqual(self.processor.process_data()["total"], 11)
        upgraded = self.processor.read_state()["devices"]["mac"]
        self.assertEqual(upgraded["csv_prefix_crc"], zlib.crc32(self.csv.read_bytes()))

    def test_legacy_checkpoint_requires_matching_identity_and_tail(self):
        self.append(5)
        self.processor.process_data()
        state = self.processor.read_state()
        state["devices"]["mac"].pop("csv_prefix_crc")
        self.history.write_text(json.dumps(state))
        self.csv.write_bytes(HEADER + row(7))
        self.assertEqual(self.processor.process_data()["total"], 12)
        state = self.processor.read_state()
        state["devices"]["mac"].pop("csv_prefix_crc")
        self.history.write_text(json.dumps(state))
        self.replace_csv(self.csv.read_bytes())
        self.assertEqual(self.processor.process_data()["total"], 19)

    def test_replacement_requires_both_crc_values(self):
        self.append(5)
        self.processor.process_data()
        for field in ("csv_checkpoint", "csv_prefix_crc"):
            for missing in (False, True):
                with self.subTest(field=field, missing=missing):
                    state = self.processor.read_state()
                    node = state["devices"]["mac"]
                    previous = node["today_count"]
                    if missing:
                        node.pop(field)
                    else:
                        node[field] ^= 1
                    self.history.write_text(json.dumps(state))
                    self.replace_csv(self.csv.read_bytes())
                    self.assertEqual(self.processor.process_data()["total"], previous + 5)

    def test_same_file_checks_tail_even_when_prefix_crc_matches(self):
        self.append(5)
        self.processor.process_data()
        state = self.processor.read_state()
        state["devices"]["mac"]["csv_checkpoint"] ^= 1
        self.history.write_text(json.dumps(state))
        self.assertEqual(self.processor.process_data()["total"], 10)

    def test_legacy_checkpoint_upgrades_without_recounting(self):
        self.append(5)
        before = self.processor.process_data()
        state = self.processor.read_state()
        state["devices"]["mac"].pop("csv_prefix_crc")
        self.history.write_text(json.dumps(state))
        self.assertEqual(self.processor.process_data(), before)
        node = self.processor.read_state()["devices"]["mac"]
        self.assertEqual(node["csv_prefix_crc"], zlib.crc32(self.csv.read_bytes()))

    def test_incomplete_header_keeps_previous_cursor(self):
        self.append(5)
        self.processor.process_data()
        before = self.processor.read_state()
        self.replace_csv(HEADER[:-1])
        self.processor.process_data()
        self.assertEqual(self.processor.read_state(), before)
        self.csv.write_bytes(HEADER + row(7))
        self.assertEqual(self.processor.process_data()["total"], 12)

    def test_migration_adds_optional_buckets_to_all_devices(self):
        for schema in (1, 2, 3):
            raw = {"schema": schema, "devices": {"other": {"total": 8}}, "total": 8}
            state = core._migrate(raw, "mac")
            self.assertEqual((state["schema"], state["total"], state["hourly"]), (3, 8, {}))
            for node in state["devices"].values():
                self.assertEqual(node["today_hourly"], {})

    def test_hourly_increment_and_historical_entries(self):
        today = date.today()
        past = today - timedelta(days=2)
        self.csv.write_bytes(HEADER + row(3) + row(4) +
                             f"{today} 00:30:00,6,\n{today} 01:00:00,0,\n"
                             f"{past} 23:59:00,8,\n".encode())
        for _ in range(2):
            agg = self.processor.process_data()
            self.assertEqual(agg["hourly"], {str(today): {"00": 6, "12": 7}, str(past): {"23": 8}})
            self.assertEqual(agg["daily"], {str(today): 13, str(past): 8})
            self.assertEqual(agg["total"], 21)

    def test_midnight_flush_and_late_record(self):
        past = str(date.today() - timedelta(days=1))
        state = self.processor.read_state()
        state["today"] = past
        state["devices"]["mac"].update(today_count=4, today_hourly={"09": 4})
        state["devices"]["other"] = {"today_count": 3, "today_hourly": {"09": 2, "10": 1}}
        state["devices"]["idle"] = {"today_count": 0, "today_hourly": {"01": 8}}
        self.assertEqual(core._aggregate(state)["hourly"], {})
        self.history.write_text(json.dumps(state))
        self.csv.write_bytes(HEADER + f"{past} 10:15:00,2,\n".encode())
        for _ in range(2):
            agg = self.processor.process_data()
            self.assertEqual(agg["hourly"], {past: {"09": 6, "10": 3}})
            self.assertEqual(agg["daily"], {past: 9})
            self.assertEqual(agg["total"], 9)
        for node in self.processor.read_state()["devices"].values():
            self.assertEqual((node["today_count"], node["today_hourly"]), (0, {}))

    def test_devices_combine_without_mutating_history(self):
        state = self.processor.read_state()
        today = state["today"]
        core._add_to_historical(state, today, 1, "12")
        state["devices"]["mac"].update(today_count=3, today_hourly={"12": 3})
        state["devices"]["other"] = {"today_count": 7, "today_hourly": {"12": 2, "09": 5}}
        for _ in range(2):
            agg = core._aggregate(state)
            self.assertEqual(agg["hourly"], {today: {"12": 6, "09": 5}})
            self.assertEqual(agg["total"], 11)
        self.assertEqual(state["hourly"], {today: {"12": 1}})

    def test_clear_retains_today_hours(self):
        self.append(6)
        self.assertTrue(self.processor.clear_csv())
        node = self.processor.read_state()["devices"]["mac"]
        self.assertEqual((node["today_count"], node["today_hourly"]), (6, {"12": 6}))
        self.append(2)
        self.assertEqual(self.processor.process_data()["hourly"], {str(date.today()): {"12": 8}})

    def _simulate_upgrade(self):
        before = self.processor.process_data()
        state = self.processor.read_state()
        state.pop("hourly")
        del state["devices"]["mac"]["today_hourly"]
        self.history.write_text(json.dumps(state))
        return before

    def test_prefix_backfill_is_idempotent_and_excludes_suffix(self):
        today = date.today()
        past = today - timedelta(days=1)
        self.csv.write_bytes(HEADER + f"{past} 21:00:00,8,\n".encode() +
                             row(5)[:-1] + '"你\n好"\n'.encode() + f"{today} 02:00:00,3,\n".encode())
        before = self._simulate_upgrade()
        self.append(2)
        for _ in range(2):
            agg = self.processor.process_data()
            self.assertEqual(agg["hourly"], {str(today): {"12": 7, "02": 3}})
            self.assertEqual(agg["total"], before["total"] + 2)
            self.assertEqual(agg["daily"], {str(past): 8, str(today): 10})
            self.assertEqual(sum(agg["monthly"].values()), 18)
            self.assertEqual(sum(agg["yearly"].values()), 18)

    def test_backfill_alone_persists_once_and_empty_prefix_is_cached(self):
        self.append(7)
        before = self._simulate_upgrade()
        self.assertEqual(self.processor.process_data(), before)
        with patch.object(core, "_prefix_hours") as scan, patch.object(core, "_atomic_json") as save:
            self.assertEqual(self.processor.process_data(), before)
            scan.assert_not_called()
            save.assert_not_called()
        self.processor.clear_csv()
        self._simulate_upgrade()
        with patch.object(core, "_prefix_hours", wraps=core._prefix_hours) as scan, \
                patch.object(core, "_atomic_json") as save:
            for _ in range(3):
                self.assertEqual(self.processor.process_data()["hourly"], {})
            scan.assert_called_once()
            save.assert_not_called()

    def test_rewritten_prefix_is_never_backfilled(self):
        self.append(5)
        self._simulate_upgrade()
        self.csv.write_bytes(HEADER + row(9))
        with patch.object(core, "_prefix_hours") as scan:
            agg = self.processor.process_data()
            scan.assert_not_called()
        self.assertEqual(agg["hourly"], {str(date.today()): {"12": 9}})
        self.assertEqual(agg["total"], 14)
