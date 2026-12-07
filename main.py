#!/usr/bin/env python3
# ============================================================
# Telegram Code Hosting Bot - Advanced Version
# ============================================================
# Environment variables (set before running):
#   BOT_TOKEN, OWNER_ID, ALLOWED_USERS (optional),
#   MAX_FILES_PER_USER, MAX_RUNNING_PROCESSES,
#   AUTO_RESTART, RESTART_DELAY
# ============================================================

import os
import sys
import subprocess
import threading
import time
import shutil
import zipfile
import tarfile
import sqlite3
import ast
import importlib.util
import html as html_lib
import logging
import json
from datetime import datetime
from typing import Optional, Dict, List, Tuple, Any

# ------------------------------------------------------------
# Configuration (from environment)
# ------------------------------------------------------------
BOT_TOKEN = (os.environ.get("BOT_TOKEN") or "9046397946:AAE0Zst99ove99JT-OWpCNoJBk-q4-TTfgQ").strip()
if not BOT_TOKEN:
    raise RuntimeError("BOT_TOKEN environment variable not set.")

try:
    OWNER_ID = int(os.environ.get("OWNER_ID", "6469493870"))
except ValueError:
    OWNER_ID = 6469493870
if OWNER_ID <= 0:
    raise RuntimeError("OWNER_ID environment variable not set or invalid.")

ALLOWED_USERS = set()
allowed_str = os.environ.get("ALLOWED_USERS", "")
if allowed_str:
    for uid in allowed_str.split(","):
        try:
            ALLOWED_USERS.add(int(uid.strip()))
        except ValueError:
            pass
# If no allowed list, only owner is allowed.
if not ALLOWED_USERS:
    ALLOWED_USERS.add(OWNER_ID)

MAX_FILES_PER_USER = int(os.environ.get("MAX_FILES_PER_USER", "20"))
MAX_RUNNING_PROCESSES = int(os.environ.get("MAX_RUNNING_PROCESSES", "15"))
AUTO_RESTART = os.environ.get("AUTO_RESTART", "1") == "1"
RESTART_DELAY = int(os.environ.get("RESTART_DELAY", "5"))

# Shown in /status so you can confirm which build is running.
BOT_VERSION = "2.0 (buttons fixed)"

# ------------------------------------------------------------
# Install bot dependencies (auto)
# ------------------------------------------------------------
def install_dependencies():
    packages = {
        "pyTelegramBotAPI": "telebot",
        "requests": "requests",
    }
    for pkg, mod in packages.items():
        if importlib.util.find_spec(mod) is None:
            print(f"Installing {pkg}...")
            subprocess.check_call([sys.executable, "-m", "pip", "install", "--upgrade", pkg])

install_dependencies()

import telebot
from telebot.types import (
    InlineKeyboardMarkup, InlineKeyboardButton,
    ReplyKeyboardMarkup, KeyboardButton,
)

# ------------------------------------------------------------
# Logging
# ------------------------------------------------------------
logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger("hosting_bot")

# ------------------------------------------------------------
# Directories
# ------------------------------------------------------------
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE_DIR, "data")
UPLOADS_DIR = os.path.join(DATA_DIR, "uploads")
LOGS_DIR = os.path.join(DATA_DIR, "logs")
TEMP_DIR = os.path.join(DATA_DIR, "temp")
DB_PATH = os.path.join(DATA_DIR, "metadata.db")

for d in (DATA_DIR, UPLOADS_DIR, LOGS_DIR, TEMP_DIR):
    os.makedirs(d, exist_ok=True)

START_TIME = datetime.utcnow()

# ------------------------------------------------------------
# Database
# ------------------------------------------------------------
conn = sqlite3.connect(DB_PATH, check_same_thread=False)
conn.row_factory = sqlite3.Row
db_lock = threading.Lock()

def init_db():
    with db_lock:
        cur = conn.cursor()
        cur.execute("""
            CREATE TABLE IF NOT EXISTS files (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER,
                username TEXT,
                filename TEXT,
                orig_name TEXT,
                path TEXT,
                uploaded_at TEXT,
                file_type TEXT,
                pid INTEGER,
                status TEXT DEFAULT 'Stopped',
                env_vars TEXT DEFAULT '{}'
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS runs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                file_id INTEGER,
                started_at TEXT,
                finished_at TEXT,
                pid INTEGER,
                log_path TEXT,
                exit_code INTEGER
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT
            )
        """)
        # Insert default settings if not present
        cur.execute("INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)",
                    ("auto_restart", "1" if AUTO_RESTART else "0"))
        cur.execute("INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)",
                    ("max_processes", str(MAX_RUNNING_PROCESSES)))
        conn.commit()

init_db()

# ------------------------------------------------------------
# DB helpers
# ------------------------------------------------------------
def get_setting(key: str, default: str = "") -> str:
    with db_lock:
        cur = conn.cursor()
        cur.execute("SELECT value FROM settings WHERE key=?", (key,))
        row = cur.fetchone()
        return row["value"] if row else default

def set_setting(key: str, value: str):
    with db_lock:
        cur = conn.cursor()
        cur.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", (key, value))
        conn.commit()

def add_file_record(user_id, username, filename, orig_name, path, file_type):
    with db_lock:
        cur = conn.cursor()
        cur.execute(
            "INSERT INTO files (user_id, username, filename, orig_name, path, uploaded_at, file_type) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (user_id, username, filename, orig_name, path, datetime.utcnow().isoformat(), file_type)
        )
        conn.commit()
        return cur.lastrowid

def list_user_files(user_id, limit=100, offset=0):
    with db_lock:
        cur = conn.cursor()
        cur.execute(
            "SELECT id, filename, orig_name, uploaded_at, file_type, status, pid "
            "FROM files WHERE user_id=? ORDER BY id DESC LIMIT ? OFFSET ?",
            (user_id, limit, offset)
        )
        return cur.fetchall()

def count_user_files(user_id):
    with db_lock:
        cur = conn.cursor()
        cur.execute("SELECT COUNT(*) FROM files WHERE user_id=?", (user_id,))
        return cur.fetchone()[0]

def get_file_record(file_id):
    with db_lock:
        cur = conn.cursor()
        cur.execute("SELECT * FROM files WHERE id=?", (file_id,))
        return cur.fetchone()

def update_file_record(file_id, **kwargs):
    with db_lock:
        cur = conn.cursor()
        fields = []
        values = []
        for k, v in kwargs.items():
            fields.append(f"{k}=?")
            values.append(v)
        values.append(file_id)
        cur.execute(f"UPDATE files SET {', '.join(fields)} WHERE id=?", values)
        conn.commit()

def remove_file_record(file_id):
    with db_lock:
        cur = conn.cursor()
        cur.execute("DELETE FROM files WHERE id=?", (file_id,))
        conn.commit()

def record_run_start(file_id, pid, log_path):
    with db_lock:
        cur = conn.cursor()
        cur.execute(
            "INSERT INTO runs (file_id, started_at, pid, log_path) VALUES (?, ?, ?, ?)",
            (file_id, datetime.utcnow().isoformat(), pid, log_path)
        )
        conn.commit()
        return cur.lastrowid

