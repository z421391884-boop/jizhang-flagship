# -*- coding: utf-8 -*-
"""
记账旗舰版 3.0 - pywebview + WebView2 桌面版
- 不再依赖外部浏览器 / Eel / 本地端口固定
- 所有数据自动保存到用户指定文件夹（data.json + backups + assets + music）
- 保留原有 HTML/CSS/JS 布局与功能
"""
from __future__ import annotations

import base64
import ctypes
import hashlib
import hmac
import json
import logging
import mimetypes
import os
import re
import secrets
import shutil
import socket
import sys
import threading
import time
import urllib.parse
import uuid
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

APP_NAME = "记账旗舰版"
APP_VERSION = "3.1.5"
APP_ID = "JZQJB.Desktop.3"

IS_FROZEN = getattr(sys, "frozen", False)
BASE_DIR = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
if not IS_FROZEN:
    BASE_DIR = Path(__file__).resolve().parent

CONFIG_DIR = Path(os.environ.get("APPDATA", Path.home())) / APP_NAME
CONFIG_FILE = CONFIG_DIR / "config.json"
LOG_FILE = CONFIG_DIR / "app.log"
DEFAULT_DATA_DIR = Path.home() / "Documents" / "记账旗舰版数据"

STORE_VERSION = 2
LEGACY_DATA_NAME = "accounting_data.json"
STORE_NAME = "data.json"

BACKUP_MIN_INTERVAL = 600          # 两次自动备份的最小间隔（秒）
BACKUP_KEEP = 30                   # 最多保留的自动备份份数
BACKUP_STATE_NAME = ".backup-state.json"

PASSWORD_ITERATIONS = 200000
DEFAULT_PASSWORD = "12315"
DEFAULT_WINDOW_WIDTH = 1500
DEFAULT_WINDOW_HEIGHT = 950
MIN_WINDOW_WIDTH = 1000
MIN_WINDOW_HEIGHT = 650


def _hash_password(password: str, salt_hex: Optional[str] = None) -> Tuple[str, str]:
    salt = bytes.fromhex(salt_hex) if salt_hex else secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PASSWORD_ITERATIONS)
    return digest.hex(), salt.hex()


def _verify_password_hash(password: str, digest_hex: str, salt_hex: str) -> bool:
    try:
        digest = hashlib.pbkdf2_hmac(
            "sha256", password.encode("utf-8"), bytes.fromhex(salt_hex), PASSWORD_ITERATIONS
        ).hex()
        return hmac.compare_digest(digest, digest_hex)
    except Exception:
        return False


def get_screen_size() -> Tuple[int, int]:
    try:
        user32 = ctypes.windll.user32
        width = int(user32.GetSystemMetrics(0))
        height = int(user32.GetSystemMetrics(1))
        if width > 0 and height > 0:
            return width, height
    except Exception:
        pass
    return 1920, 1080

MUSIC_EXTS = {".mp3", ".wav", ".flac", ".m4a", ".aac", ".ogg", ".wma", ".opus"}
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".ico"}

log = logging.getLogger(APP_NAME)


