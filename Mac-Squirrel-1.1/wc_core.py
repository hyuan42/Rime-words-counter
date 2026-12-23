"""
版本: 字数统计工具-鼠须管-共享数据层 (wc_core.py) 1.1
作者: hyuan
Github仓库: https://github.com/hyuan42/Rime-words-counter
时间: 2026-06-26

脚本功能：
1、多进程共享的数据核心层。负责读取 RIME 输入法写入的 CSV 上屏记录，
2、将增量字数累加到本地 JSON 历史文件，支持多设备聚合与分时统计、
3、日期翻转检测、定时自动清空 CSV，并通过事件总线向 GUI/状态栏推送更新。
"""

from __future__ import annotations

import csv
import json
import os
import socket
import sys
import tempfile
import threading
import time
import zlib
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional

import portalocker

SCHEMA_VERSION = 3


# ============ 路径与配置 ============
APP_NAME = "RimeWordsCounter"


def is_frozen() -> bool:
    """打包后的可执行文件运行时返回 True（py2app / PyInstaller 都设置 sys.frozen）。"""
    return getattr(sys, "frozen", False)


def app_support_dir() -> Path:
    """跨平台返回应用专属配置目录。"""
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / APP_NAME
    if sys.platform.startswith("win"):
        return Path(os.environ.get("APPDATA", str(Path.home()))) / APP_NAME
    return Path.home() / ".config" / APP_NAME


def rime_user_dir() -> Path:
    """返回 RIME (鼠须管/小狼毫) 默认用户目录。"""
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Rime"
    if sys.platform.startswith("win"):
        return Path(os.environ.get("APPDATA", str(Path.home()))) / "Rime"
    return Path.home() / ".config" / "ibus" / "rime"


def default_csv_path() -> Path:
    return rime_user_dir() / "py_wordscounter" / "words_input.csv"


def default_json_path() -> Path:
    return app_support_dir() / "words_count_history.json"


def config_path() -> Path:
    return app_support_dir() / "config.json"


def log_path() -> Path:
    return app_support_dir() / "app.log"


# ============ 日志：把所有 print 输出统一写到 app.log（带轮转）============
class _TeeWriter:
    """同时写到原 stdout 和日志文件；每行带时间戳和进程标签。"""
    def __init__(self, original, file_obj, tag: str):
        self._original = original
        self._file = file_obj
        self._tag = tag
        self._buf = ""
        self._lock = threading.Lock()

    def write(self, data):
        try:
            self._original.write(data)
            self._original.flush()
        except Exception:
            pass
        with self._lock:
            self._buf += data
            while "\n" in self._buf:
                line, self._buf = self._buf.split("\n", 1)
                stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                try:
                    self._file.write(f"[{stamp}] [{self._tag}] {line}\n")
                    self._file.flush()
                except Exception:
                    pass

    def flush(self):
        try:
            self._original.flush()
        except Exception:
            pass
        try:
            self._file.flush()
        except Exception:
            pass


def _rotate_log_if_needed(path: Path, max_bytes: int = 1_000_000, keep: int = 3):
    """超过 max_bytes 就把当前文件转储成 .1，.1 转 .2，依此类推；超 keep 个删除。"""
    try:
        if not path.exists() or path.stat().st_size < max_bytes:
            return
        # 从最老的开始往后挪
        for i in range(keep, 0, -1):
            old = path.with_suffix(path.suffix + f".{i}")
            new = path.with_suffix(path.suffix + f".{i + 1}")
            if old.exists():
                if i == keep:
                    old.unlink()  # 最老的删掉
                else:
                    old.rename(new)
        # 当前文件 → .1
        path.rename(path.with_suffix(path.suffix + ".1"))
    except OSError as e:
        print(f"[log] 轮转失败: {e}", file=sys.__stderr__)


_logger_setup = False


def setup_logger(tag: str):
    """把当前进程的 stdout/stderr 重定向到 app.log（双写到原 std），并在头部加分隔符。

    只在 config.json 的 enable_log=true 时才启用。
    tag: 进程标签（"statusbar" / "gui" / "settings"）
    """
    global _logger_setup
    if _logger_setup:
        return
    _logger_setup = True

    # 检查配置开关
    try:
        cfg = load_config()
        if not cfg.enable_log:
            return  # 日志功能未启用，stdout/stderr 保持原状
    except Exception:
        return  # 配置读取失败，安全起见不启用日志

    try:
        path = log_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        _rotate_log_if_needed(path)
        f = open(path, "a", encoding="utf-8", buffering=1)  # line buffered
        # 启动分隔符（方便用户在长日志里定位）
        stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        f.write(f"\n========== [{stamp}] [{tag}] 进程启动 PID={os.getpid()} ==========\n")
        f.flush()

        sys.stdout = _TeeWriter(sys.__stdout__, f, tag)
        sys.stderr = _TeeWriter(sys.__stderr__, f, tag)
    except Exception as e:
        print(f"[log] setup_logger 失败: {e}", file=sys.__stderr__)