def record_run_finish(run_id, exit_code):
    with db_lock:
        cur = conn.cursor()
        cur.execute(
            "UPDATE runs SET finished_at=?, exit_code=? WHERE id=?",
            (datetime.utcnow().isoformat(), exit_code, run_id)
        )
        conn.commit()

def get_last_run_log_path(file_id):
    with db_lock:
        cur = conn.cursor()
        cur.execute(
            "SELECT log_path FROM runs WHERE file_id=? ORDER BY started_at DESC LIMIT 1",
            (file_id,)
        )
        row = cur.fetchone()
        return row["log_path"] if row else None

# ------------------------------------------------------------
# Process store
# ------------------------------------------------------------
processes: Dict[int, Dict] = {}
proc_lock = threading.Lock()

# Multi-step flows (rename / replace / env vars / max processes)
pending_rename: Dict[int, int] = {}
pending_replace: Dict[int, int] = {}
pending_env: Dict[int, int] = {}
pending_maxproc: Dict[int, bool] = {}

# ------------------------------------------------------------
# Utility functions
# ------------------------------------------------------------
def get_file_type(filename):
    name = filename.lower()
    if name.endswith(".py"):
        return "python"
    if name.endswith(".js"):
        return "javascript"
    if name.endswith(".zip"):
        return "zip"
    if name.endswith((".tar", ".tar.gz", ".tgz")):
        return "archive"
    return "unknown"

def safe_extract_zip(zip_path, extract_dir):
    base = os.path.abspath(extract_dir)
    with zipfile.ZipFile(zip_path, "r") as z:
        for member in z.infolist():
            target = os.path.abspath(os.path.join(extract_dir, member.filename))
            if not (target == base or target.startswith(base + os.sep)):
                raise ValueError("Unsafe ZIP path detected.")
        z.extractall(extract_dir)

def safe_extract_tar(tar_path, extract_dir, mode):
    base = os.path.abspath(extract_dir)
    with tarfile.open(tar_path, mode) as archive:
        for member in archive.getmembers():
            target = os.path.abspath(os.path.join(extract_dir, member.name))
            if not (target == base or target.startswith(base + os.sep)):
                raise ValueError("Unsafe TAR path detected.")
        archive.extractall(extract_dir)

def extract_archive(file_path, extract_dir):
    lower = file_path.lower()
    try:
        if lower.endswith(".zip"):
            safe_extract_zip(file_path, extract_dir)
        elif lower.endswith((".tar.gz", ".tgz")):
            safe_extract_tar(file_path, extract_dir, "r:gz")
        elif lower.endswith(".tar"):
            safe_extract_tar(file_path, extract_dir, "r")
        else:
            return False, "Unsupported archive format"
        return True, None
    except Exception as e:
        return False, str(e)

def find_main_file(directory):
    priority = [
        "main.py", "bot.py", "app.py", "server.py", "index.py", "script.py",
        "main.js", "bot.js", "app.js", "server.js", "index.js", "script.js",
    ]
    for filename in priority:
        path = os.path.join(directory, filename)
        if os.path.isfile(path):
            return path
    for root, _, files in os.walk(directory):
        for filename in priority:
            if filename in files:
                return os.path.join(root, filename)
    for root, _, files in os.walk(directory):
        for filename in files:
            if filename.endswith((".py", ".js")):
                return os.path.join(root, filename)
    return None

def extract_imports(file_path):
    imports = set()
    try:
        with open(file_path, encoding="utf-8") as f:
            content = f.read()
        tree = ast.parse(content)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for item in node.names:
                    imports.add(item.name.split(".")[0])
            elif isinstance(node, ast.ImportFrom):
                if node.module and node.level == 0:
                    imports.add(node.module.split(".")[0])
    except Exception as e:
        logger.error("Import parse error: %s", e)
    return imports

def install_requirements_from_file(req_path):
    if not os.path.exists(req_path):
        return True, "requirements.txt not found"
    try:
        with open(req_path, encoding="utf-8") as f:
            reqs = [line.strip() for line in f if line.strip() and not line.startswith("#")]
    except Exception as e:
        return False, f"Cannot read: {e}"
    reqs = [r for r in reqs if not r.startswith(("-r", "--", "-c"))]
    if not reqs:
        return True, "No installable requirements"
    ok, failed = 0, []
    for pkg in reqs:
        try:
            res = subprocess.run([sys.executable, "-m", "pip", "install", pkg],
                                 capture_output=True, text=True, timeout=180)
            if res.returncode == 0:
                ok += 1
            else:
                failed.append(pkg)
        except Exception:
            failed.append(pkg)
    msg = f"Installed {ok} package(s)."
    if failed:
        msg += " Failed: " + ", ".join(failed[:5])
    return len(failed) == 0, msg

def install_missing_imports(imports):
    pip_map = {
        "telebot": "pyTelegramBotAPI",
        "PIL": "Pillow",
        "cv2": "opencv-python",
        "Crypto": "pycryptodome",
        "bs4": "beautifulsoup4",
        "dotenv": "python-dotenv",
    }
    stdlib = {
        "os", "sys", "time", "json", "math", "random", "re", "subprocess",
        "threading", "sqlite3", "ast", "logging", "shutil", "zipfile",
        "tarfile", "datetime", "pathlib", "typing", "asyncio", "collections",
        "itertools", "functools", "hashlib", "base64", "html", "http",
        "urllib", "socket", "ssl", "email", "csv", "io", "string",
        "statistics", "traceback", "platform", "signal", "queue",
        "secrets", "uuid", "dataclasses", "enum", "contextlib",
    }
    missing = [m for m in imports if m not in stdlib and importlib.util.find_spec(m) is None]
    if not missing:
        return True, "All imports available"
    ok, failed = 0, []
    for mod in missing:
        pkg = pip_map.get(mod, mod)
        try:
            res = subprocess.run([sys.executable, "-m", "pip", "install", pkg],
                                 capture_output=True, text=True, timeout=180)
            if res.returncode == 0:
                ok += 1
            else:
                failed.append(mod)
        except Exception:
            failed.append(mod)
    msg = f"Installed {ok} missing module(s)."
    if failed:
        msg += " Failed: " + ", ".join(failed[:10])
    return len(failed) == 0, msg

def human_size(path):
    """Size of a file, or of a whole extracted folder."""
    try:
        if os.path.isdir(path):
            total = 0
            for root, _, files in os.walk(path):
                for name in files:
                    try:
                        total += os.path.getsize(os.path.join(root, name))
                    except OSError:
                        pass
        else:
            total = os.path.getsize(path)
    except OSError:
        return "-"
    for unit in ("B", "KB", "MB", "GB"):
        if total < 1024 or unit == "GB":
            return f"{total:.0f} {unit}" if unit == "B" else f"{total:.1f} {unit}"
        total /= 1024.0
    return f"{total:.1f} GB"