def setup_logging() -> None:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    log.setLevel(logging.INFO)
    if not log.handlers:
        handler = logging.FileHandler(LOG_FILE, encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        log.addHandler(handler)
        try:
            stream = logging.StreamHandler()
            stream.setFormatter(logging.Formatter("%(message)s"))
            log.addHandler(stream)
        except Exception:
            pass


def json_dumps(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def safe_float(value: Any, default: float = 0.0) -> float:
    try:
        result = float(value)
        return result if result == result and result not in (float("inf"), float("-inf")) else default
    except Exception:
        return default


def legacy_to_store(data: Dict[str, Any]) -> Dict[str, str]:
    """把旧版 accounting_data.json / 浏览器导出的 JSON 转成 localStorage 键值表。"""
    store: Dict[str, str] = {}

    def put(key: str, value: Any) -> None:
        if value is None:
            return
        if isinstance(value, str):
            store[key] = value
        else:
            store[key] = json_dumps(value)

    ledgers = data.get("ledgers")
    if not isinstance(ledgers, dict) and isinstance(data.get("总账单"), list):
        ledgers = {"总账单": data.get("总账单")}
    if isinstance(ledgers, dict):
        put("accountingLedgers", ledgers)

    for src, dst in (
        ("currentLedger", "currentLedger"),
        ("当前账本", "currentLedger"),
        ("categories", "accountingCategories"),
        ("分类", "accountingCategories"),
        ("budget", "budget"),
        ("deletedMonths", "deletedMonths"),
        ("wheelFoods", "wheelFoods"),
        ("wishlist", "accountingWishlist_v2"),
        ("ledgerExpanded", "ledgerExpanded"),
        ("monthStatVisible", "monthStatVisible"),
        ("futureVisible", "futureCardVisible"),
        ("fontSize", "appFontSize"),
        ("catBoxState", "catBoxState"),
        ("wallpaper", "wallpaper"),
        ("gifData", "gifData"),
        ("emojiData", "emojiData"),
        ("accountingTrash", "accountingTrash"),
        ("budgets", "budgets"),
    ):
        if src in data and data[src] is not None:
            put(dst, data[src])

    cookbook = data.get("cookbook")
    if isinstance(cookbook, dict):
        mapping = {
            "recipes": "cookbook_recipes_v3",
            "weekMenus": "cookbook_week_menu_v2",
            "mealPrices": "cookbook_meal_prices",
            "takeoutCategory": "cookbook_takeout_category",
            "viewYear": "cookbook_view_year",
            "viewMonth": "cookbook_view_month",
            "deletedMonths": "cookbook_deleted_months",
        }
        for src, dst in mapping.items():
            if src in cookbook and cookbook[src] is not None:
                put(dst, cookbook[src])

    settings = data.get("settings")
    if isinstance(settings, dict):
        for src, dst in (
            ("fontSize", "appFontSize"),
            ("ledgerExpanded", "ledgerExpanded"),
            ("monthStatVisible", "monthStatVisible"),
            ("futureVisible", "futureCardVisible"),
            ("catBoxState", "catBoxState"),
        ):
            if src in settings and settings[src] is not None:
                put(dst, settings[src])

    # 旧版主程序 collectAllData 里的额外字段
    if "总账单" in data and isinstance(data["总账单"], list) and "accountingLedgers" not in store:
        put("accountingLedgers", {"总账单": data["总账单"]})

    return store


class StoreManager:
    def __init__(self, data_dir: Path):
        self.lock = threading.RLock()
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.store_path = self.data_dir / STORE_NAME
        self.backup_dir = self.data_dir / "backups"
        self.backup_dir.mkdir(parents=True, exist_ok=True)
        self.assets_dir = self.data_dir / "assets"
        self.assets_dir.mkdir(parents=True, exist_ok=True)
        self.data: Dict[str, str] = {}
        self.ts: int = 0
        self.saved_at: str = ""
        self.last_backup = 0.0
        self.last_backup_fp = ""
        self._backup_state_path = self.backup_dir / BACKUP_STATE_NAME
        self._load_backup_state()
        self.load()

    def _read_json(self, path: Path) -> Optional[Any]:
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:
            log.warning("读取 %s 失败: %s", path, exc)
            return None

    def load(self) -> None:
        with self.lock:
            if self.store_path.exists():
                payload = self._read_json(self.store_path)
                if isinstance(payload, dict):
                    data = payload.get("data")
                    if isinstance(data, dict):
                        self.data = {str(k): v if isinstance(v, str) else json_dumps(v) for k, v in data.items()}
                        self.ts = int(payload.get("ts") or 0)
                        self.saved_at = str(payload.get("savedAt") or "")
                        return
                # 兼容直接把键值表放在顶层的文件
                if payload and all(isinstance(k, str) for k in payload.keys()):
                    self.data = {str(k): v if isinstance(v, str) else json_dumps(v) for k, v in payload.items()}
                    self.ts = int(time.time() * 1000)
                    return

            # 1) 同目录旧文件
            legacy = None
            for candidate in (self.data_dir / LEGACY_DATA_NAME, DEFAULT_DATA_DIR / LEGACY_DATA_NAME):
                if candidate.exists() and candidate != self.store_path:
                    legacy = self._read_json(candidate)
                    if isinstance(legacy, dict):
                        log.info("从旧数据迁移: %s", candidate)
                        break
            if isinstance(legacy, dict):
                self.data = legacy_to_store(legacy)
                self.ts = int(time.time() * 1000)
                self.save(self.data, self.ts)
            else:
                self.data = {}
                self.ts = int(time.time() * 1000)

    @staticmethod
    def _fingerprint_file(path: Path) -> str:
        """数据内容指纹：只计算 data 部分，忽略 savedAt / ts 这类每次都变的字段。"""
        try:
            raw = path.read_bytes()
        except Exception:
            return ""
        try:
            payload = json.loads(raw.decode("utf-8"))
        except Exception:
            return hashlib.sha256(raw).hexdigest()
        if isinstance(payload, dict) and isinstance(payload.get("data"), dict):
            raw = json.dumps(payload["data"], ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
        return hashlib.sha256(raw).hexdigest()

    def _load_backup_state(self) -> None:
        """读取上次备份的时间与内容指纹，避免每次重启后节流归零。"""
        try:
            state = json.loads(self._backup_state_path.read_text(encoding="utf-8"))
        except Exception:
            state = None
        if isinstance(state, dict):
            try:
                self.last_backup = float(state.get("lastBackupAt") or 0.0)
            except Exception:
                self.last_backup = 0.0
            fp = state.get("fingerprint")
            self.last_backup_fp = fp if isinstance(fp, str) else ""
        if self.last_backup_fp:
            return
        # 没有状态文件（老版本升级上来）时，用最新一份备份推断，避免升级后首启多出一份重复备份
        try:
            files = sorted(self.backup_dir.glob("backup-*.json"), key=lambda p: p.name)
        except Exception:
            files = []
        if not files:
            return
        newest = files[-1]
        self.last_backup_fp = self._fingerprint_file(newest)
        if not self.last_backup:
            try:
                stamp = re.match(r"backup-(\d{8}-\d{6})", newest.stem)
                self.last_backup = datetime.strptime(stamp.group(1), "%Y%m%d-%H%M%S").timestamp() if stamp else 0.0
            except Exception:
                self.last_backup = 0.0

    def _save_backup_state(self) -> None:
        try:
            self._backup_state_path.write_text(
                json.dumps(
                    {"lastBackupAt": self.last_backup, "fingerprint": self.last_backup_fp},
                    ensure_ascii=False,
                    indent=1,
                ),
                encoding="utf-8",
            )
        except Exception as exc:
            log.warning("备份状态保存失败: %s", exc)

    def _maybe_backup(self) -> None:
        if not self.store_path.exists():
            return
        now = time.time()
        # 先判断备份间隔，避免每次保存都去解析几十 MB 的 data.json 算指纹
        if now - self.last_backup < BACKUP_MIN_INTERVAL:
            return
        fingerprint = self._fingerprint_file(self.store_path)
        # 内容与上一份备份一致时不再复制：启动时空转保存不会再产生新备份
        if fingerprint and fingerprint == self.last_backup_fp:
            return
        stem = f"backup-{datetime.now().strftime('%Y%m%d-%H%M%S')}"
        target = self.backup_dir / f"{stem}.json"
        seq = 1
        while target.exists() and seq < 100:
            target = self.backup_dir / f"{stem}-{seq}.json"
            seq += 1
        try:
            shutil.copy2(self.store_path, target)
        except Exception as exc:
            log.warning("备份失败: %s", exc)
            return
        self.last_backup = now
        self.last_backup_fp = fingerprint
        self._save_backup_state()
        try:
            files = sorted(self.backup_dir.glob("backup-*.json"), key=lambda p: p.name)
            for old in files[:-BACKUP_KEEP]:
                old.unlink(missing_ok=True)
        except Exception:
            pass

    def save(self, data: Dict[str, str], ts: Optional[int] = None, preserve: Optional[tuple] = None, force: bool = False) -> Dict[str, Any]:
        with self.lock:
            if not force and ts is not None and self.ts and ts < self.ts:
                return {"ok": True, "skipped": True, "ts": self.ts}
            clean: Dict[str, str] = {}
            for key, value in data.items():
                if not isinstance(key, str):
                    continue
                clean[key] = value if isinstance(value, str) else json_dumps(value)
            # 局部保存（如小配置快照 save_store）时，保留账本大字段，避免被覆盖丢失
            if preserve:
                for pk in preserve:
                    if pk not in clean and pk in self.data:
                        clean[pk] = self.data[pk]
            self.data = clean
            new_ts = int(ts or time.time() * 1000)
            if self.ts and new_ts < self.ts and force:
                new_ts = self.ts
            self.ts = new_ts
            self.saved_at = datetime.now().isoformat(timespec="seconds")
            payload = {
                "app": APP_NAME,
                "format": STORE_VERSION,
                "version": APP_VERSION,
                "savedAt": self.saved_at,
                "ts": self.ts,
                "data": self.data,
            }
            self._maybe_backup()
            tmp = self.store_path.with_name(self.store_path.name + ".tmp")
            try:
                with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
                    fh.write(json.dumps(payload, ensure_ascii=False, indent=1))
                    fh.flush()
                    os.fsync(fh.fileno())
                os.replace(tmp, self.store_path)
                return {"ok": True, "ts": self.ts, "savedAt": self.saved_at, "path": str(self.store_path)}
            except Exception as exc:
                log.exception("保存失败")
                try:
                    tmp.unlink(missing_ok=True)
                except Exception:
                    pass
                return {"ok": False, "error": str(exc), "ts": self.ts}

    def save_key(self, key: str, value: Any, ts: Optional[int] = None) -> Dict[str, Any]:
        """只更新单个大字段（账本主数据），其余字段保持不变，直接写本地 data.json。"""
        with self.lock:
            data = dict(self.data)
            data[str(key)] = value if isinstance(value, str) else json_dumps(value)
            return self.save(data, ts, force=True)

    def snapshot(self) -> Dict[str, Any]:
        with self.lock:
            return {"ts": self.ts, "savedAt": self.saved_at, "data": dict(self.data)}


class App:
    def __init__(self, data_dir: Optional[Path] = None, music_dir: Optional[Path] = None):
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        self.config = self._load_config()
        data_dir = Path(data_dir or self.config.get("data_dir") or DEFAULT_DATA_DIR)
        self.store = StoreManager(data_dir)
        self.data_dir = self.store.data_dir
        self.music_dir = Path(music_dir or self.config.get("music_dir") or (self.data_dir / "music"))
        self.music_dir.mkdir(parents=True, exist_ok=True)
        self._window = None
        self.server: Optional[ThreadingHTTPServer] = None
        self.port = 0
        self._ensure_password_config()
        self._save_config()

    # ---------- config ----------
    def _load_config(self) -> Dict[str, Any]:
        if CONFIG_FILE.exists():
            try:
                data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    return data
            except Exception as exc:
                log.warning("配置读取失败: %s", exc)
        return {}

    def _ensure_password_config(self) -> None:
        """把旧版明文 password 迁移成 PBKDF2 哈希；没有密码时使用默认密码。"""
        if self.config.get("password_hash") and self.config.get("password_salt"):
            if "password" in self.config:
                self.config.pop("password", None)
            return
        legacy = str(self.config.get("password") or DEFAULT_PASSWORD)
        digest, salt = _hash_password(legacy)
        self.config["password_hash"] = digest
        self.config["password_salt"] = salt
        self.config["password_iterations"] = PASSWORD_ITERATIONS
        self.config.pop("password", None)

    def _save_config(self) -> None:
        try:
            self.config["data_dir"] = str(self.data_dir)
            self.config["music_dir"] = str(self.music_dir)
            CONFIG_DIR.mkdir(parents=True, exist_ok=True)
            tmp = CONFIG_FILE.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.config, ensure_ascii=False, indent=1), encoding="utf-8")
            os.replace(tmp, CONFIG_FILE)
        except Exception as exc:
            log.warning("配置保存失败: %s", exc)

    def get_paths(self) -> Dict[str, Any]:
        return {
            "dataDir": str(self.data_dir),
            "musicDir": str(self.music_dir),
            "backupDir": str(self.store.backup_dir),
            "storePath": str(self.store.store_path),
            "version": APP_VERSION,
        }

    # ---------- security ----------
    def verify_password(self, password: Any) -> Dict[str, Any]:
        if password is None:
            return {"ok": False}
        digest = str(self.config.get("password_hash") or "")
        salt = str(self.config.get("password_salt") or "")
        ok = bool(digest and salt and _verify_password_hash(str(password), digest, salt))
        return {"ok": ok}

    def change_password(self, old_password: Any, new_password: Any, confirm_password: Any) -> Dict[str, Any]:
        try:
            if not self.verify_password(old_password).get("ok"):
                return {"ok": False, "error": "当前密码不正确"}
            new_pwd = str(new_password if new_password is not None else "")
            confirm = str(confirm_password if confirm_password is not None else "")
            if len(new_pwd) < 4:
                return {"ok": False, "error": "新密码至少 4 位"}
            if len(new_pwd) > 64:
                return {"ok": False, "error": "新密码不能超过 64 位"}
            if new_pwd != confirm:
                return {"ok": False, "error": "两次输入的新密码不一致"}
            if new_pwd == str(old_password):
                return {"ok": False, "error": "新密码不能与当前密码相同"}
            digest, salt = _hash_password(new_pwd)
            self.config["password_hash"] = digest
            self.config["password_salt"] = salt
            self.config["password_iterations"] = PASSWORD_ITERATIONS
            self._save_config()
            log.info("启动密码已修改")
            return {"ok": True}
        except Exception as exc:
            log.exception("修改密码失败")
            return {"ok": False, "error": str(exc)}

    def get_security_settings(self) -> Dict[str, Any]:
        return {"ok": True, "minLength": 4, "passwordSet": bool(self.config.get("password_hash"))}

    # ---------- window settings ----------
    def _screen(self) -> Tuple[int, int]:
        return get_screen_size()

    def _default_window_config(self) -> Dict[str, Any]:
        win = self.config.get("window")
        if not isinstance(win, dict):
            win = {}
        win.setdefault("remember", True)
        win.setdefault("default_width", DEFAULT_WINDOW_WIDTH)
        win.setdefault("default_height", DEFAULT_WINDOW_HEIGHT)
        self.config["window"] = win
        return win

    def _current_geometry(self) -> Dict[str, int]:
        if not self._window:
            return {}
        try:
            return {
                "width": int(self._window.width),
                "height": int(self._window.height),
                "x": int(self._window.x),
                "y": int(self._window.y),
            }
        except Exception:
            return {}

    def get_window_settings(self) -> Dict[str, Any]:
        win = self._default_window_config()
        screen_w, screen_h = self._screen()
        return {
            "ok": True,
            "remember": bool(win.get("remember", True)),
            "defaultWidth": int(win.get("default_width") or DEFAULT_WINDOW_WIDTH),
            "defaultHeight": int(win.get("default_height") or DEFAULT_WINDOW_HEIGHT),
            "screenWidth": screen_w,
            "screenHeight": screen_h,
            "current": self._current_geometry(),
            "saved": {
                "width": win.get("width"),
                "height": win.get("height"),
                "x": win.get("x"),
                "y": win.get("y"),
            },
        }

    def set_window_settings(self, remember: Any, default_width: Any, default_height: Any) -> Dict[str, Any]:
        try:
            screen_w, screen_h = self._screen()
            width = int(default_width or DEFAULT_WINDOW_WIDTH)
            height = int(default_height or DEFAULT_WINDOW_HEIGHT)
            width = max(800, min(width, max(800, screen_w)))
            height = max(560, min(height, max(560, screen_h)))
            win = self._default_window_config()
            win["remember"] = bool(remember)
            win["default_width"] = width
            win["default_height"] = height
            # 修改默认值后清掉上次几何，下一次启动按新默认值居中；关闭时再重新记忆。
            for key in ("width", "height", "x", "y"):
                win.pop(key, None)
            self._save_config()
            if self._window:
                try:
                    self._window.resize(width, height)
                    self._window.move(max(0, (screen_w - width) // 2), max(0, (screen_h - height) // 2))
                except Exception:
                    pass
            return {"ok": True, "window": self.get_window_settings()}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def save_current_window_geometry(self) -> Dict[str, Any]:
        geometry = self._current_geometry()
        if not geometry:
            return {"ok": False, "error": "窗口尚未就绪"}
        win = self._default_window_config()
        win.update(geometry)
        win["remember"] = True
        self._save_config()
        return {"ok": True, "geometry": geometry, "window": self.get_window_settings()}

    def reset_window_settings(self) -> Dict[str, Any]:
        screen_w, screen_h = self._screen()
        width = min(DEFAULT_WINDOW_WIDTH, screen_w)
        height = min(DEFAULT_WINDOW_HEIGHT, screen_h)
        self.config["window"] = {
            "remember": True,
            "default_width": width,
            "default_height": height,
        }
        self._save_config()
        if self._window:
            try:
                self._window.resize(width, height)
                self._window.move(max(0, (screen_w - width) // 2), max(0, (screen_h - height) // 2))
            except Exception:
                pass
        return {"ok": True, "window": self.get_window_settings()}

    # ---------- store api ----------
    def get_store(self) -> Dict[str, Any]:
        return self.store.snapshot()

    def save_store(self, store_json: Any, ts: Any = None) -> Dict[str, Any]:
        try:
            if isinstance(store_json, str):
                data = json.loads(store_json or "{}")
            elif isinstance(store_json, dict):
                data = store_json
            else:
                data = {}
            if not isinstance(data, dict):
                return {"ok": False, "error": "数据格式错误"}
            if len(data) > 200000:
                return {"ok": False, "error": "数据项过多"}
            try:
                ts_int = int(ts)
            except Exception:
                ts_int = int(time.time() * 1000)
            return self.store.save({str(k): v for k, v in data.items()}, ts_int, preserve=("accountingLedgers",))
        except Exception as exc:
            log.exception("save_store 失败")
            return {"ok": False, "error": str(exc)}

    def save_ledgers(self, ledger_json: Any, ts: Any = None) -> Dict[str, Any]:
        """账本主数据保存接口：直接写入本地 data.json，不受 WebView2 localStorage 10MB 配额限制。"""
        try:
            if isinstance(ledger_json, str):
                raw = ledger_json or "{}"
                try:
                    parsed = json.loads(raw)
                except Exception:
                    return {"ok": False, "error": "账本数据格式错误"}
            elif isinstance(ledger_json, dict):
                parsed = ledger_json
                raw = json_dumps(parsed)
            else:
                return {"ok": False, "error": "账本数据格式错误"}
            if not isinstance(parsed, dict):
                return {"ok": False, "error": "账本数据格式错误"}
            try:
                ts_int = int(ts)
            except Exception:
                ts_int = int(time.time() * 1000)
            return self.store.save_key("accountingLedgers", raw, ts_int)
        except Exception as exc:
            log.exception("save_ledgers 失败")
            return {"ok": False, "error": str(exc)}

    # ---------- dialogs / folders ----------
    def _folder_dialog(self) -> Optional[str]:
        if not self._window:
            return None
        try:
            import webview

            result = self._window.create_file_dialog(webview.FOLDER_DIALOG)
            if not result:
                return None
            if isinstance(result, (list, tuple)):
                return str(result[0]) if result else None
            return str(result)
        except Exception as exc:
            log.exception("选择文件夹失败")
            return None

    def choose_data_dir(self) -> str:
        return self._folder_dialog() or ""

    def choose_music_dir(self) -> str:
        return self._folder_dialog() or ""

    def set_data_dir(self, new_path: str) -> Dict[str, Any]:
        try:
            target = Path(new_path).expanduser().resolve()
            if target == self.data_dir.resolve():
                return {"ok": True, "paths": self.get_paths()}
            if target.exists() and not target.is_dir():
                return {"ok": False, "error": "目标不是文件夹"}
            target.mkdir(parents=True, exist_ok=True)

            old_data = self.data_dir
            old_music = self.music_dir
            # 目标目录已有数据则先备份
            if (target / STORE_NAME).exists():
                try:
                    shutil.copy2(target / STORE_NAME, target / f"data-before-migrate-{datetime.now():%Y%m%d-%H%M%S}.json")
                except Exception:
                    pass

            # 迁移图片等资源
            if (old_data / "assets").exists():
                shutil.copytree(old_data / "assets", target / "assets", dirs_exist_ok=True)

            # 把当前内存中的数据先落盘，再复制到新目录，避免新目录读到空数据
            self.store.save(self.store.data, int(time.time() * 1000))
            if self.store.store_path.exists():
                shutil.copy2(self.store.store_path, target / STORE_NAME)

            # 音乐目录如果在旧数据目录内，一起迁移
            new_music = old_music
            try:
                old_music.resolve().relative_to(old_data.resolve())
                new_music = target / "music"
                if old_music.exists():
                    shutil.copytree(old_music, new_music, dirs_exist_ok=True)
            except ValueError:
                pass

            self.data_dir = target
            self.store = StoreManager(target)
            self.music_dir = Path(new_music)
            self.music_dir.mkdir(parents=True, exist_ok=True)
            self._save_config()
            log.info("数据目录迁移: %s -> %s", old_data, target)
            return {"ok": True, "paths": self.get_paths()}
        except Exception as exc:
            log.exception("迁移数据目录失败")
            return {"ok": False, "error": str(exc)}

    def set_music_dir(self, new_path: str) -> Dict[str, Any]:
        try:
            target = Path(new_path).expanduser().resolve()
            if target.exists() and not target.is_dir():
                return {"ok": False, "error": "目标不是文件夹"}
            target.mkdir(parents=True, exist_ok=True)
            self.music_dir = target
            self._save_config()
            return {"ok": True, "paths": self.get_paths(), "music": self.list_music()}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def open_folder(self, which: str = "data") -> Dict[str, Any]:
        mapping = {
            "data": self.data_dir,
            "music": self.music_dir,
            "backup": self.store.backup_dir,
            "assets": self.store.assets_dir,
        }
        path = mapping.get(which, self.data_dir)
        try:
            path.mkdir(parents=True, exist_ok=True)
            os.startfile(str(path))  # type: ignore[attr-defined]
            return {"ok": True, "path": str(path)}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    # ---------- music ----------
    def list_music(self) -> list:
        items = []
        try:
            for path in sorted(self.music_dir.rglob("*"), key=lambda p: str(p).lower()):
                if not path.is_file() or path.suffix.lower() not in MUSIC_EXTS:
                    continue
                rel = path.relative_to(self.music_dir).as_posix()
                items.append({
                    "name": path.stem,
                    "file": rel,
                    "size": path.stat().st_size,
                    "url": "/media/music/" + urllib.parse.quote(rel),
                })
        except Exception as exc:
            log.warning("扫描音乐失败: %s", exc)
        return items

    def choose_music_files(self) -> Dict[str, Any]:
        if not self._window:
            return {"ok": False, "error": "窗口未就绪", "music": []}
        try:
            import webview

            result = self._window.create_file_dialog(
                webview.OPEN_DIALOG,
                allow_multiple=True,
                file_types=(
                    "音频文件 (*.mp3;*.wav;*.flac;*.m4a;*.aac;*.ogg;*.wma;*.opus)",
                    "所有文件 (*.*)",
                ),
            )
            if not result:
                return {"ok": True, "music": self.list_music(), "copied": 0}
            copied = 0
            for src in result:
                src_path = Path(src)
                if not src_path.is_file():
                    continue
                dest = self.music_dir / src_path.name
                if dest.exists() and dest.resolve() != src_path.resolve():
                    dest = self.music_dir / f"{src_path.stem}_{int(time.time())}{src_path.suffix}"
                if dest.resolve() != src_path.resolve():
                    shutil.copy2(src_path, dest)
                copied += 1
            return {"ok": True, "music": self.list_music(), "copied": copied}
        except Exception as exc:
            log.exception("导入音乐失败")
            return {"ok": False, "error": str(exc), "music": self.list_music()}

    # ---------- assets ----------
    def save_asset(self, data_url: str, kind: str = "image", ext: str = "") -> Dict[str, Any]:
        try:
            if not isinstance(data_url, str) or not data_url.startswith("data:"):
                return {"ok": False, "error": "不是有效的图片数据"}
            header, _, payload = data_url.partition(",")
            if ";base64" not in header:
                return {"ok": False, "error": "不是 base64 图片"}
            mime = header[5:].split(";")[0].lower()
            guessed = mimetypes.guess_extension(mime) or (".png" if "png" in mime else ".bin")
            suffix = (ext or guessed).lower()
            if not suffix.startswith("."):
                suffix = "." + suffix
            raw = base64.b64decode(payload, validate=False)
            if len(raw) > 40 * 1024 * 1024:
                return {"ok": False, "error": "文件超过 40MB"}
            safe_kind = re.sub(r"[^a-zA-Z0-9_-]", "", kind or "image") or "image"
            folder = self.store.assets_dir / safe_kind
            folder.mkdir(parents=True, exist_ok=True)
            digest = hashlib.sha1(raw).hexdigest()[:20]
            path = folder / f"{digest}{suffix}"
            if not path.exists():
                path.write_bytes(raw)
            rel = path.relative_to(self.store.assets_dir).as_posix()
            return {"ok": True, "url": "/media/data/" + urllib.parse.quote(rel), "path": str(path)}
        except Exception as exc:
            log.exception("保存图片失败")
            return {"ok": False, "error": str(exc)}

    # ---------- backup / import ----------
    def export_backup(self, store_json: Any = None) -> Dict[str, Any]:
        try:
            if store_json:
                if isinstance(store_json, str):
                    data = json.loads(store_json)
                else:
                    data = store_json
            else:
                data = self.store.data
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            path = self.store.backup_dir / f"记账备份_{stamp}.json"
            payload = {
                "app": APP_NAME,
                "format": STORE_VERSION,
                "version": APP_VERSION,
                "exportedAt": datetime.now().isoformat(timespec="seconds"),
                "ts": int(time.time() * 1000),
                "data": data,
            }
            path.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
            return {"ok": True, "path": str(path)}
        except Exception as exc:
            log.exception("导出备份失败")
            return {"ok": False, "error": str(exc)}

    def save_text_file(self, content: str, filename: str = "导出.csv") -> Dict[str, Any]:
        if not self._window:
            return {"ok": False, "error": "窗口未就绪"}
        try:
            import webview

            safe_name = re.sub(r'[\\/:*?"<>|]+', "_", filename or "导出.csv")
            result = self._window.create_file_dialog(
                webview.SAVE_DIALOG,
                save_filename=safe_name,
                file_types=("CSV 文件 (*.csv)", "文本文件 (*.txt)", "所有文件 (*.*)"),
            )
            if not result:
                return {"ok": False, "cancelled": True}
            path = Path(result if isinstance(result, str) else result[0])
            path.write_text(content, encoding="utf-8")
            return {"ok": True, "path": str(path)}
        except Exception as exc:
            log.exception("保存文本失败")
            return {"ok": False, "error": str(exc)}

    def choose_import_file(self) -> Dict[str, Any]:
        if not self._window:
            return {"ok": False, "error": "窗口未就绪"}
        try:
            import webview

            result = self._window.create_file_dialog(
                webview.OPEN_DIALOG,
                allow_multiple=False,
                file_types=("JSON 备份 (*.json)", "所有文件 (*.*)"),
            )
            if not result:
                return {"ok": False, "cancelled": True}
            path = Path(result[0] if isinstance(result, (list, tuple)) else result)
            raw = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(raw, dict) and isinstance(raw.get("data"), dict):
                data = raw["data"]
            elif isinstance(raw, dict):
                data = legacy_to_store(raw)
            else:
                return {"ok": False, "error": "备份格式不正确"}
            clean = {str(k): v if isinstance(v, str) else json_dumps(v) for k, v in data.items()}
            ts = int(time.time() * 1000)
            saved = self.store.save(clean, ts)
            if not saved.get("ok"):
                return saved
            return {"ok": True, "task": "import", "ts": saved.get("ts"), "data": clean, "path": str(path)}
        except Exception as exc:
            log.exception("导入备份失败")
            return {"ok": False, "error": str(exc)}

    def clear_all_data(self, remove_assets: bool = True) -> Dict[str, Any]:
        try:
            result = self.store.save({}, int(time.time() * 1000))
            if remove_assets:
                shutil.rmtree(self.store.assets_dir, ignore_errors=True)
                self.store.assets_dir.mkdir(parents=True, exist_ok=True)
            return result
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def get_storage_info(self) -> Dict[str, Any]:
        def dir_size(path: Path) -> int:
            total = 0
            try:
                for item in path.rglob("*"):
                    if item.is_file():
                        total += item.stat().st_size
            except Exception:
                pass
            return total

        store_size = self.store.store_path.stat().st_size if self.store.store_path.exists() else 0
        assets_size = dir_size(self.store.assets_dir)
        backup_size = dir_size(self.store.backup_dir)
        music_size = dir_size(self.music_dir)
        return {
            "store": store_size,
            "assets": assets_size,
            "backups": backup_size,
            "music": music_size,
            "total": store_size + assets_size + backup_size + music_size,
            "dataDir": str(self.data_dir),
            "musicDir": str(self.music_dir),
        }

    def log_error(self, message: str) -> None:
        log.error("前端错误: %s", message)

    def quit(self) -> None:
        if self._window:
            try:
                self._window.destroy()
            except Exception:
                pass

    # ---------- http server ----------
    def bootstrap_js(self) -> bytes:
        snap = self.store.snapshot()
        data = dict(snap["data"])
        # 账本主数据单独作为 JS 全局变量注入，不再塞进 localStorage（解除 5–10MB 配额限制）
        ledgers_json = data.pop("accountingLedgers", "")
        if not isinstance(ledgers_json, str) or not ledgers_json:
            ledgers_json = '{"总账单":[]}'
        payload = {"ts": snap["ts"], "data": data}
        raw = json_dumps(payload).replace("</", "<\\/")
        ledger_literal = json_dumps(ledgers_json).replace("</", "<\\/")
        script = (
            "window.__BOOTSTRAP__=" + raw + ";\n"
            "window.__LEDGERS_JSON__=" + ledger_literal + ";\n"
            "(function(){try{var b=window.__BOOTSTRAP__,r=Number(b.ts||0),"
            "l=Number(localStorage.getItem('__sync_ts')||0);"
            "window.__REMOTE_TS__=r;window.__LOCAL_TS__=l;"
            "try{localStorage.removeItem('accountingLedgers');}catch(_e0){}"
            "if(r>0){for(var k in b.data){try{localStorage.setItem(k,b.data[k]);}catch(_e){window.__BOOTSTRAP_ERROR__=String(_e);}}"
            "localStorage.setItem('__sync_ts',String(r));}"
            "else{localStorage.setItem('__sync_ts',String(l));}"
            "}catch(e){window.__BOOTSTRAP_ERROR__=String(e);}})();\n"
        )
        return script.encode("utf-8")

    def start_server(self) -> int:
        app = self

        class Handler(BaseHTTPRequestHandler):
            server_version = "JZQJB/3.0"

            def log_message(self, fmt: str, *args: Any) -> None:
                return

            def _send(self, body: bytes, content_type: str, status: int = 200, cache: str = "no-store") -> None:
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", cache)
                self.send_header("X-Content-Type-Options", "nosniff")
                self.end_headers()
                if self.command != "HEAD":
                    try:
                        self.wfile.write(body)
                    except (BrokenPipeError, ConnectionResetError):
                        pass

            def _resolve(self, base: Path, rel: str) -> Optional[Path]:
                try:
                    base = base.resolve()
                    target = (base / urllib.parse.unquote(rel)).resolve()
                    target.relative_to(base)
                    return target
                except Exception:
                    return None

            def _serve_file(self, path: Path, cache: str = "no-store") -> None:
                if not path.is_file():
                    self._send(b"Not Found", "text/plain; charset=utf-8", 404)
                    return
                ctype = mimetypes.guess_type(str(path))[0] or "application/octet-stream"
                if path.suffix.lower() == ".js":
                    ctype = "application/javascript; charset=utf-8"
                elif path.suffix.lower() == ".css":
                    ctype = "text/css; charset=utf-8"
                elif path.suffix.lower() in (".html", ".htm"):
                    ctype = "text/html; charset=utf-8"
                elif path.suffix.lower() == ".json":
                    ctype = "application/json; charset=utf-8"
                size = path.stat().st_size
                range_header = self.headers.get("Range")
                start, end = 0, size - 1
                status = 200
                if range_header and range_header.startswith("bytes="):
                    try:
                        spec = range_header[6:].split(",")[0].strip()
                        a, _, b = spec.partition("-")
                        if a:
                            start = int(a)
                        if b:
                            end = min(int(b), size - 1)
                        if start > end or start >= size:
                            self.send_response(416)
                            self.send_header("Content-Range", f"bytes */{size}")
                            self.end_headers()
                            return
                        status = 206
                    except Exception:
                        start, end, status = 0, size - 1, 200
                length = end - start + 1
                self.send_response(status)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(length))
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Cache-Control", cache)
                self.send_header("X-Content-Type-Options", "nosniff")
                if status == 206:
                    self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
                self.end_headers()
                if self.command == "HEAD":
                    return
                try:
                    with open(path, "rb") as fh:
                        fh.seek(start)
                        remaining = length
                        while remaining > 0:
                            chunk = fh.read(min(65536, remaining))
                            if not chunk:
                                break
                            self.wfile.write(chunk)
                            remaining -= len(chunk)
                except (BrokenPipeError, ConnectionResetError):
                    pass

            def do_HEAD(self) -> None:
                self.do_GET()

            def do_GET(self) -> None:
                parsed = urllib.parse.urlsplit(self.path)
                path = parsed.path
                if path in ("/bootstrap.js", "/bootstrap.js?v"):
                    self._send(app.bootstrap_js(), "application/javascript; charset=utf-8")
                    return
                if path.startswith("/media/music/"):
                    rel = path[len("/media/music/"):]
                    target = self._resolve(app.music_dir, rel)
                    if target is None:
                        self._send(b"Forbidden", "text/plain; charset=utf-8", 403)
                    else:
                        self._serve_file(target, "no-store")
                    return
                if path.startswith("/media/data/"):
                    rel = path[len("/media/data/"):]
                    target = self._resolve(app.store.assets_dir, rel)
                    if target is None:
                        self._send(b"Forbidden", "text/plain; charset=utf-8", 403)
                    else:
                        self._serve_file(target, "max-age=86400")
                    return
                if path in ("", "/"):
                    path = "/index.html"
                rel = path.lstrip("/")
                target = self._resolve(BASE_DIR, rel)
                if target is None:
                    self._send(b"Forbidden", "text/plain; charset=utf-8", 403)
                    return
                cache = "max-age=3600" if rel.startswith("vendor/") else "no-store"
                self._serve_file(target, cache)

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        server.daemon_threads = True
        # Chromium/WebView2 会拦截一批“不安全端口”（如 1720、6666 等）。
        # 随机端口如果落到这些端口，页面会显示 ERR_UNSAFE_PORT，因此重新绑定。
        restricted = {
            1, 7, 9, 11, 13, 15, 17, 19, 20, 21, 22, 23, 25, 37, 42, 43, 53,
            69, 77, 79, 87, 95, 101, 102, 103, 104, 109, 110, 111, 113, 115,
            117, 119, 123, 135, 137, 139, 143, 161, 179, 389, 427, 465, 512,
            513, 514, 515, 526, 530, 531, 532, 540, 548, 554, 556, 563, 587,
            601, 636, 989, 990, 993, 995, 1719, 1720, 1723, 2049, 3659,
            4045, 4190, 5060, 5061, 6000, 6566, 6665, 6666, 6667, 6668,
            6669, 6679, 6697, 10080,
        }
        for _ in range(40):
            port = server.server_address[1]
            if port >= 1024 and port not in restricted:
                break
            try:
                server.server_close()
            except Exception:
                pass
            server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
            server.daemon_threads = True
        self.server = server
        self.port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, name="http", daemon=True)
        thread.start()
        log.info("内置服务已启动: 127.0.0.1:%s", self.port)
        return self.port

    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/index.html"

    # ---------- window events ----------
    def on_closing(self) -> None:
        # 关闭阶段不再 evaluate_js（WebView2 会触发 native 递归），
        # 前端写入时已自动 save_store，pagehide 也会 flush。
        try:
            win = self._default_window_config()
            if win.get("remember", True):
                geometry = self._current_geometry()
                if geometry:
                    win.update(geometry)
        except Exception as exc:
            log.warning("关闭时保存窗口位置失败: %s", exc)
        self._save_config()

    def _window_startup_geometry(self) -> Dict[str, int]:
        win = self._default_window_config()
        screen_w, screen_h = self._screen()
        remember = bool(win.get("remember", True))
        if remember:
            width = int(win.get("width") or win.get("default_width") or DEFAULT_WINDOW_WIDTH)
            height = int(win.get("height") or win.get("default_height") or DEFAULT_WINDOW_HEIGHT)
            x = win.get("x")
            y = win.get("y")
        else:
            width = int(win.get("default_width") or DEFAULT_WINDOW_WIDTH)
            height = int(win.get("default_height") or DEFAULT_WINDOW_HEIGHT)
            x = None
            y = None
        width = max(800, min(width, max(800, screen_w)))
        height = max(560, min(height, max(560, screen_h)))
        try:
            x = int(x) if x is not None else None
            y = int(y) if y is not None else None
        except Exception:
            x = y = None
        if x is None or y is None or x < -screen_w or x > screen_w - 100 or y < -screen_h or y > screen_h - 100:
            x = max(0, (screen_w - width) // 2)
            y = max(0, (screen_h - height) // 2)
        return {"width": width, "height": height, "x": x, "y": y}

    def run(self) -> None:
        port = self.start_server()
        import webview

        geometry = self._window_startup_geometry()
        width = geometry["width"]
        height = geometry["height"]
        x = geometry["x"]
        y = geometry["y"]
        try:
            self._window = webview.create_window(
                f"{APP_NAME} {APP_VERSION}",
                self.url(),
                js_api=self,
                width=width,
                height=height,
                x=x,
                y=y,
                min_size=(min(1000, width), min(650, height)),
                background_color="#f5f5f5",
            )
        except TypeError as exc:
            # 兼容不同 pywebview 版本的参数差异
            log.warning("create_window 参数回退: %s", exc)
            self._window = webview.create_window(
                f"{APP_NAME} {APP_VERSION}",
                self.url(),
                js_api=self,
                width=width,
                height=height,
            )
        self._window.events.closing += self.on_closing
        icon = BASE_DIR / "assets" / "app.ico"
        try:
            webview.start(
                debug=False,
                private_mode=False,
                storage_path=str(CONFIG_DIR / "webview"),
                icon=str(icon) if icon.exists() else None,
            )
        finally:
            try:
                if self.server:
                    self.server.shutdown()
            except Exception:
                pass
            self._save_config()
            log.info("程序退出")


def acquire_single_instance() -> bool:
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateMutexW.restype = ctypes.c_void_p
        handle = kernel32.CreateMutexW(None, False, "Local\\" + APP_ID)
        if not handle:
            return True
        if ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
            try:
                ctypes.windll.user32.MessageBoxW(None, "记账旗舰版已经在运行中。", APP_NAME, 0x40)
            except Exception:
                pass
            return False
        # 故意保留句柄直到进程退出
        globals()["_MUTEX_HANDLE"] = handle
        return True
    except Exception:
        return True


def smoke_test() -> int:
    app = App()
    port = app.start_server()
    import urllib.request

    base = f"http://127.0.0.1:{port}"
    for path in ("/index.html", "/bootstrap.js", "/bridge.js", "/vendor/chart.umd.js"):
        try:
            with urllib.request.urlopen(base + path, timeout=10) as resp:
                body = resp.read()
                print(f"{path}: {resp.status} {len(body)} bytes")
        except Exception as exc:
            print(f"{path}: FAIL {exc}")
            return 2
    print("paths:", app.get_paths())
    print("store keys:", len(app.store.data))
    print("SMOKE OK")
    return 0


def main() -> int:
    setup_logging()
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)
    except Exception:
        pass
    if "--smoke" in sys.argv:
        return smoke_test()
    if not acquire_single_instance():
        return 0
    try:
        app = App()
        app.run()
        return 0
    except Exception:
        log.exception("启动失败")
        try:
            ctypes.windll.user32.MessageBoxW(None, f"启动失败，详情见：\n{LOG_FILE}", APP_NAME, 0x10)
        except Exception:
            pass
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