_DEFAULT_CONFIG_TEMPLATE = """{
  "_comment": "字数统计工具配置文件。修改后即时生效。可以直接在【设置】窗口中修改对应的参数，或者在该文件中手动修改",
  "csv_path": "",
  "_csv_path_help": "RIME 上屏 CSV 路径。留空 = 自动用 RIME 用户目录下的 py_wordscounter/words_input.csv，要和 words_counter.lua 里的 CUSTOM_CSV_PATH 保持一致。",
  "json_path": "",
  "_json_path_help": "字数统计 JSON 历史文件。留空 = 放到本应用配置目录。多设备同步建议改到 iCloud/OneDrive/Dropbox 等云盘路径。",
  "device_id": "",
  "_device_id_help": "本设备唯一标识。留空 = 使用机器名（hostname）。多设备时务必各不相同。",
  "auto_clear_csv": true,
  "clear_hour": 0,
  "clear_minute": 0,
  "clear_interval_days": 1,
  "_clear_help": "auto_clear_csv=true 时，每隔 clear_interval_days 天的 clear_hour:clear_minute 自动清空 CSV。1=每天清空，7=每周清空。",
  "enable_log": true,
  "_enable_log_help": "是否启用日志功能（写入 app.log 文件，方便排查问题）。默认开启。",
  "enable_plaintext": false,
  "_enable_plaintext_help": "是否开启明文版采集,开启后 CSV 第三列记录上屏原文。"
}
"""


class Config:
    def __init__(self, raw: dict):
        self._raw = raw

    @property
    def csv_path(self) -> Path:
        v = self._raw.get("csv_path") or ""
        return Path(v).expanduser() if v else default_csv_path()

    @property
    def json_path(self) -> Path:
        v = self._raw.get("json_path") or ""
        return Path(v).expanduser() if v else default_json_path()

    @property
    def device_id(self) -> str:
        v = (self._raw.get("device_id") or "").strip()
        if v:
            return v
        host = socket.gethostname().split(".")[0] or "default"
        return host

    @property
    def auto_clear_csv(self) -> bool:
        return bool(self._raw.get("auto_clear_csv", True))

    @property
    def clear_hour(self) -> int:
        return int(self._raw.get("clear_hour", 0))

    @property
    def clear_minute(self) -> int:
        return int(self._raw.get("clear_minute", 0))

    @property
    def clear_interval_days(self) -> int:
        """清理间隔（天）。1=每天，7=每周。最小 1。"""
        return max(1, int(self._raw.get("clear_interval_days", 1)))

    @property
    def enable_log(self) -> bool:
        """是否启用日志记录到 app.log。默认 True。"""
        return bool(self._raw.get("enable_log", True))

    @property
    def enable_plaintext(self) -> bool:
        """是否开启明文采集（CSV 第三列记录上屏原文）。默认 False。"""
        return bool(self._raw.get("enable_plaintext", False))