def get_file_content_preview(file_path, lines=20):
    try:
        with open(file_path, "r", encoding="utf-8", errors="replace") as f:
            content = f.readlines()
        return "".join(content[:lines])
    except Exception as e:
        return f"Error reading: {e}"

def get_env_vars(file_id):
    record = get_file_record(file_id)
    if not record:
        return {}
    try:
        return json.loads(record["env_vars"] or "{}")
    except:
        return {}

def set_env_vars(file_id, env_dict):
    update_file_record(file_id, env_vars=json.dumps(env_dict))

# ------------------------------------------------------------
# Bot instance and permission checks
# ------------------------------------------------------------
bot = telebot.TeleBot(BOT_TOKEN, parse_mode="HTML")

def is_allowed(user_id):
    return user_id in ALLOWED_USERS

def is_owner(user_id):
    return user_id == OWNER_ID

def safe_edit(text, chat_id, msg_id, reply_markup=None):
    """Edit a message; fall back to sending a new one instead of crashing."""
    if msg_id is None:
        bot.send_message(chat_id, text, reply_markup=reply_markup)
        return True
    try:
        bot.edit_message_text(text, chat_id, msg_id, reply_markup=reply_markup)
        return True
    except Exception as e:
        if "message is not modified" in str(e).lower():
            return True
        logger.warning("edit failed (%s), sending new message", e)
        try:
            bot.send_message(chat_id, text, reply_markup=reply_markup)
            return True
        except Exception as e2:
            logger.error("send failed too: %s", e2)
            return False

# ------------------------------------------------------------
# Keyboard builders
# ------------------------------------------------------------
def main_menu_kb():
    kb = ReplyKeyboardMarkup(resize_keyboard=True, row_width=2)
    kb.add(
        KeyboardButton("📤 Upload File"),
        KeyboardButton("📁 My Files"),
    )
    kb.add(
        KeyboardButton("⚡ Bot Status"),
        KeyboardButton("📊 Statistics"),
    )
    kb.add(
        KeyboardButton("⚙️ Settings"),
        KeyboardButton("❓ Help"),
    )
    return kb

def file_actions_kb(file_id, is_running=False):
    kb = InlineKeyboardMarkup()
    if is_running:
        kb.row(
            InlineKeyboardButton("⏹ Stop", callback_data=f"stop:{file_id}"),
            InlineKeyboardButton("🔁 Restart", callback_data=f"restart:{file_id}"),
        )
    else:
        kb.row(
            InlineKeyboardButton("▶️ Start", callback_data=f"start:{file_id}"),
            InlineKeyboardButton("🔁 Restart", callback_data=f"restart:{file_id}"),
        )
    kb.row(
        InlineKeyboardButton("🗑 Delete", callback_data=f"delete:{file_id}"),
        InlineKeyboardButton("📄 Logs", callback_data=f"logs:{file_id}"),
    )
    kb.row(
        InlineKeyboardButton("⬇️ Download", callback_data=f"download:{file_id}"),
        InlineKeyboardButton("✏️ Rename", callback_data=f"rename:{file_id}"),
    )
    kb.row(
        InlineKeyboardButton("🔄 Replace", callback_data=f"replace:{file_id}"),
        InlineKeyboardButton("🔧 Env Vars", callback_data=f"env:{file_id}"),
    )
    kb.row(
        InlineKeyboardButton("👁️ Preview", callback_data=f"preview:{file_id}"),
        InlineKeyboardButton("⬅️ Back", callback_data="back_to_files"),
    )
    return kb

def files_list_kb(files, page, total_pages, per_page=5):
    kb = InlineKeyboardMarkup()
    for f in files:
        emoji = "🟢" if f["status"] == "Running" else "🔴"
        label = (f["orig_name"] or f["filename"] or "file")[:30]
        kb.add(InlineKeyboardButton(
            f"{emoji} {label} ({f['file_type']})",
            callback_data=f"manage:{f['id']}"
        ))
    # Pagination row
    row = []
    if page > 0:
        row.append(InlineKeyboardButton("◀️ Prev", callback_data=f"files_page:{page-1}"))
    if page < total_pages - 1:
        row.append(InlineKeyboardButton("Next ▶️", callback_data=f"files_page:{page+1}"))
    if row:
        kb.row(*row)
    # Bulk actions
    kb.row(
        InlineKeyboardButton("▶️ Start All", callback_data="start_all"),
        InlineKeyboardButton("⏹ Stop All", callback_data="stop_all"),
    )
    kb.row(
        InlineKeyboardButton("🗑 Delete All", callback_data="delete_all"),
        InlineKeyboardButton("🔄 Refresh", callback_data="refresh_files"),
    )
    return kb

# ------------------------------------------------------------
# Start / Help
# ------------------------------------------------------------
@bot.message_handler(commands=["start", "help"])
def start_handler(message):
    if not is_allowed(message.from_user.id):
        bot.reply_to(message, "⛔ You are not authorised to use this bot.")
        return
    bot.send_message(
        message.chat.id,
        """
<b>🚀 Advanced Code Hosting Bot</b>

Upload and run Python / JavaScript code directly from Telegram.

<b>Features:</b>
• 📤 Upload .py, .js, .zip, .tar
• ▶️ Start / ⏹ Stop / 🔁 Restart
• 📄 Logs (view, download, clear)
• ⬇️ Download code
• 🔧 Environment variables per file
• ✏️ Rename / 🔄 Replace file
• 👁️ Preview file content
• 🔄 Auto‑restart on crash
• 📦 requirements.txt support
• ⚙️ Configurable settings

Send a file or use the buttons below.
        """,
        reply_markup=main_menu_kb(),
    )

# ------------------------------------------------------------
# Settings
# ------------------------------------------------------------
def settings_text_and_kb():
    auto = get_setting("auto_restart", "1") == "1"
    max_proc = int(get_setting("max_processes", str(MAX_RUNNING_PROCESSES)))
    kb = InlineKeyboardMarkup()
    kb.row(
        InlineKeyboardButton(f"\U0001f504 Auto\u2011Restart: {'ON' if auto else 'OFF'}",
                             callback_data="toggle_auto"),
        InlineKeyboardButton(f"\U0001f4ca Max Processes: {max_proc}",
                             callback_data="set_maxproc"),
    )
    kb.row(
        InlineKeyboardButton("\U0001f5d1 Clear All Logs", callback_data="clear_all_logs"),
        InlineKeyboardButton("\U0001f4be Backup DB", callback_data="backup_db"),
    )
    kb.row(InlineKeyboardButton("\u2b05\ufe0f Back", callback_data="back_main"))
    text = (
        "<b>\u2699\ufe0f Settings</b>\n\n"
        f"\U0001f504 Auto\u2011Restart: <b>{'ON' if auto else 'OFF'}</b>\n"
        f"\U0001f4ca Max Processes: <b>{max_proc}</b>\n\n"
        "Tap a button to change a setting."
    )
    return text, kb

def settings_view(chat_id, msg_id=None):
    text, kb = settings_text_and_kb()
    safe_edit(text, chat_id, msg_id, kb)

@bot.message_handler(func=lambda m: m.text == "\u2699\ufe0f Settings")
def settings_handler(message):
    if not is_allowed(message.from_user.id):
        return
    settings_view(message.chat.id)

# ------------------------------------------------------------
# File upload
# ------------------------------------------------------------
@bot.message_handler(func=lambda m: m.text == "📤 Upload File")
def upload_handler(message):
    if not is_allowed(message.from_user.id):
        return
    bot.send_message(
        message.chat.id,
        "📤 Send your file (Python .py, JavaScript .js, or archive .zip/.tar).\n"
        "For archives, the bot will auto‑detect the main file."
    )

def replace_file_with_document(message):
    """Handle the "Replace" flow: new upload overwrites an existing record."""
    user_id = message.from_user.id
    file_id = pending_replace.pop(user_id, None)
    if file_id is None:
        return
    record = get_file_record(file_id)
    if not record or record["user_id"] != user_id:
        bot.reply_to(message, "⛔ Access denied.")
        return

    try:
        info = bot.get_file(message.document.file_id)
        data = bot.download_file(info.file_path)
    except Exception as e:
        bot.reply_to(message, f"❌ Download failed: {e}")
        return

    stop_file_process(file_id)
    target_path = record["path"]
    doc_name = os.path.basename(message.document.file_name or "upload.bin")

    if doc_name.lower().endswith((".zip", ".tar", ".tar.gz", ".tgz")):
        temp_path = os.path.join(TEMP_DIR, f"replace_{file_id}_{int(time.time())}")
        os.makedirs(temp_path, exist_ok=True)
        archive_path = os.path.join(temp_path, doc_name)
        with open(archive_path, "wb") as f:
            f.write(data)
        ok, err = extract_archive(archive_path, temp_path)
        if not ok:
            bot.reply_to(message, f"❌ Extract failed: {err}")
            shutil.rmtree(temp_path, ignore_errors=True)
            return
        main_file = find_main_file(temp_path)
        if not main_file:
            bot.reply_to(message, "❌ No main Python/JS file found in archive.")
            shutil.rmtree(temp_path, ignore_errors=True)
            return
        new_type = get_file_type(main_file)
        display_name = os.path.basename(main_file)
        try:
            os.remove(archive_path)
        except OSError:
            pass
        # Swap old file/dir for the freshly extracted content
        if os.path.isdir(target_path):
            shutil.rmtree(target_path, ignore_errors=True)
        elif os.path.exists(target_path):
            os.remove(target_path)
        os.makedirs(target_path, exist_ok=True)
        for item in os.listdir(temp_path):
            shutil.move(os.path.join(temp_path, item), os.path.join(target_path, item))
        shutil.rmtree(temp_path, ignore_errors=True)
    else:
        new_type = get_file_type(doc_name)
        if new_type == "unknown":
            bot.reply_to(message, "❌ Unsupported file type. Send .py, .js, .zip, .tar.")
            return
        display_name = doc_name
        if os.path.isdir(target_path):
            shutil.rmtree(target_path, ignore_errors=True)
            new_path = os.path.join(os.path.dirname(target_path),
                                    f"{int(time.time())}_{doc_name}")
        else:
            new_path = os.path.join(os.path.dirname(target_path), doc_name)
        with open(new_path, "wb") as f:
            f.write(data)
        target_path = new_path

    update_file_record(file_id, path=target_path, file_type=new_type,
                       orig_name=display_name, status="Stopped", pid=None)
    bot.reply_to(message,
                 f"✅ File replaced: <b>{html_lib.escape(display_name)}</b>\n"
                 "Use 📁 My Files to open it again.")

@bot.message_handler(content_types=["document"])
def document_handler(message):
    user = message.from_user
    if not is_allowed(user.id):
        bot.reply_to(message, "⛔ Not authorised.")
        return

    user_id = user.id
    # A pending "Replace" upload must be handled here: this handler runs
    # before the catch-all pending-ops handler.
    if user_id in pending_replace:
        replace_file_with_document(message)
        return
    if count_user_files(user_id) >= MAX_FILES_PER_USER:
        bot.reply_to(message, f"❌ File limit reached ({MAX_FILES_PER_USER}).")
        return

    # Download file
    try:
        info = bot.get_file(message.document.file_id)
        data = bot.download_file(info.file_path)
    except Exception as e:
        bot.reply_to(message, f"❌ Download failed: {e}")
        return

    orig_name = message.document.file_name or "unknown"
    file_type = get_file_type(orig_name)
    if file_type == "unknown":
        bot.reply_to(message, "❌ Unsupported file type. Send .py, .js, .zip, .tar, .tar.gz, .tgz.")
        return

    user_dir = os.path.join(UPLOADS_DIR, str(user_id))
    os.makedirs(user_dir, exist_ok=True)

    safe_orig = os.path.basename(orig_name)
    safe_name = f"{int(time.time())}_{safe_orig}"
    file_path = os.path.join(user_dir, safe_name)

    try:
        with open(file_path, "wb") as f:
            f.write(data)
    except Exception as e:
        bot.reply_to(message, f"❌ Save failed: {e}")
        return

    final_path = file_path
    final_type = file_type
    main_file = None

    if file_type in ("zip", "archive"):
        bot.reply_to(message, "📦 Extracting archive...")
        extracted_dir = os.path.join(TEMP_DIR, f"ext_{user_id}_{int(time.time())}")
        os.makedirs(extracted_dir, exist_ok=True)
        ok, err = extract_archive(file_path, extracted_dir)
        if not ok:
            bot.reply_to(message, f"❌ Extract failed: {err}")
            shutil.rmtree(extracted_dir, ignore_errors=True)
            try: os.remove(file_path)
            except: pass
            return
        main_file = find_main_file(extracted_dir)
        if not main_file:
            bot.reply_to(message, "❌ No main Python/JS file found.")
            shutil.rmtree(extracted_dir, ignore_errors=True)
            try: os.remove(file_path)
            except: pass
            return
        final_path = extracted_dir
        final_type = get_file_type(main_file)
        bot.reply_to(message, f"✅ Main file: <b>{html_lib.escape(os.path.basename(main_file))}</b>")

    # Store record
    file_id = add_file_record(
        user_id,
        user.username or "",
        safe_name,
        safe_orig,
        final_path,
        final_type,
    )

    bot.reply_to(message, "⏳ Starting your code...")
    start_file_process(file_id, message.chat.id)

# ------------------------------------------------------------
# Process management functions
# ------------------------------------------------------------
def running_count():
    with proc_lock:
        return len(processes)