def load_config() -> Config:
    """读取配置文件；不存在则用默认模板创建一份。"""
    cfg_path = config_path()
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    if not cfg_path.exists():
        cfg_path.write_text(_DEFAULT_CONFIG_TEMPLATE, encoding="utf-8")
        raw: dict = {}
    else:
        try:
            raw = json.loads(cfg_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as e:
            print(f"[config] 读取失败，使用默认配置: {e}")
            raw = {}
    cfg = Config(raw)
    # 提前把目标目录建好，避免后续写文件时报错；失败不致命（用默认路径兜底）
    for p in (cfg.csv_path, cfg.json_path):
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            print(f"[config] 无法创建目录 {p.parent}: {e}")
    return cfg


def _atomic_json(path: Path, data: dict, *, exclusive: bool = False) -> None:
    """先写完同目录临时文件，再一次性发布，避免读到半份历史或配置。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            json.dump(data, out, indent=2, ensure_ascii=False)
            out.write("\n")
            out.flush()
            os.fsync(out.fileno())
        if exclusive:
            os.link(name, path)
        else:
            os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


_locked_history = threading.local()


@contextmanager
def _history_lock(json_path: str):
    # 历史文件会被原子替换，锁必须位于独立、稳定的文件上。
    path = Path(json_path).resolve()
    # 保存配置时更名需要在同一线程内复用已持有的目标锁。
    previous = getattr(_locked_history, "path", None)
    if path == previous:
        yield
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with safe_file(str(path) + ".lock", "a"):
        _locked_history.path = path
        try:
            yield
        finally:
            _locked_history.path = previous


def save_config(updates: dict, *, use_existing: bool = False) -> None:
    """将历史快照复制到新路径。配置保存成功前，原路径始终有效。"""
    path = config_path()
    raw = json.loads(path.read_text(encoding="utf-8") if path.exists() else _DEFAULT_CONFIG_TEMPLATE)
    old = Config(raw)
    new = Config({**raw, **updates})
    source, target = old.json_path.resolve(), new.json_path.resolve()
    rename = not use_existing and old.device_id != new.device_id
    if source == target:
        if not rename:
            _atomic_json(path, new._raw)
            return
        # 热重载可在配置写入后立即启动新处理器。更名完成前，阻止它重读本机 CSV。
        with _history_lock(str(target)):
            _atomic_json(path, new._raw)
            try:
                rename_device(str(target), old.device_id, new.device_id)
            except Exception:
                _atomic_json(path, raw)
                raise
        return
    if target in (path.resolve(), new.csv_path.resolve()):
        raise ValueError("历史文件须与配置文件和输入记录使用不同路径")
    with _history_lock(str(source)):
        if target.exists():
            if not use_existing:
                raise FileExistsError(target)
            data = json.loads(target.read_text(encoding="utf-8"))
            if not isinstance(data, dict) or data.get("schema", 1) not in (1, 2, SCHEMA_VERSION):
                raise ValueError("目标文件不是支持的历史记录")
            if data.get("schema", 1) == 1 and "daily" not in data:
                raise ValueError("目标文件缺少历史数据")
            if data.get("schema", 1) >= 2 and not isinstance(data.get("devices"), dict):
                raise ValueError("目标文件缺少设备数据")
            _aggregate(_migrate(data, new.device_id))
        elif use_existing:
            raise FileNotFoundError(target)
        else:
            snapshot = _ensure_json(str(source), old.device_id)
            if rename:
                rename_device(str(target), old.device_id, new.device_id, snapshot=snapshot)
            else:
                _atomic_json(target, snapshot, exclusive=True)
        _atomic_json(path, new._raw)


def lua_path() -> Path:
    """返回 RIME 用户目录下的 words_counter.lua 路径。"""
    return rime_user_dir() / "lua" / "words_counter.lua"


def _bundled_lua_path() -> Optional[Path]:
    """返回 app 包内或源码目录下的 words_counter.lua，找不到返回 None。"""
    # py2app 打包后设置 RESOURCEPATH 指向 Contents/Resources
    resource_path = os.environ.get("RESOURCEPATH")
    if resource_path:
        p = Path(resource_path) / "words_counter.lua"
        if p.exists():
            return p
    # 源码运行：__file__ 同目录
    p = Path(__file__).parent / "words_counter.lua"
    if p.exists():
        return p
    return None


def sync_lua_plaintext(enable: bool) -> tuple[bool, str]:
    """将 RIME 用户目录的 words_counter.lua 中 ENABLE_PLAINTEXT 同步为 enable。

    若安装的是旧版（无 ENABLE_PLAINTEXT 行），自动用打包内的新版覆盖后再写入。
    返回 (成功, 信息)。
    """
    import re
    path = lua_path()
    new_val = "true" if enable else "false"

    def _patch(text: str) -> tuple[str, int]:
        return re.subn(
            r"^(local ENABLE_PLAINTEXT\s*=\s*)(true|false)(\s*--.*)?$",
            lambda m: f"{m.group(1)}{new_val}  -- true = 第三列记录上屏原文",
            text,
            count=1,
            flags=re.MULTILINE,
        )

    try:
        if path.exists():
            text = path.read_text(encoding="utf-8")
            new_text, count = _patch(text)
            if count == 0:
                # 旧版 lua，没有 ENABLE_PLAINTEXT 行 → 用新版覆盖
                bundled = _bundled_lua_path()
                if bundled is None:
                    return False, "找不到内置新版 Lua 文件，无法自动升级"
                text = bundled.read_text(encoding="utf-8")
                new_text, count = _patch(text)
                if count == 0:
                    return False, "内置 Lua 文件中也未找到 ENABLE_PLAINTEXT，请联系开发者"
        else:
            # 用户还未安装，从 bundle 直接部署
            bundled = _bundled_lua_path()
            if bundled is None:
                return False, f"未找到 Lua 文件且找不到内置版本：{path}"
            path.parent.mkdir(parents=True, exist_ok=True)
            text = bundled.read_text(encoding="utf-8")
            new_text, count = _patch(text)
            if count == 0:
                return False, "内置 Lua 文件中未找到 ENABLE_PLAINTEXT，请联系开发者"

        path.write_text(new_text, encoding="utf-8")
        return True, f"已将 ENABLE_PLAINTEXT 更新为 {new_val}"
    except OSError as e:
        return False, f"写入失败: {e}"



@contextmanager
def safe_file(path: str, mode: str, retries: int = 3, delay: float = 0.1):
    """以 with 形式安全打开文件：自动重试 + 文件锁 + 退出时显式 unlock。

    只读模式拿共享锁 (LOCK_SH)，写入模式拿排他锁 (LOCK_EX)。
    """
    lock_type = portalocker.LOCK_SH if ("r" in mode and "+" not in mode) else portalocker.LOCK_EX
    last_err: Optional[Exception] = None
    f = None
    for attempt in range(retries):
        try:
            f = open(path, mode, encoding="utf-8")
            portalocker.lock(f, lock_type)
            break
        except (IOError, OSError, portalocker.LockException) as e:
            last_err = e
            if f is not None:
                try:
                    f.close()
                except Exception:
                    pass
                f = None
            if attempt == retries - 1:
                raise IOError(f"文件访问失败: {path} ({e})") from e
            time.sleep(delay)
    assert f is not None
    try:
        yield f
    finally:
        try:
            portalocker.unlock(f)
        except Exception:
            pass
        try:
            f.close()
        except Exception:
            pass


# ============ 事件回调总线 ============
class _CallbackBus:
    """简单的线程安全回调注册表，让 GUI / 状态栏等订阅"数据更新"事件。"""

    def __init__(self):
        self._lock = threading.Lock()
        self._callbacks: list[Callable[[dict], None]] = []

    def subscribe(self, cb: Callable[[dict], None]) -> None:
        with self._lock:
            if cb not in self._callbacks:
                self._callbacks.append(cb)

    def unsubscribe(self, cb: Callable[[dict], None]) -> None:
        with self._lock:
            if cb in self._callbacks:
                self._callbacks.remove(cb)

    def emit(self, payload: dict) -> None:
        with self._lock:
            cbs = list(self._callbacks)
        for cb in cbs:
            try:
                cb(payload)
            except Exception as e:
                print(f"[wc_core] 回调执行失败: {e}")


bus = _CallbackBus()


# ============ JSON schema v3 helpers ============
# 存储结构：
#   顶层 daily/monthly/yearly/total = 历史聚合数据（昨天及以前）
#   devices[x].today_count = 今天这台设备累计的字数（跨设备加总显示）
#   每天 00:00 自动把 today_count 汇合进历史，然后清零

def _empty_device_node() -> dict:
    return {"today_count": 0, "today_hourly": {}, "csv_offset": 0, "csv_inode": ""}


def _add_hour(hours: dict, hour: str, count: int) -> None:
    value = int(hours.get(hour, 0)) + int(count)
    if value > 0:
        hours[hour] = value
    else:
        hours.pop(hour, None)


def _merge_hours(hourly: dict, day: str, hours: dict) -> None:
    if hours:
        target = hourly.setdefault(day, {})
        for hour, count in hours.items():
            _add_hour(target, hour, count)


def _add_to_historical(state: dict, day_str: str, cnt: int, hour_str: str | None = None) -> None:
    """把 cnt 字加进历史的 daily/monthly/yearly/total。"""
    state["daily"][day_str] = state["daily"].get(day_str, 0) + cnt
    state["monthly"][day_str[:7]] = state["monthly"].get(day_str[:7], 0) + cnt
    state["yearly"][day_str[:4]] = state["yearly"].get(day_str[:4], 0) + cnt
    state["total"] = state.get("total", 0) + cnt
    if hour_str is not None and cnt:
        _add_hour(state["hourly"].setdefault(day_str, {}), hour_str, cnt)


def _flush_day(state: dict, day_str: str, device_id: str) -> None:
    """把指定设备当天的 today_count 汇合进历史，然后清零。"""
    node = state.get("devices", {}).get(device_id)
    if node is None:
        return
    cnt = int(node.get("today_count", 0))
    if cnt > 0:
        _add_to_historical(state, day_str, cnt)
        _merge_hours(state["hourly"], day_str, node.get("today_hourly", {}))
        node["today_count"] = 0
    node["today_hourly"] = {}


def _migrate(raw: dict, device_id: str) -> dict:
    """把任意旧 schema 升级到 v3。"""
    from datetime import date as _date
    if raw.get("schema") == SCHEMA_VERSION:
        raw.setdefault("hourly", {})
        raw.setdefault("devices", {}).setdefault(device_id, _empty_device_node())
        for node in raw["devices"].values():
            node.setdefault("today_hourly", {})
        return raw

    state: dict = {
        "schema": SCHEMA_VERSION,
        "today": _date.today().isoformat(),
        "daily": {}, "monthly": {}, "yearly": {}, "total": 0, "hourly": {},
        "devices": {},
    }

    if raw.get("schema") == 2:
        # v2: 各设备各有 daily/monthly/yearly/total，全部合并进历史
        for dev_name, dev_node in raw.get("devices", {}).items():
            for k, v in dev_node.get("daily", {}).items():
                state["daily"][k] = state["daily"].get(k, 0) + int(v)
            for k, v in dev_node.get("monthly", {}).items():
                state["monthly"][k] = state["monthly"].get(k, 0) + int(v)
            for k, v in dev_node.get("yearly", {}).items():
                state["yearly"][k] = state["yearly"].get(k, 0) + int(v)
            state["total"] += int(dev_node.get("total", 0))
            state["devices"][dev_name] = {
                **_empty_device_node(),
                "csv_offset": dev_node.get("csv_offset", 0),
                "csv_inode": dev_node.get("csv_inode", ""),
            }
    else:
        # v1 扁平格式
        state["daily"] = dict(raw.get("daily", {}))
        state["monthly"] = dict(raw.get("monthly", {}))
        state["yearly"] = dict(raw.get("yearly", {}))
        state["total"] = int(raw.get("total", 0))

    state["devices"].setdefault(device_id, _empty_device_node())
    return state


def _aggregate(state: dict) -> dict:
    """历史数据 + 今天各设备 today_count 加总 → 展示用的聚合视图。"""
    from datetime import date as _date
    today_str = _date.today().isoformat()
    # 只有 state["today"] 确实是今天，today_count 才计入今日
    # 否则说明 JSON 是旧的（尚未被 process_data flush），旧 today_count 不展示为今日
    hourly = {day: dict(hours) for day, hours in state.get("hourly", {}).items()}
    today_total = 0
    if state.get("today") == today_str:
        for node in state.get("devices", {}).values():
            today_total += int(node.get("today_count", 0))
            _merge_hours(hourly, today_str, node.get("today_hourly", {}))

    daily = dict(state.get("daily", {}))
    monthly = dict(state.get("monthly", {}))
    yearly = dict(state.get("yearly", {}))
    total = int(state.get("total", 0))

    if today_total > 0:
        daily[today_str] = daily.get(today_str, 0) + today_total
        monthly[today_str[:7]] = monthly.get(today_str[:7], 0) + today_total
        yearly[today_str[:4]] = yearly.get(today_str[:4], 0) + today_total
        total += today_total

    return {"daily": daily, "monthly": monthly, "yearly": yearly, "total": total,
            "hourly": hourly}


def _ensure_json(json_path: str, device_id: str) -> dict:
    """读取 JSON 文件并升级到 v3；不存在时返回内存初始状态（由写入阶段原子落盘）。"""
    try:
        with open(json_path, encoding="utf-8") as src:
            return _migrate(json.load(src), device_id)
    except FileNotFoundError:
        return _migrate({}, device_id)


def _same_csv(saved: str, stat: os.stat_result, identity: str) -> bool:
    if not saved or saved == identity:
        return True
    # 旧版记录为 inode-ctime-size，追加时后两项都会改变。
    inode, sep, _ = saved.partition("-")
    return bool(sep and inode == str(stat.st_ino))


def _checkpoint(src, offset: int) -> int:
    """兼容只保存已读末尾 256 字节校验值的旧游标。"""
    start = max(0, offset - 256)
    src.seek(start)
    return zlib.crc32(src.read(offset - start))


def _crc_range(src, start: int, end: int, crc: int = 0) -> int:
    """分块计算原始字节的 CRC32，追加记录时沿用已校验的前缀值。"""
    src.seek(start)
    while start < end:
        chunk = src.read(min(end - start, 1024 * 1024))
        if not chunk:
            raise OSError("CSV 在读取期间被截断，稍后重试")
        crc = zlib.crc32(chunk, crc)
        start += len(chunk)
    return crc


def _resume_cursor(src, stat: os.stat_result, identity: str, node: dict) -> tuple[int, int]:
    offset = int(node.get("csv_offset", 0))
    if not 0 < offset <= stat.st_size:
        return 0, 0

    # 原文件可沿用旧游标。跨文件沿用偏移时，前缀与末尾两项校验必须齐全。
    same = _same_csv(node.get("csv_inode", ""), stat, identity)
    checkpoint = node.get("csv_checkpoint")
    expected = node.get("csv_prefix_crc")
    if not same and (checkpoint is None or expected is None):
        return 0, 0
    if checkpoint is not None and _checkpoint(src, offset) != checkpoint:
        return 0, 0
    crc = _crc_range(src, 0, offset)
    if expected is not None and crc != expected:
        return 0, 0
    return offset, crc


def _complete_lines(src, end=None):
    # Lua 缓冲刷出时可能只写入半个 UTF-8 字符，完整换行后再解码。
    while end is None or src.tell() < end:
        line = src.readline(-1 if end is None else end - src.tell())
        if not line.endswith(b"\n"):
            return
        yield line.decode("utf-8")


def _parse_entry(row):
    if len(row) >= 2:
        try:
            return datetime.fromisoformat(row[0]), int(row[1])
        except ValueError:
            pass
    return None


def _prefix_hours(src, offset, today):
    """只读已消费的完整记录。旧版可能已清理过 CSV，只补仍可确定的小时。"""
    src.seek(0)
    hours = {}
    reader = csv.reader(_complete_lines(src, offset), strict=True)
    try:
        if next(reader, [])[:2] != ["timestamp", "chinese_count"]:
            return {}
        for row in reader:
            entry = _parse_entry(row)
            if entry and entry[0].date().isoformat() == today:
                ts, count = entry
                _add_hour(hours, f"{ts.hour:02d}", count)
    except (csv.Error, UnicodeDecodeError):
        # 无法解析旧前缀时，仍按原游标处理新增记录。
        return {}
    return hours


# ============ 数据处理 ============
class DataProcessor:
    """读取 CSV、累加到 JSON 的核心逻辑。线程安全。"""

    def __init__(self, csv_path: str, json_path: str, device_id: str, *, managed: bool = False):
        self.managed = managed
        self.csv_path = os.fspath(csv_path)
        self.json_path = os.fspath(json_path)
        self.device_id = device_id
        self._empty_prefix = None

    # -------- 数据读取 --------
    def read_state(self) -> dict:
        """读取完整 state（不做累加），调用方通常关心 aggregate(state)。"""
        return _ensure_json(self.json_path, self.device_id)

    def aggregate(self) -> dict:
        return _aggregate(self.read_state())

    # -------- 增量处理 --------
    def process_data(self) -> dict:
        return self._process(clear=False)

    def _process(self, clear: bool) -> dict:
        from datetime import date
        csv_file = Path(self.csv_path)
        pending = Path(self.csv_path + ".pending")
        with _history_lock(self.json_path):
            if self.managed:
                cfg = load_config()
                if cfg.json_path.resolve() != Path(self.json_path).resolve() or cfg.device_id != self.device_id:
                    raise OSError("历史路径或设备名已切换，等待重载")
            state = self.read_state()
            day = date.today().isoformat()
            changed = state.get("today") != day
            if changed:
                if state.get("today"):
                    for device in state["devices"]:
                        _flush_day(state, state["today"], device)
                state["today"] = day

            node = state["devices"][self.device_id]
            if clear and csv_file.exists() and not pending.exists() and not node.get("rotated"):
                # 新上屏写入新文件，轮换之前打开的写入器仍可完成最后一行。
                self._consume(csv_file, state, node)
                if node["csv_offset"] != csv_file.stat().st_size:
                    raise ValueError("CSV 正在写入，稍后再清理")
                csv_file.rename(pending)
            if pending.exists():
                if Path(self.csv_path + ".writing").exists():
                    raise OSError("等待输入法完成 CSV 写入，下一轮继续结算")
                self._consume(pending, state, node)
                if node["csv_offset"] != pending.stat().st_size:
                    raise ValueError("CSV 尾部尚未完整，保留待结算文件")
                # 持久化旧文件的读取位置后才能删除。异常退出时可从该位置重试。
                node["rotated"] = True
                _atomic_json(Path(self.json_path), state)
                pending.unlink()
            if node.pop("rotated", False):
                node["csv_offset"] = 0
                node["csv_inode"] = ""
                node.pop("csv_checkpoint", None)
                node.pop("csv_prefix_crc", None)
                changed = True
            if clear and not csv_file.exists():
                csv_file.parent.mkdir(parents=True, exist_ok=True)
                with tempfile.NamedTemporaryFile(dir=csv_file.parent) as header:
                    header.write(b"timestamp,chinese_count,text\n")
                    header.flush()
                    try:
                        os.link(header.name, csv_file)
                    except FileExistsError:
                        pass  # Lua 已创建新文件
            changed = self._consume(csv_file, state, node) or changed
            if changed or not os.path.exists(self.json_path):
                _atomic_json(Path(self.json_path), state)
            agg = _aggregate(state)
        if changed or clear:
            bus.emit(agg)
        return agg

    def _consume(self, path: Path, state: dict, node: dict) -> bool:
        try:
            src = path.open("rb")
        except FileNotFoundError:
            return False
        with src:
            # 身份、大小和内容必须来自同一打开的文件，避免路径被中途替换。
            stat = os.fstat(src.fileno())
            birth = getattr(stat, "st_birthtime_ns", 0)
            identity = f"{stat.st_dev}:{stat.st_ino}:{birth}"
            start, prefix_crc = _resume_cursor(src, stat, identity, node)
            backfilled = False
            if start > 0 and node.get("today_count", 0) > 0 and not node.get("today_hourly"):
                # 仅在内存记住无可回填记录的游标，避免轮询反复扫描或写盘。
                prefix = (identity, start, prefix_crc, state["today"])
                if prefix != self._empty_prefix:
                    hours = _prefix_hours(src, start, state["today"])
                    if hours:
                        node["today_hourly"] = hours
                        backfilled = True
                    else:
                        self._empty_prefix = prefix
            offset = start
            src.seek(start)
            entries = []
            reader = csv.reader(_complete_lines(src), strict=True)
            try:
                for row in reader:
                    if offset == 0 and row[:2] != ["timestamp", "chinese_count"]:
                        raise ValueError("CSV 表头无效，保留原始记录")
                    header = offset == 0
                    offset = src.tell()
                    if not header and (entry := _parse_entry(row)):
                        entries.append(entry)
            except csv.Error:
                # 带换行的明文字段可能还未写完，保留上一条完整记录的偏移。
                if src.tell() < stat.st_size:
                    raise
            if not offset:
                return False  # 表头尚未写完，保留旧游标。
            cursor = {
                "csv_inode": identity,
                "csv_offset": offset,
                "csv_checkpoint": _checkpoint(src, offset),
                "csv_prefix_crc": _crc_range(src, start, offset, prefix_crc),
            }
        changed = any(node.get(key) != value for key, value in cursor.items())
        node.update(cursor)
        self._apply_entries(state, node, entries)
        return changed or bool(entries) or backfilled

    def _apply_entries(self, state: dict, node: dict, entries: list[tuple[datetime, int]]) -> None:
        """今天的字 → today_count；过去日期的字（app 跨夜未开）→ 历史。"""
        today_str = state.get("today", "")
        for ts, cnt in entries:
            day = ts.strftime("%Y-%m-%d")
            hour = f"{ts.hour:02d}"
            if day == today_str:
                node["today_count"] = node.get("today_count", 0) + cnt
                _add_hour(node["today_hourly"], hour, cnt)
            else:
                _add_to_historical(state, day, cnt, hour_str=hour)

    def clear_csv(self) -> bool:
        try:
            self._process(clear=True)
            return True
        except (OSError, ValueError, csv.Error, portalocker.LockException) as e:
            print(f"[wc_core] 清空 CSV 失败: {e}")
            return False


def rename_device(json_path: str, old_id: str, new_id: str, *, snapshot: dict | None = None) -> None:
    """合并当天统计并沿用本机游标。新路径先在快照中更名，再独占发布。"""
    if old_id == new_id:
        return
    with _history_lock(json_path):
        path = Path(json_path)
        if snapshot is None:
            if not path.exists():
                return
            raw = json.loads(path.read_text(encoding="utf-8"))
            # _migrate 会补齐当前设备，先检查旧名以免重试时创建空节点。
            if old_id not in raw.get("devices", {}):
                return
            state = _migrate(raw, old_id)
        else:
            state = snapshot
        devices = state["devices"]
        old = devices.pop(old_id)
        if new_id not in devices:
            devices[new_id] = old
        else:
            new = devices[new_id]
            new["today_count"] = int(new.get("today_count", 0)) + int(old.get("today_count", 0))
            for hour, count in old["today_hourly"].items():
                _add_hour(new["today_hourly"], hour, count)
            if int(old.get("csv_offset", 0)) > 0 or old.get("rotated"):
                # 游标作为整体替换，避免把目标节点的校验值或轮换状态套在旧偏移上。
                for key in ("csv_offset", "csv_inode", "csv_checkpoint", "csv_prefix_crc", "rotated"):
                    if key in old:
                        new[key] = old[key]
                    else:
                        new.pop(key, None)
        _atomic_json(path, state, exclusive=snapshot is not None)


# ============ 定时器：不再依赖 schedule，避免 1 小时步长导致的延迟 ============
def _last_clear_state_file() -> Path:
    """持久化"上次清理时间"，保证 app 重启后还知道距离上次清理的天数。"""
    return app_support_dir() / ".last_clear_time"


def _read_last_clear_time() -> Optional[datetime]:
    p = _last_clear_state_file()
    if not p.exists():
        return None
    try:
        return datetime.fromisoformat(p.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return None


def _write_last_clear_time(t: datetime) -> None:
    p = _last_clear_state_file()
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(t.isoformat(), encoding="utf-8")
    except OSError as e:
        print(f"[wc_core] 写入清理时间戳失败: {e}")


class _DailyScheduler:
    """可取消的间隔定时任务：每隔 interval_days 天的 hour:minute 执行 callback。"""
    def __init__(self, callback: Callable[[], None], hour: int, minute: int, interval_days: int = 1):
        self._stop_event = threading.Event()
        self._callback = callback
        self._hour = hour
        self._minute = minute
        self._interval_days = max(1, interval_days)
        self._thread = threading.Thread(target=self._runner, daemon=True, name="wc_daily_scheduler")
        self._thread.start()

    def _next_target(self) -> datetime:
        """计算下次触发时间：以"上次执行时间"为基准，加 interval_days 天后的 HH:MM。
        若没有上次记录，按"今天 HH:MM"，已过则跳到 interval_days 天后。
        """
        from datetime import timedelta
        now = datetime.now()
        last = _read_last_clear_time()
        if last is not None:
            # 基于上次执行时间 + interval_days 天
            base_date = last.date() + timedelta(days=self._interval_days)
            target = datetime.combine(base_date, datetime.min.time()).replace(
                hour=self._hour, minute=self._minute)
        else:
            # 首次运行：今天 HH:MM 没过就用今天，过了就加 interval_days 天
            target = now.replace(hour=self._hour, minute=self._minute, second=0, microsecond=0)
            if target <= now:
                target = target + timedelta(days=self._interval_days)
        # 确保目标时间在未来（防止配置变化、时钟漂移导致目标在过去）
        while target <= now:
            target = target + timedelta(days=self._interval_days)
        return target

    def _runner(self):
        while not self._stop_event.is_set():
            target = self._next_target()
            wait_s = max(1.0, (target - datetime.now()).total_seconds())
            print(f"[scheduler] 下次清理: {target.strftime('%Y-%m-%d %H:%M:%S')} "
                  f"(间隔 {self._interval_days} 天)")
            # 用 wait 而不是 sleep，支持提前唤醒
            if self._stop_event.wait(timeout=wait_s):
                break  # 被 stop() 唤醒
            try:
                self._callback()
                _write_last_clear_time(datetime.now())
            except Exception as e:
                print(f"[wc_core] 定时任务执行失败: {e}")

    def stop(self):
        """停止定时器（提前唤醒线程）。"""
        self._stop_event.set()


def schedule_daily(callback: Callable[[], None], hour: int = 0, minute: int = 0,
                    interval_days: int = 1) -> _DailyScheduler:
    """每隔 interval_days 天的 hour:minute 执行 callback，返回可取消的 scheduler。

    interval_days=1 即每天，=7 即每周。
    """
    return _DailyScheduler(callback, hour, minute, interval_days)