def start_file_process(file_id, chat_id, env_override=None):
    if running_count() >= int(get_setting("max_processes", str(MAX_RUNNING_PROCESSES))):
        bot.send_message(chat_id, f"⚠️ Maximum processes reached.")
        return False

    record = get_file_record(file_id)
    if not record:
        bot.send_message(chat_id, "❌ File not found.")
        return False

    with proc_lock:
        if file_id in processes and processes[file_id]["process"].poll() is None:
            bot.send_message(chat_id, "🟢 Already running.")
            return True
        processes.pop(file_id, None)

    file_path = record["path"]
    orig_name = record["orig_name"]

    if os.path.isdir(file_path):
        target = find_main_file(file_path)
        if not target:
            bot.send_message(chat_id, "❌ No main file found.")
            return False
        working_dir = os.path.dirname(target)
    else:
        if not os.path.exists(file_path):
            bot.send_message(chat_id, "❌ File missing.")
            return False
        target = file_path
        working_dir = os.path.dirname(file_path)

    ext = os.path.splitext(target)[1].lower()
    if ext == ".py":
        # Install requirements
        req_path = os.path.join(working_dir, "requirements.txt")
        if os.path.exists(req_path):
            bot.send_message(chat_id, "📦 Installing requirements.txt...")
            ok, msg = install_requirements_from_file(req_path)
            bot.send_message(chat_id, f"{'✅' if ok else '⚠️'} {msg}")
        # Install missing imports
        imports = extract_imports(target)
        if imports:
            ok, msg = install_missing_imports(imports)
            bot.send_message(chat_id, f"📦 Imports: {msg}")
        command = [sys.executable, target]
    elif ext == ".js":
        if shutil.which("node") is None:
            bot.send_message(chat_id, "❌ Node.js not installed.")
            return False
        command = ["node", target]
    else:
        bot.send_message(chat_id, f"❌ Unsupported file: {ext}")
        return False

    log_path = os.path.join(LOGS_DIR, f"file_{file_id}_{int(time.time())}.log")
    try:
        log_file = open(log_path, "w", encoding="utf-8")
    except Exception as e:
        bot.send_message(chat_id, f"❌ Cannot create log: {e}")
        return False

    # Environment variables from DB + override
    env_vars = get_env_vars(file_id)
    env = os.environ.copy()
    env.update(env_vars)
    if env_override:
        env.update(env_override)

    try:
        process = subprocess.Popen(
            command,
            stdout=log_file,
            stderr=subprocess.STDOUT,
            cwd=working_dir,
            text=True,
            env=env,
        )
    except Exception as e:
        log_file.close()
        bot.send_message(chat_id, f"❌ Failed to start: {e}")
        return False

    run_id = record_run_start(file_id, process.pid, log_path)
    update_file_record(file_id, pid=process.pid, status="Running")

    with proc_lock:
        processes[file_id] = {
            "process": process,
            "run_id": run_id,
            "log_path": log_path,
            "started_at": datetime.utcnow().isoformat(),
            "chat_id": chat_id,
            "target": target,
        }

    # Check if it crashed immediately
    time.sleep(2)
    if process.poll() is not None:
        exit_code = process.returncode
        try:
            log_file.flush()
            log_file.close()
        except:
            pass
        update_file_record(file_id, pid=None, status="Stopped")
        with proc_lock:
            processes.pop(file_id, None)
        record_run_finish(run_id, exit_code)
        early_log = ""
        try:
            with open(log_path, encoding="utf-8", errors="replace") as f:
                early_log = f.read()[-2500:]
        except:
            pass
        bot.send_message(
            chat_id,
            f"❌ <b>Code crashed on start</b>\n"
            f"File: <b>{html_lib.escape(orig_name)}</b>\n"
            f"Exit code: <code>{exit_code}</code>\n\n"
            f"<pre>{html_lib.escape(early_log or 'No output')}</pre>"
        )
        if get_setting("auto_restart", "1") == "1":
            bot.send_message(chat_id, f"🔄 Auto‑restart in {RESTART_DELAY}s.")
            threading.Thread(target=restart_after_delay, args=(file_id, chat_id), daemon=True).start()
        return False

    bot.send_message(
        chat_id,
        f"🚀 <b>Your code is running!</b>\n"
        f"File: <b>{html_lib.escape(orig_name)}</b>\n"
        f"PID: <code>{process.pid}</code>\n"
        f"Status: 🟢 Running"
    )
    threading.Thread(target=monitor_process, args=(file_id,), daemon=True).start()
    return True

def restart_after_delay(file_id, chat_id):
    time.sleep(RESTART_DELAY)
    record = get_file_record(file_id)
    if record and record["status"] == "Stopped":
        start_file_process(file_id, chat_id)

def monitor_process(file_id):
    with proc_lock:
        info = processes.get(file_id)
    if not info:
        return
    process = info["process"]
    run_id = info["run_id"]
    log_path = info["log_path"]
    chat_id = info["chat_id"]
    target = info["target"]

    try:
        exit_code = process.wait()
    except:
        exit_code = -1

    try:
        record_run_finish(run_id, exit_code)
    except:
        pass

    with proc_lock:
        processes.pop(file_id, None)
    update_file_record(file_id, pid=None, status="Stopped")

    if exit_code in (0, -15):
        return

    crash_log = ""
    try:
        with open(log_path, encoding="utf-8", errors="replace") as f:
            crash_log = "".join(f.readlines()[-30:])[-2000:]
    except:
        pass

    bot.send_message(
        chat_id,
        f"⚠️ <b>Your code stopped/crashed</b>\n"
        f"File: <b>{html_lib.escape(os.path.basename(target))}</b>\n"
        f"Exit code: <code>{exit_code}</code>\n\n"
        f"<pre>{html_lib.escape(crash_log or 'No log')}</pre>"
    )
    if get_setting("auto_restart", "1") == "1":
        bot.send_message(chat_id, f"🔄 Restarting in {RESTART_DELAY}s...")
        threading.Thread(target=restart_after_delay, args=(file_id, chat_id), daemon=True).start()

def stop_file_process(file_id):
    with proc_lock:
        info = processes.get(file_id)
        if not info:
            update_file_record(file_id, pid=None, status="Stopped")
            return False
        process = info["process"]
        try:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
        except Exception as e:
            logger.error("Stop error: %s", e)
        processes.pop(file_id, None)
    update_file_record(file_id, pid=None, status="Stopped")
    return True

# ------------------------------------------------------------
# File actions: logs, download, delete, rename, replace, env, preview
# ------------------------------------------------------------
def get_log_content(file_id, lines=80):
    log_path = None
    with proc_lock:
        info = processes.get(file_id)
        if info:
            log_path = info["log_path"]
    if not log_path:
        log_path = get_last_run_log_path(file_id)
    if not log_path or not os.path.exists(log_path):
        return "No log file found."
    try:
        with open(log_path, encoding="utf-8", errors="replace") as f:
            content = f.readlines()
        return "".join(content[-lines:]) or "No logs yet."
    except Exception as e:
        return f"Log error: {e}"

def delete_file(file_id, user_id):
    record = get_file_record(file_id)
    if not record or record["user_id"] != user_id:
        return False, "File not found or access denied."
    stop_file_process(file_id)
    try:
        path = record["path"]
        if os.path.isdir(path):
            shutil.rmtree(path, ignore_errors=True)
        elif os.path.exists(path):
            os.remove(path)
    except Exception as e:
        logger.error("Delete error: %s", e)
    remove_file_record(file_id)
    return True, "File deleted."

def send_download(chat_id, file_id, user_id):
    record = get_file_record(file_id)
    if not record or record["user_id"] != user_id:
        bot.send_message(chat_id, "⛔ Access denied.")
        return
    path = record["path"]
    try:
        if os.path.isdir(path):
            archive_base = os.path.join(TEMP_DIR, f"download_{file_id}_{user_id}")
            archive_path = shutil.make_archive(archive_base, "zip", path)
            with open(archive_path, "rb") as f:
                bot.send_document(chat_id, f, caption=f"📦 {record['orig_name']}")
            try: os.remove(archive_path)
            except: pass
        elif os.path.exists(path):
            with open(path, "rb") as f:
                bot.send_document(chat_id, f, caption=f"📄 {record['orig_name']}")
        else:
            bot.send_message(chat_id, "❌ File not found on disk.")
    except Exception as e:
        bot.send_message(chat_id, f"❌ Download failed: {e}")

# ------------------------------------------------------------
# Callback handlers
# ------------------------------------------------------------
@bot.callback_query_handler(func=lambda call: True)
def callback_handler(call):
    user_id = call.from_user.id
    if not is_allowed(user_id):
        bot.answer_callback_query(call.id, "⛔ Not authorised.")
        return

    data = call.data
    chat_id = call.message.chat.id
    msg_id = call.message.message_id

    try:
        # ---- Navigation ----
        if data == "back_main":
            safe_edit("🏠 Main menu", chat_id, msg_id, main_menu_kb())
            bot.answer_callback_query(call.id)
            return

        if data == "back_to_files":
            send_files_list(chat_id, user_id, edit=True, msg_id=msg_id)
            bot.answer_callback_query(call.id)
            return

        if data == "refresh_files":
            send_files_list(chat_id, user_id, edit=True, msg_id=msg_id)
            bot.answer_callback_query(call.id, "Refreshed")
            return

        # ---- File list pagination ----
        if data.startswith("files_page:"):
            page = int(data.split(":")[1])
            send_files_list(chat_id, user_id, page=page, edit=True, msg_id=msg_id)
            bot.answer_callback_query(call.id)
            return

        # ---- File management ----
        if data.startswith("manage:"):
            file_id = int(data.split(":")[1])
            record = get_file_record(file_id)
            if not record or record["user_id"] != user_id:
                bot.answer_callback_query(call.id, "Access denied.")
                return
            running = file_id in processes and processes[file_id]["process"].poll() is None
            text = (
                f"⚙️ <b>File Management</b>\n\n"
                f"📄 File: <b>{html_lib.escape(record['orig_name'])}</b>\n"
                f"📦 Type: {record['file_type']}\n"
                f"📊 Status: {'🟢 Running' if running else '🔴 Stopped'}\n"
                f"🆔 PID: {record['pid'] or '-'}\n"
                f"📏 Size: {human_size(record['path'])}\n"
                f"⏰ Uploaded: {(record['uploaded_at'] or '')[:16]}"
            )
            safe_edit(text, chat_id, msg_id, file_actions_kb(file_id, running))
            bot.answer_callback_query(call.id)
            return

        # ---- Start / Stop / Restart ----
        if data.startswith("start:"):
            file_id = int(data.split(":")[1])
            bot.answer_callback_query(call.id, "Starting...")
            start_file_process(file_id, chat_id)
            # Re‑show management
            record = get_file_record(file_id)
            if record:
                running = file_id in processes and processes[file_id]["process"].poll() is None
                text = f"⚙️ <b>File Management</b>\n\n📄 File: <b>{html_lib.escape(record['orig_name'])}</b>\nStatus: {'🟢 Running' if running else '🔴 Stopped'}"
                safe_edit(text, chat_id, msg_id, file_actions_kb(file_id, running))
            return

        if data.startswith("stop:"):
            file_id = int(data.split(":")[1])
            bot.answer_callback_query(call.id, "Stopping...")
            stop_file_process(file_id)
            bot.send_message(chat_id, "⏹ Process stopped.")
            record = get_file_record(file_id)
            if record:
                running = False
                text = f"⚙️ <b>File Management</b>\n\n📄 File: <b>{html_lib.escape(record['orig_name'])}</b>\nStatus: 🔴 Stopped"
                safe_edit(text, chat_id, msg_id, file_actions_kb(file_id, running))
            return

        if data.startswith("restart:"):
            file_id = int(data.split(":")[1])
            bot.answer_callback_query(call.id, "Restarting...")
            stop_file_process(file_id)
            start_file_process(file_id, chat_id)
            record = get_file_record(file_id)
            if record:
                running = file_id in processes and processes[file_id]["process"].poll() is None
                text = f"⚙️ <b>File Management</b>\n\n📄 File: <b>{html_lib.escape(record['orig_name'])}</b>\nStatus: {'🟢 Running' if running else '🔴 Stopped'}"
                safe_edit(text, chat_id, msg_id, file_actions_kb(file_id, running))
            return

        # ---- Delete ----
        if data.startswith("delete:"):
            file_id = int(data.split(":")[1])
            bot.answer_callback_query(call.id, "Deleting...")
            ok, msg = delete_file(file_id, user_id)
            bot.answer_callback_query(call.id, "Deleted" if ok else "Failed")
            bot.send_message(chat_id, f"{'🗑 ' if ok else '❌ '}{msg}")
            if ok:
                send_files_list(chat_id, user_id, edit=True, msg_id=msg_id)
            return

        # ---- Logs ----
        if data.startswith("logs:"):
            file_id = int(data.split(":")[1])
            bot.answer_callback_query(call.id, "Fetching logs...")
            record = get_file_record(file_id)
            if not record or record["user_id"] != user_id:
                bot.send_message(chat_id, "⛔ Access denied.")
                return
            logs = get_log_content(file_id, lines=100)
            if len(logs) > 5000:
                logs = "...truncated...\n" + logs[-5000:]
            kb = InlineKeyboardMarkup()
            kb.row(
                InlineKeyboardButton("📥 Download Log", callback_data=f"download_log:{file_id}"),
                InlineKeyboardButton("🗑 Clear Log", callback_data=f"clear_log:{file_id}"),
            )
            kb.row(InlineKeyboardButton("⬅️ Back", callback_data=f"manage:{file_id}"))
            bot.send_message(
                chat_id,
                f"📄 <b>Logs: {html_lib.escape(record['orig_name'])}</b>\n\n<pre>{html_lib.escape(logs)}</pre>",
                reply_markup=kb
            )
            return

        if data.startswith("download_log:"):
            file_id = int(data.split(":")[1])
            bot.answer_callback_query(call.id, "Preparing log...")
            log_path = None
            with proc_lock:
                info = processes.get(file_id)
                if info:
                    log_path = info["log_path"]
            if not log_path:
                log_path = get_last_run_log_path(file_id)
            if log_path and os.path.exists(log_path):
                try:
                    with open(log_path, "rb") as f:
                        bot.send_document(chat_id, f, caption=f"📄 Log for file #{file_id}")
                except Exception as e:
                    bot.send_message(chat_id, f"❌ {e}")
            else:
                bot.send_message(chat_id, "❌ Log file not found.")
            return

        if data.startswith("clear_log:"):
            file_id = int(data.split(":")[1])
            bot.answer_callback_query(call.id, "Clearing log...")
            # Delete the log file if exists
            log_path = None
            with proc_lock:
                info = processes.get(file_id)
                if info:
                    log_path = info["log_path"]
            if not log_path:
                log_path = get_last_run_log_path(file_id)
            if log_path and os.path.exists(log_path):
                try:
                    os.remove(log_path)
                    bot.send_message(chat_id, "🗑 Log file cleared.")
                except Exception as e:
                    bot.send_message(chat_id, f"❌ {e}")
            else:
                bot.send_message(chat_id, "❌ No log file to clear.")
            return

        # ---- Download code ----
        if data.startswith("download:"):
            file_id = int(data.split(":")[1])
            bot.answer_callback_query(call.id, "Preparing download...")
            send_download(chat_id, file_id, user_id)
            return

        # ---- Rename ----
        if data.startswith("rename:"):
            file_id = int(data.split(":")[1])
            bot.answer_callback_query(call.id, "Send the new name")
            pending_rename[user_id] = file_id
            bot.send_message(chat_id, f"✏️ Send the new name for <b>file #{file_id}</b> (name only, no path).")
            return

        # ---- Replace ----
        if data.startswith("replace:"):
            file_id = int(data.split(":")[1])
            bot.answer_callback_query(call.id, "Send the new file to replace this one.")
            pending_replace[user_id] = file_id
            bot.send_message(chat_id, f"📤 Send the new file to replace file #{file_id}.")
            return

        # ---- Environment Variables ----
        if data.startswith("env:"):
            file_id = int(data.split(":")[1])
            bot.answer_callback_query(call.id, "Manage environment variables.")
            record = get_file_record(file_id)
            if not record or record["user_id"] != user_id:
                bot.send_message(chat_id, "⛔ Access denied.")
                return
            env_vars = get_env_vars(file_id)
            env_text = "\n".join(f"{k}={v}" for k, v in env_vars.items()) if env_vars else "No variables set."
            kb = InlineKeyboardMarkup()
            kb.row(
                InlineKeyboardButton("✏️ Set/Update", callback_data=f"env_set:{file_id}"),
                InlineKeyboardButton("🗑 Clear All", callback_data=f"env_clear:{file_id}"),
            )
            kb.row(InlineKeyboardButton("⬅️ Back", callback_data=f"manage:{file_id}"))
            bot.send_message(
                chat_id,
                f"🔧 <b>Environment Variables for {html_lib.escape(record['orig_name'])}</b>\n\n<pre>{html_lib.escape(env_text)}</pre>",
                reply_markup=kb
            )
            return

        if data.startswith("env_set:"):
            file_id = int(data.split(":")[1])
            bot.answer_callback_query(call.id, "Send environment variables as JSON.")
            pending_env[user_id] = file_id
            bot.send_message(
                chat_id,
                "🔧 Send a JSON object with the environment variables, e.g.:\n"
                '<code>{"VAR1": "value1", "VAR2": "value2"}</code>'
            )
            return

        if data.startswith("env_clear:"):
            file_id = int(data.split(":")[1])
            bot.answer_callback_query(call.id, "Clearing all env vars.")
            set_env_vars(file_id, {})
            bot.send_message(chat_id, "✅ Environment variables cleared.")
            return

        # ---- Preview ----
        if data.startswith("preview:"):
            file_id = int(data.split(":")[1])
            bot.answer_callback_query(call.id, "Fetching preview...")
            record = get_file_record(file_id)
            if not record or record["user_id"] != user_id:
                bot.send_message(chat_id, "⛔ Access denied.")
                return
            path = record["path"]
            if os.path.isdir(path):
                target = find_main_file(path) or path
            else:
                target = path
            preview = get_file_content_preview(target, lines=30)
            if len(preview) > 4000:
                preview = preview[:4000] + "\n...truncated"
            bot.send_message(
                chat_id,
                f"👁️ <b>Preview of {html_lib.escape(os.path.basename(target))}</b>\n\n<pre>{html_lib.escape(preview)}</pre>",
                reply_markup=InlineKeyboardMarkup().add(InlineKeyboardButton("⬅️ Back", callback_data=f"manage:{file_id}"))
            )
            return

        # ---- Bulk actions ----
        if data == "start_all":
            bot.answer_callback_query(call.id, "Starting all stopped files...")
            files = list_user_files(user_id)
            started = 0
            for f in files:
                if f["status"] != "Running":
                    if start_file_process(f["id"], chat_id):
                        started += 1
                    time.sleep(0.5)
            bot.send_message(chat_id, f"▶️ Started {started} file(s).")
            send_files_list(chat_id, user_id, edit=True, msg_id=msg_id)
            return

        if data == "stop_all":
            bot.answer_callback_query(call.id, "Stopping all running files...")
            files = list_user_files(user_id)
            stopped = 0
            for f in files:
                if f["status"] == "Running":
                    if stop_file_process(f["id"]):
                        stopped += 1
                    time.sleep(0.5)
            bot.send_message(chat_id, f"⏹ Stopped {stopped} file(s).")
            send_files_list(chat_id, user_id, edit=True, msg_id=msg_id)
            return

        if data == "delete_all":
            bot.answer_callback_query(call.id, "Deleting all files...")
            files = list_user_files(user_id)
            deleted = 0
            for f in files:
                ok, _ = delete_file(f["id"], user_id)
                if ok:
                    deleted += 1
            bot.send_message(chat_id, f"🗑 Deleted {deleted} file(s).")
            send_files_list(chat_id, user_id, edit=True, msg_id=msg_id)
            return

        # ---- Settings callbacks ----
        if data == "toggle_auto":
            current = get_setting("auto_restart", "1") == "1"
            new = "0" if current else "1"
            set_setting("auto_restart", new)
            bot.answer_callback_query(call.id, f"Auto‑restart {'ON' if new=='1' else 'OFF'}")
            settings_view(chat_id, msg_id)
            return

        if data == "set_maxproc":
            bot.answer_callback_query(call.id, "Send new max processes as a number.")
            pending_maxproc[user_id] = True
            bot.send_message(chat_id, "📊 Send the new maximum number of concurrent processes (integer).")
            return

        if data == "clear_all_logs":
            bot.answer_callback_query(call.id, "Clearing all log files...")
            count = 0
            for f in os.listdir(LOGS_DIR):
                path = os.path.join(LOGS_DIR, f)
                if os.path.isfile(path):
                    try:
                        os.remove(path)
                        count += 1
                    except:
                        pass
            bot.send_message(chat_id, f"🗑 Cleared {count} log file(s).")
            settings_view(chat_id, msg_id)
            return

        if data == "backup_db":
            bot.answer_callback_query(call.id, "Creating backup...")
            backup_path = os.path.join(TEMP_DIR, f"backup_{int(time.time())}.db")
            try:
                shutil.copy2(DB_PATH, backup_path)
                with open(backup_path, "rb") as f:
                    bot.send_document(chat_id, f, caption="💾 Database backup")
                try: os.remove(backup_path)
                except: pass
            except Exception as e:
                bot.send_message(chat_id, f"❌ Backup failed: {e}")
            return

        bot.answer_callback_query(call.id, "Unknown action.")

    except Exception as e:
        logger.exception("Callback error")
        try:
            bot.answer_callback_query(call.id, "Error.")
            bot.send_message(chat_id, f"❌ Error: {e}")
        except:
            pass

# ------------------------------------------------------------
# My Files list with pagination
# ------------------------------------------------------------
def send_files_list(chat_id, user_id, page=0, edit=False, msg_id=None):
    per_page = 5
    total = count_user_files(user_id)
    total_pages = (total + per_page - 1) // per_page
    if page < 0:
        page = 0
    if page >= total_pages and total_pages > 0:
        page = total_pages - 1
    files = list_user_files(user_id, limit=per_page, offset=page*per_page)

    if not files:
        text = "📁 <b>Your Files</b>\n\nNo files uploaded yet."
        kb = InlineKeyboardMarkup().add(InlineKeyboardButton("🔄 Refresh", callback_data="refresh_files"))
        if edit and msg_id:
            safe_edit(text, chat_id, msg_id, kb)
        else:
            bot.send_message(chat_id, text, reply_markup=kb)
        return

    text = f"📁 <b>Your Files</b> (Page {page+1}/{total_pages if total_pages>0 else 1})\n\n"
    kb = files_list_kb(files, page, total_pages, per_page)

    if edit and msg_id:
        safe_edit(text, chat_id, msg_id, kb)
    else:
        bot.send_message(chat_id, text, reply_markup=kb)

@bot.message_handler(func=lambda m: m.text == "📁 My Files")
def my_files_handler(message):
    if not is_allowed(message.from_user.id):
        return
    send_files_list(message.chat.id, message.from_user.id)

# ------------------------------------------------------------
# Status / Statistics
# ------------------------------------------------------------
@bot.message_handler(func=lambda m: m.text == "⚡ Bot Status")
def status_handler(message):
    if not is_allowed(message.from_user.id):
        return
    uptime = datetime.utcnow() - START_TIME
    running = running_count()
    maxp = int(get_setting("max_processes", str(MAX_RUNNING_PROCESSES)))
    auto = get_setting("auto_restart", "1") == "1"
    bot.send_message(
        message.chat.id,
        f"⚡ <b>Bot Status</b>\n\n"
        f"🟢 Hosting Manager: Online\n"
        f"🧩 Build: {BOT_VERSION}\n"
        f"🚀 Running: {running}/{maxp}\n"
        f"🔄 Auto‑Restart: {'ON' if auto else 'OFF'}\n"
        f"⏱ Uptime: {uptime.days}d {uptime.seconds//3600}h {(uptime.seconds%3600)//60}m"
    )

@bot.message_handler(func=lambda m: m.text == "📊 Statistics")
def stats_handler(message):
    if not is_allowed(message.from_user.id):
        return
    total = count_user_files(message.from_user.id)
    running = sum(1 for f in list_user_files(message.from_user.id)
                  if f["status"] == "Running")
    bot.send_message(
        message.chat.id,
        f"📊 <b>Statistics</b>\n\n"
        f"📁 Total files: {total}\n"
        f"🟢 Running: {running}\n"
        f"🔴 Stopped: {total - running}"
    )

# ------------------------------------------------------------
# Help
# ------------------------------------------------------------
@bot.message_handler(func=lambda m: m.text == "❓ Help")
def help_handler(message):
    start_handler(message)  # reuse

# ------------------------------------------------------------
# Pending operations (multi‑step flows) — MUST be registered last,
# otherwise it swallows the menu buttons ("📁 My Files" etc.).
# ------------------------------------------------------------
@bot.message_handler(func=lambda m: True, content_types=["text", "document"])
def handle_pending_ops(message):
    user_id = message.from_user.id
    if not is_allowed(user_id):
        return

    # Replace file
    if user_id in pending_replace:
        if message.document:
            replace_file_with_document(message)
        else:
            bot.reply_to(message, "📤 Send the new file (.py, .js, .zip, .tar) to replace it.")
        return

    # Rename
    if user_id in pending_rename:
        file_id = pending_rename.pop(user_id)
        new_name = (message.text or "").strip()
        if not new_name:
            bot.reply_to(message, "❌ Name cannot be empty. Tap ✏️ Rename again.")
            return
        record = get_file_record(file_id)
        if not record or record["user_id"] != user_id:
            bot.reply_to(message, "⛔ Access denied.")
            return
        update_file_record(file_id, orig_name=new_name)
        bot.reply_to(message, f"✅ Renamed to <b>{html_lib.escape(new_name)}</b>")
        return

    # Environment variables
    if user_id in pending_env:
        file_id = pending_env.pop(user_id)
        record = get_file_record(file_id)
        if not record or record["user_id"] != user_id:
            bot.reply_to(message, "⛔ Access denied.")
            return
        try:
            env_dict = json.loads(message.text or "")
            if not isinstance(env_dict, dict):
                raise ValueError("Must be a JSON object.")
            for k, v in env_dict.items():
                env_dict[k] = str(v)
            set_env_vars(file_id, env_dict)
            bot.reply_to(message, f"✅ {len(env_dict)} environment variable(s) saved.")
        except Exception as e:
            bot.reply_to(message, f"❌ Invalid JSON: {e}\nExample: <code>{{\"VAR1\": \"value\"}}</code>")
        return

    # Max processes
    if user_id in pending_maxproc:
        pending_maxproc.pop(user_id)
        try:
            val = int((message.text or "").strip())
            if val < 1:
                raise ValueError
            set_setting("max_processes", str(val))
            bot.reply_to(message, f"✅ Max processes set to {val}.")
        except Exception:
            bot.reply_to(message, "❌ Please send a positive integer.")
        return

# ------------------------------------------------------------
# Reset states on startup
# ------------------------------------------------------------
def reset_running_states():
    with db_lock:
        cur = conn.cursor()
        cur.execute("UPDATE files SET pid=NULL, status='Stopped' WHERE status='Running'")
        conn.commit()

reset_running_states()

# ------------------------------------------------------------
# Start bot
# ------------------------------------------------------------
def start_bot():
    logger.info("Advanced hosting bot starting... build %s", BOT_VERSION)
    while True:
        try:
            bot.infinity_polling(timeout=60, long_polling_timeout=50, skip_pending=True)
        except KeyboardInterrupt:
            logger.info("Bot stopped by user.")
            break
        except Exception as e:
            logger.exception("Polling error: %s", e)
            time.sleep(5)

if __name__ == "__main__":
    logger.info("Telegram Code Hosting Bot (Advanced) started.")
    start_bot()