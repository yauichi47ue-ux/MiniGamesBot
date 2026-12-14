#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Telegram 1-v-1 mini-games bot. Games are linked by Telegram deep links.
Each player interacts with the bot in their own private chat; the bot keeps
both sides synchronized. A bot cannot post into the private DM between users.

Python 3.10+
Install: pip install "python-telegram-bot>=21,<23"
Run:
  1. Set BOT_TOKEN to a fresh token from @BotFather.
  2. Run: python bot.py
"""

import asyncio
import json
import logging
import os
import random
import re
import sqlite3
import time
import uuid
from datetime import datetime, timezone, timedelta
from typing import Any

from telegram import (
    Update, InlineKeyboardButton, InlineKeyboardMarkup,
    ReplyKeyboardMarkup, BotCommand, MenuButtonCommands,
)
from telegram.constants import ParseMode
from telegram.ext import (
    Application, CallbackQueryHandler, CommandHandler, ContextTypes,
    MessageHandler, filters,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
log = logging.getLogger("mini_games")

# Укажи новый токен через переменную окружения BOT_TOKEN.
# Старый токен из загруженного файла был раскрыт в переписке — его нужно
# отозвать у @BotFather и выпустить новый.
BOT_TOKEN = os.getenv("BOT_TOKEN", "ВСТАВЬ_СЮДА_НОВЫЙ_ТОКЕН")

try:
    import chess  # pip install python-chess
except ImportError:
    chess = None

DB_PATH = os.getenv("DB_PATH", "games.sqlite3")
BACKUP_DIR = os.getenv("BACKUP_DIR", "backups")
BACKUP_INTERVAL_SECONDS = max(3600, int(os.getenv("BACKUP_INTERVAL_SECONDS", "21600")))  # 6 часов
BACKUP_KEEP_COUNT = max(2, int(os.getenv("BACKUP_KEEP_COUNT", "10")))
BOT_USERNAME = ""
BOT_ID = -1
BOARD_GAMES = {"ttt", "battleship", "connect4", "durak"}
conn = sqlite3.connect(DB_PATH, check_same_thread=False)
conn.row_factory = sqlite3.Row

def create_db_backup() -> str:
    """Create a consistent SQLite snapshot and keep only the newest backups."""
    os.makedirs(BACKUP_DIR, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S_UTC")
    final_path = os.path.join(BACKUP_DIR, f"games_backup_{stamp}.sqlite3")
    temp_path = final_path + ".tmp"
    destination = sqlite3.connect(temp_path)
    try:
        conn.backup(destination)
        check = destination.execute("PRAGMA quick_check").fetchone()
        if not check or check[0] != "ok":
            raise RuntimeError(f"Проверка резервной копии не пройдена: {check[0] if check else 'нет ответа'}")
    finally:
        destination.close()
    os.replace(temp_path, final_path)

    backups = sorted(
        (os.path.join(BACKUP_DIR, name) for name in os.listdir(BACKUP_DIR)
         if name.startswith("games_backup_") and name.endswith(".sqlite3")),
        key=os.path.getmtime, reverse=True
    )
    for old_path in backups[BACKUP_KEEP_COUNT:]:
        try:
            os.remove(old_path)
        except OSError:
            log.warning("Не удалось удалить старую резервную копию: %s", old_path)
    return final_path


async def automatic_backup_loop(application):
    """Periodic local backups; configure a persistent volume on the hosting provider."""
    while True:
        await asyncio.sleep(BACKUP_INTERVAL_SECONDS)
        try:
            path = await asyncio.to_thread(create_db_backup)
            log.info("Automatic database backup created: %s", path)
        except Exception:
            log.exception("Automatic database backup failed")


GAME_NAMES = {
    "ttt": "❌ Крестики-нолики",
    "rps": "✊ Камень, ножницы, бумага",
    "coin": "🪙 Орёл или решка",
    "guess": "🔢 Угадай число",
    "hang": "🔤 Виселица",
    "quiz": "🧠 Викторина",
    "math": "➗ Математическая дуэль",
    "odd": "🔢 Чёт или нечёт",
    "cities": "🌍 Города",
    "chain": "🔗 Цепочка слов",
    "word": "🔎 Угадай слово",
    "truth": "❓ Правда или ложь",
    "character": "🕵️ Угадай персонажа",
    "battleship": "🚢 Морской бой (мини)",
    "reaction": "⚡ Быстрая реакция",
    "connect4": "🔴 Четыре в ряд",
    "durak": "🃏 Дурак (36 карт)",
}
QUIZ = [
    ("Сколько будет 9 × 7?", ["56", "63", "72"], 1),
    ("Какая планета ближе всего к Солнцу?", ["Меркурий", "Венера", "Марс"], 0),
    ("Сколько градусов в прямом угле?", ["45", "90", "180"], 1),
    ("Столица Италии?", ["Мадрид", "Рим", "Афины"], 1),
    ("Какой океан самый большой?", ["Тихий", "Индийский", "Северный Ледовитый"], 0),
    ("Сколько дней в високосном году?", ["365", "366", "367"], 1),
    ("Какое животное — самое высокое?", ["Жираф", "Слон", "Верблюд"], 0),
    ("Химический символ золота?", ["Ag", "Au", "Fe"], 1),
    ("Сколько континентов обычно выделяют?", ["5", "6", "7"], 2),
    ("Кто написал «Ромео и Джульетту»?", ["Шекспир", "Пушкин", "Диккенс"], 0),
]
WORDS = ["телефон", "самолёт", "пингвин", "космонавт", "велосипед",
         "шоколад", "черепаха", "аквариум", "апельсин", "пирамида"]
CHARACTERS = [
    ("Я живу в Готэме и ношу плащ.", "Бэтмен"),
    ("Я волшебник со шрамом в виде молнии.", "Гарри Поттер"),
    ("Я деревянный мальчик, у которого растёт нос.", "Буратино"),
    ("Я детектив, живущий на Бейкер-стрит.", "Шерлок Холмс"),
    ("Я зелёный огр из сказки.", "Шрек"),
]
TRUTH = [
    ("У осьминога три сердца.", True),
    ("У пауков шесть ног.", False),
    ("Молния горячее поверхности Солнца.", True),
    ("У человека пять лёгких.", False),
    ("Банан — ягода с ботанической точки зрения.", True),
    ("У взрослого человека обычно 206 костей.", True),
]
CITIES = {"москва", "минск", "киев", "казань", "томск", "самара",
          "астрахань", "новосибирск", "владивосток", "калуга", "гомель",
          "лондон", "париж", "рим", "токио", "берлин", "варшава",
          "лиссабон", "ньюйорк", "каир", "пекин", "сочи", "иркутск",
          "омск", "пермь", "ростов", "тверь", "ярославль", "екатеринбург"}
USED_WORDS = set()

def init_db():
    with conn:
        conn.execute("""CREATE TABLE IF NOT EXISTS users(
            user_id INTEGER PRIMARY KEY, username TEXT, full_name TEXT,
            wins INTEGER DEFAULT 0, losses INTEGER DEFAULT 0, draws INTEGER DEFAULT 0,
            games INTEGER DEFAULT 0, coins INTEGER DEFAULT 100)""")
        try:
            conn.execute("ALTER TABLE users ADD COLUMN coins INTEGER DEFAULT 100")
        except sqlite3.OperationalError:
            pass
        try:
            conn.execute("ALTER TABLE users ADD COLUMN is_banned INTEGER DEFAULT 0")
        except sqlite3.OperationalError:
            pass
        conn.execute("CREATE TABLE IF NOT EXISTS bot_settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        conn.execute("CREATE TABLE IF NOT EXISTS user_preferences (user_id INTEGER PRIMARY KEY, notifications_enabled INTEGER NOT NULL DEFAULT 1)")
        conn.execute("""CREATE TABLE IF NOT EXISTS matches(
            code TEXT PRIMARY KEY, kind TEXT, creator INTEGER, opponent INTEGER,
            state TEXT, status TEXT, created REAL)""")
        conn.execute("""CREATE TABLE IF NOT EXISTS admin_users(
            user_id INTEGER PRIMARY KEY, added_by INTEGER NOT NULL, added_at REAL NOT NULL)""")
        conn.execute("""CREATE TABLE IF NOT EXISTS admin_credentials(
            user_id INTEGER PRIMARY KEY, salt TEXT NOT NULL, password_hash TEXT NOT NULL,
            updated_at REAL NOT NULL)""")
        conn.execute("""CREATE TABLE IF NOT EXISTS visit_logs(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL, username TEXT, full_name TEXT,
            visited_at REAL NOT NULL, start_payload TEXT)""")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_visit_logs_visited_at ON visit_logs(visited_at DESC)")
        conn.execute("""CREATE TABLE IF NOT EXISTS admin_logs(
            id INTEGER PRIMARY KEY AUTOINCREMENT, created REAL NOT NULL,
            level TEXT NOT NULL, message TEXT NOT NULL)""")
        # Stop any unfinished chess/checkers matches from the older version.
        conn.execute("UPDATE matches SET status='removed' WHERE kind IN ('chess','checkers') AND status IN ('active','waiting')")

def log_admin_event(message: str, level: str = "INFO") -> None:
    """Store a concise audit/error entry for the admin journal."""
    try:
        with conn:
            conn.execute("INSERT INTO admin_logs(created, level, message) VALUES(?,?,?)",
                         (time.time(), level.upper(), str(message)[:1000]))
    except Exception:
        pass


class DatabaseErrorLogHandler(logging.Handler):
    def emit(self, record):
        if record.levelno >= logging.ERROR:
            try:
                log_admin_event(self.format(record), record.levelname)
            except Exception:
                pass


def db_user(user):
    with conn:
        conn.execute("""INSERT INTO users(user_id,username,full_name) VALUES(?,?,?)
            ON CONFLICT(user_id) DO UPDATE SET username=excluded.username,
            full_name=excluded.full_name""",
            (user.id, user.username, user.full_name))

def get_user(uid):
    return conn.execute("SELECT * FROM users WHERE user_id=?", (uid,)).fetchone()

def save_game(g):
    with conn:
        conn.execute("""INSERT OR REPLACE INTO matches
            (code,kind,creator,opponent,state,status,created) VALUES(?,?,?,?,?,?,?)""",
            (g["code"], g["kind"], g["players"][0],
             g["players"][1] if len(g["players"]) > 1 else None,
             json.dumps(g, ensure_ascii=False), g["status"], g["created"]))

def load_game(code):
    row = conn.execute("SELECT state FROM matches WHERE code=?", (code,)).fetchone()
    return json.loads(row["state"]) if row else None

def display_name(uid):
    if uid == BOT_ID:
        return "🤖 Робот"
    row = get_user(uid)
    return (row["full_name"] if row and row["full_name"] else
            row["username"] if row and row["username"] else f"Игрок {uid}")

def esc(s):
    import html
    return html.escape(str(s))

def mention(uid):
    return f"<b>{esc(display_name(uid))}</b>"

def kb(rows):
    return InlineKeyboardMarkup([
        [InlineKeyboardButton(t, callback_data=d) for t, d in row]
        for row in rows
    ])

def game_is_enabled(kind: str) -> bool:
    row = conn.execute("SELECT value FROM bot_settings WHERE key=?", (f"game_enabled:{kind}",)).fetchone()
    return row is None or row["value"] != "0"


def available_games():
    return [(kind, name) for kind, name in GAME_NAMES.items() if game_is_enabled(kind)]


def home_kb():
    return kb([
        [("🎮 Играть", "menu")],
        [("🤖 Играть с ботом", "botgames")],
        [("👤 Мой профиль", "profile"), ("🏆 Рейтинг", "top")],
        [("📊 Статистика", "mystats"), ("⚙️ Настройки", "settings")],
        [("📖 Правила и помощь", "help")],
    ])

# -------------------- ПАНЕЛЬ БЫСТРОГО ДОСТУПА (кнопки внизу экрана) --------------------
PANEL_PLAY     = "🎮 Играть"
PANEL_BOT      = "🤖 Играть с ботом"
PANEL_PROFILE  = "👤 Мой профиль"
PANEL_TOP      = "🏆 Рейтинг"
PANEL_STATS    = "📊 Статистика"
PANEL_WALLET   = "🪙 Баланс"
PANEL_SETTINGS = "⚙️ Настройки"
PANEL_HELP     = "📖 Помощь"
PANEL_HOME     = "🏠 Главное меню"
PANEL_ADMIN    = "🛠 Админ-панель"


def main_reply_kb(uid=None):
    """Нижняя клавиатура; админская кнопка показывается только администраторам."""
    rows = [
        [PANEL_PLAY, PANEL_BOT],
        [PANEL_PROFILE, PANEL_TOP],
        [PANEL_STATS, PANEL_WALLET],
        [PANEL_SETTINGS, PANEL_HELP],
        [PANEL_HOME],
    ]
    if uid is not None and is_admin(uid):
        rows.append([PANEL_ADMIN])
    return ReplyKeyboardMarkup(rows, resize_keyboard=True)

def settings_kb(uid):
    row = conn.execute("SELECT notifications_enabled FROM user_preferences WHERE user_id=?", (uid,)).fetchone()
    enabled = bool(row["notifications_enabled"]) if row else True
    return kb([
        [("🔔 Уведомления: " + ("ВКЛ" if enabled else "ВЫКЛ"), "toggle_notifications")],
        [("⬅️ Главное меню", "home")],
    ])

def main_menu_kb():
    rows = []
    items = available_games()
    for i in range(0, len(items), 2):
        rows.append([(items[j][1], f"newgame:{items[j][0]}") for j in range(i, min(i + 2, len(items)))])
    rows.append([("👤 Профиль", "profile"), ("🏆 Рейтинг", "top")])
    rows.append([("⬅️ Главное меню", "home")])
    return kb(rows)

def game_buttons(g):
    kind, d = g["kind"], g["data"]
    if kind == "ttt":
        board = d["board"]
        rows = [[(board[r*3+c] or "·", f"move:{r*3+c}") for c in range(3)] for r in range(3)]
        rows.append([("🏳️ Сдаться", "surrender")])
        return kb(rows)
    if kind == "rps":
        return kb([[("✊ Камень", "pick:0"), ("✌️ Ножницы", "pick:1"), ("✋ Бумага", "pick:2")],
                   [("🏳️ Сдаться", "surrender")]])
    if kind == "coin":
        return kb([[("🦅 Орёл", "pick:0"), ("🌿 Решка", "pick:1")],
                   [("🏳️ Сдаться", "surrender")]])
    if kind == "guess":
        return kb([[("−10", "adjust:-10"), ("−1", "adjust:-1"), ("+1", "adjust:1"), ("+10", "adjust:10")],
                   [("🎯 Проверить число", "guess_check"), ("🏳️ Сдаться", "surrender")]])
    if kind == "hang":
        alphabet = "абвгдеёжзийклмнопрстуфхцчшщъыьэюя"
        used = set(d["used"])
        rows = [[(c.upper(), f"letter:{c}") for c in alphabet[i:i+7] if c not in used]
                for i in range(0, len(alphabet), 7)]
        rows.append([("🏳️ Сдаться", "surrender")])
        return kb(rows)
    if kind == "quiz":
        return kb([[(f"{i+1}. {a}", f"answer:{i}") for i, a in enumerate(d["q"][1])],
                   [("🏳️ Сдаться", "surrender")]])
    if kind == "math":
        return kb([[(str(v), f"answer:{v}") for v in d["options"]],
                   [("🏳️ Сдаться", "surrender")]])
    if kind == "odd":
        return kb([[("Чёт", "pick:0"), ("Нечёт", "pick:1")],
                   [("🏳️ Сдаться", "surrender")]])
    if kind == "cities":
        used = set(d.get("used", []))
        last = d.get("last", "")
        needed = last[-1] if last else ""
        if needed in "ьъы" and len(last) > 1: needed = last[-2]
        choices = sorted(x for x in CITIES if x not in used and (not needed or x.startswith(needed)))
        rows = [[(x.capitalize(), f"say:{x}") for x in choices[i:i+3]] for i in range(0, min(len(choices), 18), 3)]
        rows += [[("✍️ Ввести свой город", "textmode:cities")], [("🏳️ Сдаться", "surrender")]]
        return kb(rows)
    if kind == "chain":
        used = set(d.get("used", []))
        last = d.get("last", "")
        needed = last[-1] if last else ""
        if needed in "ьъы" and len(last) > 1: needed = last[-2]
        choices = sorted(x for x in WORDS if x not in used and (not needed or x.startswith(needed)))
        rows = [[(x.capitalize(), f"say:{x}") for x in choices[i:i+2]] for i in range(0, len(choices), 2)]
        rows += [[("✍️ Ввести своё слово", "textmode:chain")], [("🏳️ Сдаться", "surrender")]]
        return kb(rows)
    if kind == "word":
        alphabet = "абвгдеёжзийклмнопрстуфхцчшщъыьэюя"
        used = set(d.get("used", []))
        rows = [[(c.upper(), f"letter:{c}") for c in alphabet[i:i+7] if c not in used]
                for i in range(0, len(alphabet), 7)]
        rows.append([("🏳️ Сдаться", "surrender")])
        return kb(rows)
    if kind == "truth":
        return kb([[("Правда", "answer:1"), ("Ложь", "answer:0")],
                   [("🏳️ Сдаться", "surrender")]])
    if kind == "character":
        return kb([[(f"{i+1}. {a}", f"character_answer:{i}") for i, a in enumerate(d["options"])],
                   [("💡 Подсказка", "hint"), ("✍️ Написать ответ", "textmode:character")],
                   [("🏳️ Сдаться", "surrender")]])
    if kind == "battleship":
        # Каждый игрок видит статусы только своих выстрелов.
        viewer = g.get("_render_uid", g["players"][0])
        idx = g["players"].index(viewer) if viewer in g["players"] else 0
        shots = set(d.get("shots", [[], []])[idx])
        hits = set(d.get("hits", [[], []])[idx])
        rows = []
        for r in range(4):
            row = []
            for c in range(4):
                cell = f"{chr(65+c)}{r+1}"
                label = "💥" if cell in hits else "❌" if cell in shots else cell
                row.append((label, f"shot:{cell}"))
            rows.append(row)
        rows.append([("🏳️ Сдаться", "surrender")])
        return kb(rows)
    if kind == "durak":
        idx = g["players"].index(g.get("_render_uid", g["players"][0]))
        hand = d["hands"][idx]
        rows = [[(hand[i], f"durak:card:{i}") for i in range(j, min(j+4, len(hand)))]
                for j in range(0, len(hand), 4)]
        if d["phase"] == "defend" and idx == d["defender"]:
            rows.append([("🙅 Взять карты", "durak:take")])
        if d["phase"] == "attack" and idx == d["attacker"] and d["table"]:
            rows.append([("➡️ Завершить атаку", "durak:end")])
        rows.append([("🏳️ Сдаться", "surrender")])
        return kb(rows)
    if kind == "reaction":
        return kb([[("⚡ Я готов!", "reaction_ready")], [("🏳️ Сдаться", "surrender")]])
    if kind == "chess":
        if chess is None:
            return kb([[ ("Установи python-chess", "howto")]])
        board = chess.Board(d["fen"])
        selected = d.get("selected")
        legal_to = set()
        if selected:
            legal_to = {m.to_square for m in board.legal_moves if m.from_square == chess.parse_square(selected)}
        rows = []
        for rank in range(7, -1, -1):
            row = []
            for file in range(8):
                sq = chess.square(file, rank)
                piece = board.piece_at(sq)
                label = piece.unicode_symbol() if piece else "·"
                if selected == chess.square_name(sq): label = "🟨" + label
                elif sq in legal_to: label = "🟢" + label
                row.append((label, f"sq:{chess.square_name(sq)}"))
            rows.append(row)
        rows.append([("🏳️ Сдаться", "surrender")])
        return kb(rows)
    if kind == "checkers":
        board = d["board"]
        selected = d.get("selected")
        moves = checkers_all_moves(board, 0 if g.get("turn") == g["players"][0] else 1)
        legal_to = {m[0] for m in moves.get(selected, [])} if selected is not None else set()
        rows = []
        for r in range(8):
            row = []
            for c in range(8):
                pos = r*8+c
                piece = board[pos]
                label = {"r":"🔴", "b":"⚫", "R":"🔴👑", "B":"⚫👑"}.get(piece, "⬛" if (r+c)%2 else "⬜")
                if selected == pos: label = "🟨" + label
                elif pos in legal_to: label = "🟢"
                row.append((label, f"sq:{pos}"))
            rows.append(row)
        rows.append([("🏳️ Сдаться", "surrender")])
        return kb(rows)
    if kind == "connect4":
        board = d["board"]
        rows = []
        for r in range(6):
            rows.append([(board[r*7+c] or "⚪", f"drop:{c}") for c in range(7)])
        rows.append([(f"⬇️ {c+1}", f"drop:{c}") for c in range(7)])
        rows.append([("🏳️ Сдаться", "surrender")])
        return kb(rows)
    return kb([[("🏳️ Сдаться", "surrender")]])

def checkers_all_moves(board, player):
    """Russian-style draughts moves with flying kings and mandatory captures."""
    own = ("r", "R") if player == 0 else ("b", "B")
    enemy = ("b", "B") if player == 0 else ("r", "R")
    dirs = [(-1,-1),(-1,1),(1,-1),(1,1)]
    captures = {}
    normal = {}
    for pos, piece in enumerate(board):
        if piece not in own: continue
        r, c = divmod(pos, 8)
        is_king = piece.isupper()
        forward = -1 if piece.lower() == "r" else 1
        if is_king:
            for dr, dc in dirs:
                rr, cc = r+dr, c+dc
                while 0 <= rr < 8 and 0 <= cc < 8 and not board[rr*8+cc]:
                    normal.setdefault(pos, []).append((rr*8+cc, []))
                    rr += dr; cc += dc
        else:
            for dc in (-1,1):
                rr, cc = r+forward, c+dc
                if 0 <= rr < 8 and 0 <= cc < 8 and not board[rr*8+cc]:
                    normal.setdefault(pos, []).append((rr*8+cc, []))
        # Captures: men capture in all four directions; kings may fly beyond victim.
        for dr, dc in dirs:
            rr, cc = r+dr, c+dc
            victim = None
            while 0 <= rr < 8 and 0 <= cc < 8:
                at = rr*8+cc
                if board[at] in own: break
                if board[at] in enemy:
                    if victim is not None: break
                    victim = at
                elif victim is not None:
                    captures.setdefault(pos, []).append((at, [victim]))
                    if not is_king: break
                rr += dr; cc += dc
    return captures if captures else normal

def checkers_has_capture(board, player, pos):
    own = ("r", "R") if player == 0 else ("b", "B")
    enemy = ("b", "B") if player == 0 else ("r", "R")
    r,c = divmod(pos,8)
    for dr,dc in [(-1,-1),(-1,1),(1,-1),(1,1)]:
        rr,cc=r+dr,c+dc; victim=False
        while 0<=rr<8 and 0<=cc<8:
            v=board[rr*8+cc]
            if v in own: break
            if v in enemy:
                if victim: break
                victim=True
            elif victim:
                return True
            rr+=dr; cc+=dc
    return False

def connect4_winner(board, pos):
    token = board[pos]
    r,c=divmod(pos,7)
    for dr,dc in [(0,1),(1,0),(1,1),(1,-1)]:
        count=1
        for sign in (-1,1):
            rr,cc=r+dr*sign,c+dc*sign
            while 0<=rr<6 and 0<=cc<7 and board[rr*7+cc]==token:
                count+=1; rr+=dr*sign; cc+=dc*sign
        if count>=4: return True
    return False



def _durak_rank(card):
    return ["6","7","8","9","10","J","Q","K","A"].index(card[:-1])

def _durak_beats(card, attack, trump):
    r1, s1 = card[:-1], card[-1]
    r2, s2 = attack[:-1], attack[-1]
    if s1 == s2:
        return _durak_rank(card) > _durak_rank(attack)
    return s1 == trump and s2 != trump

def _durak_refill(g):
    d = g["data"]
    for idx in (d["attacker"], d["defender"]):
        while len(d["hands"][idx]) < 6 and d["deck"]:
            d["hands"][idx].append(d["deck"].pop(0))

def _durak_check_over(g):
    d = g["data"]
    if d["deck"]:
        return None, False
    empty = [i for i,h in enumerate(d["hands"]) if not h]
    if len(empty) == 2:
        return None, True
    if len(empty) == 1:
        return g["players"][empty[0]], False
    return None, False

def _durak_end_round(g, defended):
    d = g["data"]
    if not defended:
        defender = d["defender"]
        d["hands"][defender].extend([x for pair in d["table"] for x in pair if x])
        d["table"] = []
    else:
        d["table"] = []
        d["attacker"], d["defender"] = d["defender"], d["attacker"]
    _durak_refill(g)
    d["phase"] = "attack"
    g["turn"] = g["players"][d["attacker"]]
    return _durak_check_over(g)

async def _durak_action(context, g, idx, action):
    d = g["data"]
    hand = d["hands"][idx]
    if action == "take":
        if idx != d["defender"] or d["phase"] != "defend":
            return None, False, "Сейчас нельзя брать карты."
        winner, draw = _durak_end_round(g, False)
        return winner, draw, "Защищающийся забрал карты."
    if action == "end":
        if idx != d["attacker"] or d["phase"] != "attack" or not d["table"] or any(not b for _,b in d["table"]):
            return None, False, "Нельзя завершить атаку сейчас."
        winner, draw = _durak_end_round(g, True)
        return winner, draw, "Атака завершена. Роли поменялись."
    try:
        card_index = int(action)
        card = hand[card_index]
    except (ValueError, IndexError):
        return None, False, "Эта карта уже недоступна."
    if d["phase"] == "attack" and idx == d["attacker"]:
        if len(d["table"]) >= min(6, len(d["hands"][d["defender"]]) + len(d["table"])):
            return None, False, "На столе уже достаточно карт."
        ranks = {x[:-1] for pair in d["table"] for x in pair if x}
        if d["table"] and card[:-1] not in ranks:
            return None, False, "Можно подкинуть только карту того же достоинства."
        hand.pop(card_index)
        d["table"].append([card, None])
        d["phase"] = "defend"
        g["turn"] = g["players"][d["defender"]]
        return None, False, f"Атака картой {card}."
    if d["phase"] == "defend" and idx == d["defender"]:
        target = next((i for i, pair in enumerate(d["table"]) if pair[1] is None), None)
        if target is None:
            return None, False, "Нет карты, которую нужно побить."
        if not _durak_beats(card, d["table"][target][0], d["trump"]):
            return None, False, "Эта карта не бьёт атакующую."
        hand.pop(card_index)
        d["table"][target][1] = card
        if all(pair[1] for pair in d["table"]):
            d["phase"] = "attack"
            g["turn"] = g["players"][d["attacker"]]
        else:
            g["turn"] = g["players"][d["defender"]]
        return None, False, f"Карта {card} побила атакующую."
    return None, False, "Сейчас не твой ход."

async def robot_turn(context, g):
    """One automatic move for the built-in opponent."""
    kind, d = g["kind"], g["data"]
    bot_idx = g["players"].index(BOT_ID)
    if kind == "ttt":
        board = d["board"]
        empties = [i for i,x in enumerate(board) if not x]
        def winner_if(mark, pos):
            b = board[:]; b[pos] = mark
            lines = [(0,1,2),(3,4,5),(6,7,8),(0,3,6),(1,4,7),(2,5,8),(0,4,8),(2,4,6)]
            return any(b[a] and b[a] == b[b1] == b[c] for a,b1,c in lines)
        pos = next((i for i in empties if winner_if("⭕",i)), None)
        if pos is None: pos = next((i for i in empties if winner_if("❌",i)), None)
        if pos is None: pos = random.choice(empties) if empties else None
        if pos is not None: board[pos] = "⭕"
        lines = [(0,1,2),(3,4,5),(6,7,8),(0,3,6),(1,4,7),(2,5,8),(0,4,8),(2,4,6)]
        if any(board[a] and board[a] == board[b] == board[c] == "⭕" for a,b,c in lines):
            await finish(context,g,winner=BOT_ID,extra="Робот собрал три в ряд.")
            return
        if all(board):
            await finish(context,g,draw=True,extra="Поле заполнено.")
            return
        g["turn"] = g["players"][0]
    elif kind == "connect4":
        board = d["board"]
        legal = [c for c in range(7) if board[c]]
        legal = [c for c in range(7) if not board[c]]
        if not legal: await finish(context,g,draw=True); return
        # Win immediately if possible; otherwise block a human winning move.
        def test(col, token):
            rr = next((r for r in range(5,-1,-1) if not board[r*7+col]), None)
            if rr is None: return False
            b = board[:]; pos=rr*7+col; b[pos]=token
            return connect4_winner(b,pos)
        col = next((c for c in legal if test(c,"🟡")), None)
        if col is None: col = next((c for c in legal if test(c,"🔴")), None)
        if col is None: col = random.choice(legal)
        row = next(r for r in range(5,-1,-1) if not board[r*7+col])
        pos=row*7+col; board[pos]="🟡"
        if connect4_winner(board,pos):
            await finish(context,g,winner=BOT_ID,extra="Робот собрал четыре фишки.")
            return
        if all(board): await finish(context,g,draw=True); return
        g["turn"] = g["players"][0]
    elif kind == "chess":
        if chess is None:
            await finish(context,g,winner=g["players"][0],extra="Пакет python-chess не установлен.")
            return
        board=chess.Board(d["fen"])
        legal=list(board.legal_moves)
        if not legal: await finish(context,g,draw=True); return
        # Prefer captures and checks; otherwise a legal random move.
        captures=[m for m in legal if board.is_capture(m)]
        checks=[]
        for m in legal:
            b=board.copy(); b.push(m)
            if b.is_check(): checks.append(m)
        move=random.choice(captures or checks or legal)
        board.push(move); d["fen"]=board.fen(); d["selected"]=None
        if board.is_checkmate():
            await finish(context,g,winner=BOT_ID,extra="Мат.")
            return
        if board.is_game_over(claim_draw=True):
            await finish(context,g,draw=True,extra="Ничья по правилам шахмат.")
            return
        g["turn"]=g["players"][0]
    elif kind == "checkers":
        board=d["board"]
        moves=checkers_all_moves(board,bot_idx)
        candidates=[(src,m) for src,arr in moves.items() for m in arr]
        if not candidates:
            await finish(context,g,winner=g["players"][0],extra="У робота нет допустимых ходов.")
            return
        src,(dest,captured)=random.choice(candidates)
        piece=board[src]; board[src]=""; board[dest]=piece
        for cap in captured: board[cap]=""
        rr,_=divmod(dest,8)
        if piece=="r" and rr==0: board[dest]="R"
        if piece=="b" and rr==7: board[dest]="B"
        if not any(x and x.lower()=="r" for x in board) or not checkers_all_moves(board,0):
            await finish(context,g,winner=BOT_ID,extra="Робот выиграл в шашки.")
            return
        g["turn"]=g["players"][0]; d["selected"]=None; d["must_continue"]=None
    elif kind == "battleship":
        shots=d["shots"][bot_idx]
        options=[f"{chr(65+c)}{r+1}" for r in range(4) for c in range(4)]
        options=[x for x in options if x not in shots]
        if not options: await finish(context,g,draw=True); return
        cell=random.choice(options); shots.append(cell)
        target=chr(65+d["ships"][0]%4)+str(d["ships"][0]//4+1)
        if cell==target:
            d["hits"][bot_idx].append(cell)
            await finish(context,g,winner=BOT_ID,extra=f"Робот попал в твой корабль ({cell}).")
            return
        g["turn"]=g["players"][0]
    elif kind == "rps":
        d.setdefault("picks", {})[str(BOT_ID)] = random.randrange(3)
        a, b = [d["picks"][str(p)] for p in g["players"]]
        if a == b:
            await finish(context, g, draw=True, extra="Одинаковые варианты — ничья."); return
        winner = g["players"][0 if (a-b) % 3 == 2 else 1]
        labels = ["камень", "ножницы", "бумага"]
        await finish(context, g, winner=winner, extra=f"Выборы: {labels[a]} — {labels[b]}."); return
    elif kind == "coin":
        d.setdefault("picks", {})[str(BOT_ID)] = random.randrange(2)
        toss = random.randrange(2)
        choices = [d["picks"][str(p)] for p in g["players"]]
        winners = [g["players"][i] for i, choice in enumerate(choices) if choice == toss]
        await finish(context, g, winner=winners[0] if len(winners) == 1 else None,
                     draw=len(winners) != 1, extra="Выпало: " + ("орёл" if toss == 0 else "решка") + ".")
        return
    elif kind == "odd":
        d.setdefault("picks", {})[str(BOT_ID)] = random.randrange(2)
        n = random.randint(1, 6); parity = n % 2
        choices = [d["picks"][str(p)] for p in g["players"]]
        winners = [g["players"][i] for i, choice in enumerate(choices) if choice == parity]
        await finish(context, g, winner=winners[0] if len(winners) == 1 else None,
                     draw=len(winners) != 1, extra=f"Выпало {n} — {'нечёт' if parity else 'чёт'}.")
        return
    elif kind == "quiz":
        qdata = d["q"]
        answer = qdata[2] if random.random() < 0.70 else random.choice([i for i in range(len(qdata[1])) if i != qdata[2]])
        if answer == qdata[2]: d["scores"][bot_idx] += 1
        d["round"] += 1
        if d["round"] >= 5:
            a, b = d["scores"]
            winner = g["players"][0] if a > b else g["players"][1] if b > a else None
            await finish(context, g, winner=winner, draw=winner is None, extra=f"Итог викторины: {a}:{b}.")
            return
        d["q"] = d["questions"][d["round"]]
        g["turn"] = g["players"][0]
    elif kind == "truth":
        answer = bool(d["truth"]) if random.random() < 0.70 else not bool(d["truth"])
        winner = BOT_ID if answer == bool(d["truth"]) else g["players"][0]
        await finish(context, g, winner=winner, extra=("Робот ответил: " + ("Правда" if answer else "Ложь") + ". " + ("Верно!" if winner == BOT_ID else "Робот ошибся.")))
        return
    elif kind == "math":
        answer = d["answer"] if random.random() < 0.65 else random.choice([x for x in d["options"] if x != d["answer"]])
        await finish(context, g, winner=BOT_ID if answer == d["answer"] else g["players"][0],
                     extra=f"Робот выбрал {answer}. Правильный ответ: {d['answer']}.")
        return
    elif kind == "character":
        guessed = random.random() < 0.45
        await finish(context, g, winner=BOT_ID if guessed else g["players"][0],
                     extra=f"Робот {'угадал' if guessed else 'не угадал'}. Ответ: {esc(d['answer'])}.")
        return
    elif kind == "hang":
        alphabet = "аеёиоуыэюястнрвлкмдп"
        available = [c for c in alphabet if c not in d["used"]]
        if available:
            letter = random.choice(available); d["used"].append(letter)
            if letter not in d["word"]: d["errors"] += 1
        if all(c in d["used"] for c in d["word"]):
            await finish(context, g, winner=BOT_ID, extra=f"Робот угадал слово: {d['word']}."); return
        if d["errors"] >= 7:
            await finish(context, g, winner=g["players"][0], extra=f"Робот не угадал. Слово: {d['word']}."); return
        g["turn"] = g["players"][0]
    elif kind == "word":
        d.setdefault("bot_guesses", []).append("попытка")
        if random.random() < 0.12:
            await finish(context, g, winner=BOT_ID, extra=f"Робот угадал слово: {d['word']}."); return
        g["turn"] = g["players"][0]
    elif kind in ("cities", "chain"):
        pool = CITIES if kind == "cities" else WORDS
        used = set(d.get("used", [])); last = d.get("last", "")
        needed = last[-1] if last else ""
        if needed in "ьъы" and len(last) > 1: needed = last[-2]
        choices = [x for x in pool if x not in used and (not needed or x.startswith(needed))]
        if not choices:
            await finish(context, g, winner=g["players"][0], extra="У робота закончились варианты."); return
        answer = random.choice(choices); d.setdefault("used", []).append(answer); d["last"] = answer
        g["turn"] = g["players"][0]
    elif kind == "guess":
        guess = random.randint(1, 100)
        if guess == d["target"]:
            await finish(context, g, winner=BOT_ID, extra=f"Робот угадал число {guess}."); return
        d["hint"] = f"Робот предположил {guess}; {'больше' if guess < d['target'] else 'меньше'}"
        g["turn"] = g["players"][0]
    elif kind == "reaction":
        d["scores"][bot_idx] += random.choice([0, 1])
        d["round"] += 1
        if d["round"] > 5:
            a, b = d["scores"]
            winner = g["players"][0] if a > b else g["players"][1] if b > a else None
            await finish(context, g, winner=winner, draw=winner is None, extra=f"Итог реакции: {a}:{b}."); return
        g["turn"] = g["players"][0]
    elif kind == "durak":
        # A simple but legal card-playing strategy.
        hand=d["hands"][bot_idx]
        if d["phase"] == "attack" and bot_idx == d["attacker"]:
            ranks={x[:-1] for pair in d["table"] for x in pair if x}
            legal=[i for i,c in enumerate(hand) if not d["table"] or c[:-1] in ranks]
            if legal and len(d["table"]) < 6:
                i=min(legal,key=lambda n:_durak_rank(hand[n])); card=hand.pop(i)
                d["table"].append([card,None]); d["phase"]="defend"
                g["turn"]=g["players"][d["defender"]]
            else:
                winner,draw=_durak_end_round(g,True)
                if winner is not None or draw:
                    await finish(context,g,winner=winner,draw=draw,extra="Партия в дурака завершена."); return
        elif d["phase"] == "defend" and bot_idx == d["defender"]:
            target=next((i for i,pair in enumerate(d["table"]) if pair[1] is None),None)
            choices=[i for i,c in enumerate(hand) if target is not None and _durak_beats(c,d["table"][target][0],d["trump"])]
            if choices:
                i=min(choices,key=lambda n:_durak_rank(hand[n])); card=hand.pop(i)
                d["table"][target][1]=card
                if all(pair[1] for pair in d["table"]):
                    d["phase"]="attack"; g["turn"]=g["players"][d["attacker"]]
                else: g["turn"]=g["players"][d["defender"]]
            else:
                winner,draw=_durak_end_round(g,False)
                if winner is not None or draw:
                    await finish(context,g,winner=winner,draw=draw,extra="Партия в дурака завершена."); return
    else:
        return
    save_game(g)

def render(g, uid=None):
    k, d = g["kind"], g["data"]
    p1, p2 = g["players"][0], g["players"][1]
    mode_label = ("🤖 Робот" if g.get("mode") == "bot" else "👥 Соперник")
    stake_label = f"\n🪙 Ставка: {g.get('stake',0)}" if g.get("stake",0) else "\n🤝 Без ставки"
    head = f"🎮 <b>{GAME_NAMES[k]}</b>\n{mention(p1)}  vs  {mention(p2)}{stake_label}\n\n"
    turn = g.get("turn")
    if k == "ttt":
        b = d["board"]
        board = "\n".join(" ".join(b[i:i+3]) for i in (0,3,6))
        return head + f"<code>{board}</code>\n\nХод: {mention(turn)}"
    if k in ("rps", "coin"):
        picks = d.get("picks", {})
        count = len(picks)
        return head + f"Выборы сделаны: {count}/2\nВыберите вариант кнопками. Выбор соперника скрыт."
    if k == "guess":
        return head + f"Число от 1 до 100. Текущая попытка: <b>{d['value']}</b>\nПодсказка: {d.get('hint','Число загадано')}\nХод: {mention(turn)}"
    if k == "hang":
        shown = " ".join(c.upper() if c in d["used"] else "＿" for c in d["word"])
        return head + f"<code>{shown}</code>\nОшибок: {d['errors']}/7\nБуквы: {', '.join(sorted(d['used'])) or '—'}\nУгадывайте по очереди: {mention(turn)}"
    if k == "quiz":
        q = d["q"]
        return head + f"Вопрос {d['round']+1}/5\n<b>{q[0]}</b>\n\nОтвечает: {mention(turn)}"
    if k == "math":
        return head + f"<b>{d['question']}</b>\n\nОтвечает: {mention(turn)}"
    if k == "odd":
        return head + "Выберите чёт или нечёт. После обоих выборов бот бросит кубик."
    if k == "cities":
        last = d.get("last", "")
        return head + f"Выбирайте город кнопкой (или введите свой).\nПоследний город: <b>{esc(last) or 'пока нет'}</b>\nХод: {mention(turn)}"
    if k == "chain":
        return head + f"Выбирайте слово кнопкой (или введите своё).\nПоследнее слово: <b>{esc(d.get('last','—'))}</b>\nХод: {mention(turn)}"
    if k == "word":
        return head + f"Загадано слово из <b>{len(d['word'])}</b> букв.\nКаждый по очереди пишет предполагаемое слово сообщением.\nХод: {mention(turn)}"
    if k == "truth":
        return head + f"<b>{d['statement']}</b>\n\nОтвечает: {mention(turn)}"
    if k == "character":
        return head + f"<b>{d['clue']}</b>\n\nНапишите ответ сообщением. Ход: {mention(turn)}"
    if k == "battleship":
        return head + f"Мини-морской бой 4×4. У каждого игрока по одному скрытому кораблю.\nСтреляйте по клеткам кнопками.\nХод: {mention(turn)}"
    if k == "durak":
        table = "  ".join(a + (" → " + b if b else " → ❔") for a,b in d["table"]) or "пусто"
        idx = g["players"].index(uid) if uid in g["players"] else 0
        return head + f"🃏 <b>Дурак подкидной</b>\nКозырь: {d['trump']}\nКолода: {len(d['deck'])} карт\nНа столе: {table}\nТвои карты: {len(d['hands'][idx])}\nХод: {mention(turn)}"
    if k == "reaction":
        return head + "Нажимайте ⚡ «Я готов!» по очереди. Кто первым нажмёт после старта раунда — получает очко."
    if k == "chess":
        if chess is None: return head + "Для шахмат установи пакет python-chess."
        board = chess.Board(d["fen"])
        side = "белых" if board.turn else "чёрных"
        status = "Шах! " if board.is_check() else ""
        return head + f"<b>Шахматная доска</b>\nХод {side}. {status}Выбери свою фигуру, затем клетку хода."
    if k == "checkers":
        return head + f"<b>Шашки</b>\n🔴 — первый игрок, ⚫ — второй. Выбери шашку, затем клетку назначения. Битьё обязательно; дамки ходят по диагонали.\nХод: {mention(turn)}"
    if k == "connect4":
        return head + f"<b>Четыре в ряд</b>\n🔴 — первый игрок, 🟡 — второй. Нажми номер столбца. Побеждает тот, кто соберёт четыре фишки подряд.\nХод: {mention(turn)}"
    return head

def create_data(kind):
    if kind == "ttt":
        return {"board": [""]*9}
    if kind in ("rps", "coin", "odd"):
        return {"picks": {}}
    if kind == "guess":
        return {"target": random.randint(1,100), "value": 50, "hint": "Число загадано"}
    if kind == "hang":
        return {"word": random.choice(WORDS), "used": [], "errors": 0}
    if kind == "quiz":
        qs = random.sample(QUIZ, 5)
        return {"questions": qs, "q": qs[0], "round": 0, "scores": [0,0]}
    if kind == "math":
        a, b = random.randint(2,15), random.randint(2,12)
        op = random.choice(["+", "−", "×"])
        answer = a+b if op=="+" else a-b if op=="−" else a*b
        opts = {answer}
        while len(opts) < 3:
            opts.add(answer + random.choice([-10,-5,-2,-1,1,2,5,10]))
        return {"question": f"{a} {op} {b} = ?", "answer": answer,
                "options": random.sample(list(opts),3)}
    if kind == "cities":
        return {"last": "", "used": []}
    if kind == "chain":
        return {"last": "", "used": []}
    if kind == "word":
        return {"word": random.choice(WORDS), "used": []}
    if kind == "truth":
        s, ans = random.choice(TRUTH)
        return {"statement": s, "truth": ans}
    if kind == "character":
        clue, answer = random.choice(CHARACTERS)
        pool = [x[1] for x in CHARACTERS if x[1] != answer]
        options = random.sample(pool, 3) + [answer]
        random.shuffle(options)
        return {"clue": clue, "answer": answer, "hint": answer[0] + "…", "options": options}
    if kind == "battleship":
        ships = [random.randrange(16), random.randrange(16)]
        while ships[1] == ships[0]:
            ships[1] = random.randrange(16)
        return {"ships": ships, "shots": [[],[]], "hits": [[],[]]}
    if kind == "reaction":
        return {"scores": [0,0], "round": 1}
    if kind == "chess":
        if chess is None: raise RuntimeError("Для шахмат нужен пакет python-chess. Установи: pip install python-chess")
        return {"fen": chess.Board().fen(), "selected": None}
    if kind == "checkers":
        board = [""]*64
        for r in range(3):
            for c in range(8):
                if (r+c)%2: board[r*8+c] = "b"
        for r in range(5,8):
            for c in range(8):
                if (r+c)%2: board[r*8+c] = "r"
        return {"board": board, "selected": None, "must_continue": None}
    if kind == "connect4":
        return {"board": [""]*42}
    if kind == "durak":
        suits = ["♠", "♥", "♦", "♣"]
        ranks = ["6", "7", "8", "9", "10", "J", "Q", "K", "A"]
        deck = [r+s for s in suits for r in ranks]
        random.shuffle(deck)
        hands = [deck[:6], deck[6:12]]
        deck = deck[12:]
        trump = deck[-1] if deck else random.choice(hands[0] + hands[1])
        return {"hands": hands, "deck": deck, "trump": trump[-1],
                "table": [], "attacker": 0, "defender": 1,
                "phase": "attack", "limit": 6}
    return {}

def start_turn(g, idx=0):
    g["turn"] = g["players"][idx]

async def send_to_players(context, g, text_override=None):
    """Send/update one game status message in each player's private bot chat."""
    g.setdefault("messages", {})
    for uid in g["players"]:
        if uid == BOT_ID:
            continue
        text = text_override or render(g, uid)
        g["_render_uid"] = uid
        if g["status"] == "active":
            markup = game_buttons(g)
        else:
            markup = kb([[ ("🔄 Реванш", f"replay:{g['code']}") ],
                         [("🎮 Новая игра", "menu")], [("🏠 Главное меню", "home")]])
            if g.get("result_text"):
                text += "\n\n" + g["result_text"]
        g.pop("_render_uid", None)
        mid = g["messages"].get(str(uid))
        try:
            if mid:
                await context.bot.edit_message_text(
                    chat_id=uid, message_id=mid, text=text,
                    parse_mode=ParseMode.HTML, reply_markup=markup)
            else:
                msg = await context.bot.send_message(
                    chat_id=uid, text=text, parse_mode=ParseMode.HTML,
                    reply_markup=markup)
                g["messages"][str(uid)] = msg.message_id
        except Exception as e:
            log.warning("Cannot update user %s: %s", uid, e)
            try:
                msg = await context.bot.send_message(
                    chat_id=uid, text=text, parse_mode=ParseMode.HTML,
                    reply_markup=markup)
                g["messages"][str(uid)] = msg.message_id
            except Exception:
                pass
    save_game(g)
    if (g.get("status") == "active" and g.get("mode") == "bot"
            and g.get("turn") == BOT_ID and not g.get("_bot_busy")):
        g["_bot_busy"] = True
        try:
            await robot_turn(context, g)
        finally:
            g.pop("_bot_busy", None)
        if g.get("status") == "active":
            await send_to_players(context, g)

async def notify_both(context, g, text):
    for uid in g["players"]:
        if uid == BOT_ID:
            continue
        try:
            await context.bot.send_message(uid, text, parse_mode=ParseMode.HTML)
        except Exception:
            pass

async def finish(context, g, winner=None, draw=False, extra=""):
    g["status"] = "finished"
    p1, p2 = g["players"]
    humans = [p for p in (p1,p2) if p != BOT_ID]
    with conn:
        for uid in humans:
            conn.execute("UPDATE users SET games=games+1 WHERE user_id=?", (uid,))
        if draw:
            for uid in humans:
                conn.execute("UPDATE users SET draws=draws+1 WHERE user_id=?", (uid,))
        else:
            loser = p2 if winner == p1 else p1
            if winner != BOT_ID:
                conn.execute("UPDATE users SET wins=wins+1 WHERE user_id=?", (winner,))
            if loser != BOT_ID:
                conn.execute("UPDATE users SET losses=losses+1 WHERE user_id=?", (loser,))
        stake = int(g.get("stake", 0))
        if stake and g.get("stake_paid"):
            if draw:
                for uid in humans:
                    conn.execute("UPDATE users SET coins=coins+? WHERE user_id=?", (stake, uid))
            elif winner != BOT_ID:
                # The winner receives the full pot (two stakes in human matches;
                # twice the player's stake in a match against the house robot).
                conn.execute("UPDATE users SET coins=coins+? WHERE user_id=?", (stake*2, winner))
            g["stake_paid"] = False
    if draw:
        result = "🤝 <b>Ничья!</b>"
    else:
        result = f"🏆 Победитель: {mention(winner)}"
    g["result"] = result
    g["result_text"] = result + ("\n" + extra if extra else "")
    save_game(g)
    # Result and replay controls are placed into the existing game message.
    await send_to_players(context, g)

async def menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.effective_message.reply_text(
        "🎮 <b>Выбери игру</b>\nСоздам ссылку, которую можно отправить другу.",
        parse_mode=ParseMode.HTML, reply_markup=main_menu_kb())

async def profile(update: Update, context: ContextTypes.DEFAULT_TYPE):
    u = get_user(update.effective_user.id)
    if not u:
        await update.effective_message.reply_text("Сначала нажми /start.")
        return
    total = u["games"]
    rate = round(100*u["wins"]/total) if total else 0
    await update.effective_message.reply_text(
        f"👤 <b>{esc(u['full_name'] or 'Игрок')}</b>\n"
        f"🏆 Победы: {u['wins']}\n"
        f"💔 Поражения: {u['losses']}\n"
        f"🤝 Ничьи: {u['draws']}\n"
        f"🎮 Матчи: {total}\n"
        f"📈 Процент побед: {rate}%\n"
        f"🪙 Баланс: {u['coins']} монет",
        parse_mode=ParseMode.HTML,
        reply_markup=kb([[ ("⬅️ Главное меню", "home") ]]))

async def mystats(update: Update, context: ContextTypes.DEFAULT_TYPE):
    u = get_user(update.effective_user.id)
    if not u:
        await update.effective_message.reply_text("Сначала нажми /start.")
        return
    active = conn.execute("SELECT COUNT(*) AS n FROM matches WHERE status='active' AND (creator=? OR opponent=?)", (update.effective_user.id, update.effective_user.id)).fetchone()["n"]
    await update.effective_message.reply_text(
        "📊 <b>Твоя статистика</b>\n\n"
        f"🎮 Всего матчей: {u['games']}\n🏆 Побед: {u['wins']}\n"
        f"💔 Поражений: {u['losses']}\n🤝 Ничьих: {u['draws']}\n"
        f"⚔️ Активных партий: {active}\n🪙 Монет: {u['coins']}",
        parse_mode=ParseMode.HTML,
        reply_markup=kb([[ ("⬅️ Главное меню", "home") ]])
    )

async def wallet(update: Update, context: ContextTypes.DEFAULT_TYPE):
    row = get_user(update.effective_user.id)
    await update.effective_message.reply_text(f"🪙 Твой баланс: {row['coins']} монет.")

async def top(update: Update, context: ContextTypes.DEFAULT_TYPE):
    rows = conn.execute(
        "SELECT * FROM users WHERE games>0 ORDER BY wins DESC, games DESC LIMIT 10"
    ).fetchall()
    if not rows:
        await update.effective_message.reply_text("Пока нет завершённых матчей.",
            reply_markup=kb([[ ("⬅️ Главное меню", "home") ]]))
        return
    lines = ["🏆 <b>Таблица лидеров</b>\n"]
    for i, r in enumerate(rows,1):
        lines.append(f"{i}. {esc(r['full_name'] or r['username'] or r['user_id'])} — "
                     f"🏆 {r['wins']} | 💔 {r['losses']} | 🤝 {r['draws']}")
    await update.effective_message.reply_text("\n".join(lines), parse_mode=ParseMode.HTML,
        reply_markup=kb([[ ("⬅️ Главное меню", "home") ]]))

def log_bot_visit(user, start_payload: str = "") -> None:
    """Record each /start launch, including launches through game invite links."""
    with conn:
        conn.execute(
            "INSERT INTO visit_logs(user_id, username, full_name, visited_at, start_payload) VALUES(?,?,?,?,?)",
            (user.id, user.username, user.full_name, time.time(), (start_payload or "")[:128])
        )


WELCOME_TEXT = (
    "Привет! 👋\n\nЭто игровой клуб для дуэлей 1 на 1.\n\n"
    "Нажми «Играть», выбери режим и отправь другу ссылку-приглашение.\n\n"
    "Каждый игрок делает ходы в личном чате с ботом."
)

async def send_welcome(message, with_panel: bool = True):
    """Приветствие + inline-меню; при необходимости включает панель внизу экрана."""
    await message.reply_text(WELCOME_TEXT, reply_markup=home_kb())
    if with_panel:
        await message.reply_text(
            "⌨️ Панель быстрого доступа включена — кнопки внизу экрана.\n"
            "Скрыть или открыть её можно значком рядом со скрепкой.",
            reply_markup=main_reply_kb(message.from_user.id))

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    db_user(update.effective_user)
    payload = context.args[0] if context.args else ""
    log_bot_visit(update.effective_user, payload)
    row = get_user(update.effective_user.id)
    if row and row["is_banned"]:
        await update.message.reply_text("⛔ Доступ к игровому боту ограничен администрацией.")
        return
    if context.args and context.args[0].startswith("join_"):
        code = context.args[0][5:]
        await join_game(update, context, code)
        return
    await send_welcome(update.message)

# ---- Разделы, которые открываются и из inline-кнопок, и из панели ----
async def show_botgames(update: Update, context: ContextTypes.DEFAULT_TYPE):
    rows = []
    items = available_games()
    for i in range(0, len(items), 2):
        rows.append([(items[j][1], f"newbot:{items[j][0]}") for j in range(i, min(i + 2, len(items)))])
    rows.append([("⬅️ Главное меню", "home")])
    await update.effective_message.reply_text(
        "🤖 <b>Выбери игру против робота</b>", parse_mode=ParseMode.HTML, reply_markup=kb(rows))

async def show_settings(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    row = conn.execute("SELECT notifications_enabled FROM user_preferences WHERE user_id=?", (uid,)).fetchone()
    enabled = bool(row["notifications_enabled"]) if row else True
    await update.effective_message.reply_text(
        "⚙️ <b>Настройки</b>\n\nУведомления о запросах на реванш: " + ("включены" if enabled else "выключены"),
        parse_mode=ParseMode.HTML, reply_markup=settings_kb(uid))

async def show_help(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.effective_message.reply_text(
        "📖 <b>Правила и помощь</b>\n\nВыбери «Играть», чтобы пригласить друга, или «Играть с ботом», чтобы сыграть с компьютером.\nРезультаты партий учитываются в профиле и рейтинге.\nДля возврата используй кнопку «Главное меню».",
        parse_mode=ParseMode.HTML, reply_markup=kb([[ ("⬅️ Главное меню", "home") ]]))

async def show_home(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.effective_message.reply_text("Главное меню:", reply_markup=home_kb())

async def panel_home(update: Update, context: ContextTypes.DEFAULT_TYPE):
    # То же, что /start, но без записи в журнал посещений и без повторной отправки панели.
    await send_welcome(update.effective_message, with_panel=False)

PANEL_ACTIONS = {
    PANEL_PLAY: menu,
    PANEL_BOT: show_botgames,
    PANEL_PROFILE: profile,
    PANEL_TOP: top,
    PANEL_STATS: mystats,
    PANEL_WALLET: wallet,
    PANEL_SETTINGS: show_settings,
    PANEL_HELP: show_help,
    PANEL_HOME: panel_home,
    PANEL_ADMIN: admin_command,
}

async def panel_button(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Нажатия на кнопки панели внизу экрана."""
    msg, user = update.effective_message, update.effective_user
    if not msg or not user or not msg.text:
        return
    db_user(user)
    row = get_user(user.id)
    if row and row["is_banned"] and not is_admin(user.id):
        await msg.reply_text("⛔ Доступ к игровому боту ограничен администрацией.")
        return
    # Кнопка панели отменяет незавершённый ввод в админ-панели (пароль, ID и т.п.).
    if msg.text == PANEL_ADMIN:
        if not is_admin(user.id):
            await msg.reply_text("⛔ Нет доступа.")
            return
        context.user_data.pop("admin_step", None)
        await admin_command(update, context)
        return
    context.user_data.pop("admin_step", None)
    action = PANEL_ACTIONS.get(msg.text)
    if action:
        await action(update, context)

async def create_selected_game(update, context, kind, opponent_mode="friend", stake=0):
    uid = update.effective_user.id
    db_user(update.effective_user)
    if get_user(uid)["is_banned"]:
        await update.effective_message.reply_text("⛔ Твой доступ к играм ограничен.")
        return
    if kind not in GAME_NAMES or not game_is_enabled(kind):
        await update.effective_message.reply_text("Эта игра сейчас отключена администратором.")
        return
    user_row = get_user(uid)
    if stake and user_row["coins"] < stake:
        await update.effective_message.reply_text(
            f"Недостаточно монет. Баланс: {user_row['coins']} 🪙")
        return
    try:
        game_data = create_data(kind)
    except RuntimeError as e:
        await update.effective_message.reply_text(str(e))
        return
    code = uuid.uuid4().hex[:10]
    if opponent_mode == "bot":
        if stake:
            with conn:
                conn.execute("UPDATE users SET coins=coins-? WHERE user_id=?", (stake, uid))
        g = {
            "code": code, "kind": kind, "players": [uid, BOT_ID], "status": "active",
            "created": time.time(), "data": game_data, "messages": {},
            "rematch_votes": [], "mode": "bot", "stake": stake,
            "stake_paid": bool(stake),
        }
        start_turn(g, 0)
        save_game(g)
        await update.effective_message.reply_text(
            f"🤖 Начинаем игру против робота!\n"
            f"{'Ставка: '+str(stake)+' 🪙' if stake else 'Дружеская партия без ставки.'}")
        await send_to_players(context, g)
        return
    g = {
        "code": code, "kind": kind, "players": [uid], "status": "waiting",
        "created": time.time(), "data": game_data, "messages": {},
        "rematch_votes": [], "mode": "friend", "stake": stake,
        "stake_paid": False,
    }
    save_game(g)
    link = f"https://t.me/{BOT_USERNAME}?start=join_{code}"
    await update.effective_message.reply_text(
        f"✅ <b>Приглашение создано!</b>\n\nИгра: {GAME_NAMES[kind]}\n"
        f"Режим: {'дружеский' if not stake else f'ставка {stake} 🪙 с каждого'}\n"
        f"Отправь другу эту ссылку:\n{link}\n\n"
        "Когда друг откроет ссылку и нажмёт Start, игра начнётся.",
        parse_mode=ParseMode.HTML,
        reply_markup=kb([[("📤 Поделиться приглашением", f"share:{code}")]])
    )

async def create_game_kind(update: Update, context: ContextTypes.DEFAULT_TYPE, kind: str):
    # Legacy command path: create a friendly invite.
    await create_selected_game(update, context, kind, "friend", 0)

async def create_game(update: Update, context: ContextTypes.DEFAULT_TYPE):
    # Supports /play ttt and direct commands such as /ttt.
    if context.args:
        kind = context.args[0].lower()
    else:
        command = (update.effective_message.text or "").split()[0]
        kind = command.split("@")[0].lstrip("/").lower()
    await create_game_kind(update, context, kind)

async def join_game(update, context, code):
    uid = update.effective_user.id
    db_user(update.effective_user)
    g = load_game(code)
    if not g:
        await update.message.reply_text("❌ Приглашение не найдено или устарело.")
        return
    if not game_is_enabled(g.get("kind", "")):
        await update.message.reply_text("⛔ Эта игра временно отключена администратором.")
        return
    if uid in g["players"]:
        await update.message.reply_text("Это твоё приглашение. Отправь ссылку другу.")
        return
    if g["status"] != "waiting":
        await update.message.reply_text("Эта игра уже началась или завершена.")
        return
    if time.time() - g["created"] > 86400:
        await update.message.reply_text("Срок действия приглашения истёк. Создай новое.")
        return
    stake = int(g.get("stake", 0))
    creator_row = get_user(g["players"][0])
    joining_row = get_user(uid)
    if stake and (creator_row["coins"] < stake or joining_row["coins"] < stake):
        await update.message.reply_text(
            "Одному из игроков не хватает монет для ставки. Создайте дружескую партию или выберите меньшую ставку.")
        return
    if stake:
        with conn:
            conn.execute("UPDATE users SET coins=coins-? WHERE user_id IN (?,?)",
                         (stake, g["players"][0], uid))
        g["stake_paid"] = True
    g["players"].append(uid)
    g["status"] = "active"
    start_turn(g, 0)
    save_game(g)
    await update.message.reply_text("🎉 Ты присоединился к игре! Играем здесь, в личном чате с ботом.",
                                    reply_markup=main_reply_kb(update.effective_user.id))
    await send_to_players(context, g)

async def game_command(update, context):
    await create_game(update, context)

def find_active_game(uid, message_id=None):
    rows = conn.execute("SELECT state FROM matches WHERE status='active' ORDER BY created DESC").fetchall()
    fallback = None
    for row in rows:
        candidate = json.loads(row["state"])
        if uid not in candidate.get("players", []): continue
        if message_id and str(candidate.get("messages", {}).get(str(uid))) == str(message_id):
            return candidate
        if fallback is None: fallback = candidate
    return fallback

# -------------------- ADMIN PANEL --------------------
ADMIN_ID = int(os.getenv("ADMIN_ID", "8593208449"))

def _admin_hash(password: str, salt: bytes | None = None):
    import hashlib, secrets
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 310000)
    return salt.hex(), digest.hex()

def _admin_password_ok(uid: int, password: str) -> bool:
    import hmac
    row = conn.execute(
        "SELECT salt, password_hash FROM admin_credentials WHERE user_id=?",
        (int(uid),)
    ).fetchone()
    if row:
        _, digest = _admin_hash(password, bytes.fromhex(row["salt"]))
        return hmac.compare_digest(digest, row["password_hash"])

    # Совместимость со старой версией: сохраняем прежний пароль главного админа.
    if int(uid) == ADMIN_ID:
        salt_row = conn.execute("SELECT value FROM bot_settings WHERE key='admin_salt'").fetchone()
        hash_row = conn.execute("SELECT value FROM bot_settings WHERE key='admin_hash'").fetchone()
        if salt_row and hash_row:
            _, digest = _admin_hash(password, bytes.fromhex(salt_row["value"]))
            return hmac.compare_digest(digest, hash_row["value"])
    return False

def _admin_set_password(uid: int, password: str) -> None:
    salt, digest = _admin_hash(password)
    with conn:
        conn.execute(
            "INSERT OR REPLACE INTO admin_credentials(user_id,salt,password_hash,updated_at) VALUES(?,?,?,?)",
            (int(uid), salt, digest, time.time())
        )

def is_admin(uid: int) -> bool:
    if int(uid) == ADMIN_ID:
        return True
    return conn.execute("SELECT 1 FROM admin_users WHERE user_id=?", (int(uid),)).fetchone() is not None


def _admin_kb(uid: int):
    rows = [[("📊 Статистика", "admin:stats"), ("🏆 Лидеры", "admin:top")],
            [("🔎 Найти игрока", "admin:find")],
            [("💾 Создать резервную копию", "admin:backup")],
            [("📥 Журнал посещений", "admin:visits")],
            [("📢 Рассылка", "admin:broadcast")],
            [("🎮 Управление играми", "admin:games")],
            [("📝 Журнал действий и ошибок", "admin:logs")],
            [("🔐 Сменить свой пароль", "admin:password")]]
    if int(uid) == ADMIN_ID:
        rows.append([("👥 Управление администраторами", "admin:admins")])
    return kb(rows)


def _admin_list_kb():
    rows = []
    admins = conn.execute("SELECT user_id FROM admin_users ORDER BY added_at").fetchall()
    for row in admins:
        admin_id = int(row["user_id"])
        rows.append([(f"➖ Удалить {admin_id}", f"admin:remove:{admin_id}")])
    rows.append([("➕ Добавить администратора", "admin:add")])
    rows.append([("⬅️ В админ-панель", "admin:home")])
    return kb(rows)

def _admin_player_kb(uid: int, banned: bool):
    return kb([[ ("➕ Добавить монеты", f"admin:coins:add:{uid}"), ("➖ Снять монеты", f"admin:coins:sub:{uid}") ],
               [("📝 Установить баланс", f"admin:coins:set:{uid}")],
               [("🔓 Разблокировать" if banned else "🚫 Заблокировать", f"admin:ban:{uid}:{0 if banned else 1}")],
               [("⬅️ В админ-панель", "admin:home")]])

async def admin_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    if not is_admin(uid):
        await update.effective_message.reply_text("⛔ Нет доступа."); return
    own_password = conn.execute(
        "SELECT 1 FROM admin_credentials WHERE user_id=?", (uid,)
    ).fetchone()
    legacy_password = conn.execute(
        "SELECT 1 FROM bot_settings WHERE key='admin_salt'"
    ).fetchone() if uid == ADMIN_ID else None
    if not own_password and not legacy_password:
        context.user_data["admin_step"] = "set_password"
        await update.effective_message.reply_text(
            "Первый вход. Придумай личный пароль администратора (не менее 10 символов) и отправь его сообщением. Пароль будет сохранён отдельно только для твоего Telegram ID."
        )
    else:
        context.user_data["admin_step"] = "login"
        await update.effective_message.reply_text("Введи свой личный пароль администратора.")

async def _admin_text(update, context, text):
    uid = update.effective_user.id
    step = context.user_data.get("admin_step")
    if not is_admin(uid) or not step: return False
    # Удаляем сообщение с паролем через Bot API до дальнейшей обработки.
    # Не скрываем ошибку молча: если Telegram не дал удалить сообщение,
    # записываем причину в журнал без самого пароля.
    try:
        await context.bot.delete_message(
            chat_id=update.effective_chat.id,
            message_id=update.effective_message.message_id,
        )
    except Exception as exc:
        log.warning(
            "Не удалось удалить сообщение с данными админ-панели (user_id=%s): %s",
            uid, exc,
        )
    if step == "set_password":
        if len(text) < 10:
            await context.bot.send_message(uid, "Пароль слишком короткий. Нужно минимум 10 символов."); return True
        _admin_set_password(uid, text)
        log_admin_event(f"Администратор {uid} установил пароль")
        context.user_data.pop("admin_step", None); context.user_data["admin_ok"] = True
        await context.bot.send_message(uid, "✅ Твой личный пароль сохранён. Админ-панель открыта.", reply_markup=_admin_kb(uid)); return True
    if step == "login":
        if _admin_password_ok(uid, text):
            # При первом входе главного администратора переносим старый пароль в новую персональную систему.
            if not conn.execute("SELECT 1 FROM admin_credentials WHERE user_id=?", (uid,)).fetchone():
                _admin_set_password(uid, text)
            context.user_data.pop("admin_step", None); context.user_data["admin_ok"] = True
            await context.bot.send_message(uid, "✅ Доступ подтверждён.", reply_markup=_admin_kb(uid))
        else:
            await context.bot.send_message(uid, "❌ Неверный пароль. Повтори команду /admin.")
            context.user_data.pop("admin_step", None)
        return True
    if step == "add_admin":
        context.user_data.pop("admin_step", None)
        if uid != ADMIN_ID:
            await context.bot.send_message(uid, "⛔ Добавлять администраторов может только главный администратор.")
            return True
        raw_id = text.strip()
        if not raw_id.isdigit():
            await context.bot.send_message(uid, "❌ Отправь числовой Telegram ID.", reply_markup=_admin_kb(uid)); return True
        target = int(raw_id)
        if target == ADMIN_ID:
            await context.bot.send_message(uid, "Главный администратор уже имеет постоянные права.", reply_markup=_admin_kb(uid)); return True
        if is_admin(target):
            await context.bot.send_message(uid, "Этот пользователь уже администратор.", reply_markup=_admin_kb(uid)); return True
        with conn:
            conn.execute("INSERT INTO admin_users(user_id, added_by, added_at) VALUES(?,?,?)",
                         (target, uid, time.time()))
        await context.bot.send_message(uid, f"✅ Администратор {target} добавлен.", reply_markup=_admin_kb(uid))
        return True
    if step == "find_player":
        context.user_data.pop("admin_step", None)
        q = text.strip().lstrip("@")
        if q.isdigit(): row = get_user(int(q))
        else: row = conn.execute("SELECT * FROM users WHERE lower(username)=lower(?) LIMIT 1", (q,)).fetchone()
        if not row:
            await context.bot.send_message(uid, "Игрок не найден. Он должен хотя бы раз запустить бота.", reply_markup=_admin_kb(uid)); return True
        context.user_data["admin_target"] = int(row["user_id"])
        await context.bot.send_message(uid, _admin_player_text(row), parse_mode=ParseMode.HTML, reply_markup=_admin_player_kb(row["user_id"], bool(row["is_banned"])))
        return True
    if step == "broadcast":
        context.user_data.pop("admin_step", None)
        if not text.strip():
            await context.bot.send_message(uid, "Пустое сообщение не отправлено.", reply_markup=_admin_kb(uid)); return True
        targets = conn.execute("SELECT user_id FROM users WHERE COALESCE(is_banned,0)=0 ORDER BY user_id").fetchall()
        sent = failed = 0
        await context.bot.send_message(uid, f"📢 Начинаю рассылку для {len(targets)} пользователей…")
        for row in targets:
            target = int(row["user_id"])
            if target == uid:
                continue
            try:
                await context.bot.send_message(target, "📢 <b>Сообщение от администрации</b>\n\n" + esc(text), parse_mode=ParseMode.HTML)
                sent += 1
            except Exception as exc:
                failed += 1
                log.warning("Broadcast failed for user %s: %s", target, exc)
            await asyncio.sleep(0.04)
        log_admin_event(f"Рассылка от {uid}: успешно {sent}, ошибок {failed}")
        await context.bot.send_message(uid, f"✅ Рассылка завершена.\nОтправлено: {sent}\nНе доставлено: {failed}", reply_markup=_admin_kb(uid)); return True
    if step.startswith("coins:"):
        _, action, target = step.split(":")
        context.user_data.pop("admin_step", None)
        try: amount = int(text.strip())
        except ValueError:
            await context.bot.send_message(uid, "Нужно отправить целое число."); return True
        if amount < 0 or amount > 1_000_000_000:
            await context.bot.send_message(uid, "Число должно быть от 0 до 1 000 000 000."); return True
        row = get_user(int(target))
        if not row:
            await context.bot.send_message(uid, "Игрок не найден.", reply_markup=_admin_kb(uid)); return True
        new = amount if action == "set" else row["coins"] + amount if action == "add" else row["coins"] - amount
        if new < 0:
            await context.bot.send_message(uid, f"Недостаточно монет. Сейчас: {row['coins']}."); return True
        with conn: conn.execute("UPDATE users SET coins=? WHERE user_id=?", (new, int(target)))
        row = get_user(int(target))
        await context.bot.send_message(uid, "✅ Баланс обновлён.\n" + _admin_player_text(row), parse_mode=ParseMode.HTML, reply_markup=_admin_player_kb(row["user_id"], bool(row["is_banned"])))
        return True
    return False

def _admin_player_text(row):
    name = esc(row["full_name"] or row["username"] or row["user_id"])
    return (f"👤 <b>{name}</b>\nID: <code>{row['user_id']}</code>\n"
            f"Монеты: <b>{row['coins']}</b>\nМатчи: {row['games']} | Победы: {row['wins']} | Поражения: {row['losses']} | Ничьи: {row['draws']}\n"
            f"Статус: {'🚫 Заблокирован' if row['is_banned'] else '✅ Активен'}")

async def text_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message or not update.message.text:
        return
    uid = update.effective_user.id
    db_user(update.effective_user)
    text = update.message.text.strip()
    if await _admin_text(update, context, text):
        return
    if get_user(uid) and get_user(uid)["is_banned"]:
        return
    # Find this user's active game.
    g = find_active_game(uid)
    if g and g.get("kind") not in ("cities", "chain", "word", "character"):
        g = None
    if not g:
        return
    if g.get("turn") != uid:
        await update.message.reply_text("Сейчас ход соперника.")
        return
    k, d = g["kind"], g["data"]
    value = re.sub(r"[^а-яё]", "", text.lower())
    if k in ("cities","chain"):
        if len(value) < 2:
            await update.message.reply_text("Напиши слово минимум из двух букв.")
            return
        if value in d["used"]:
            await update.message.reply_text("Это слово уже использовали.")
            return
        if k == "cities" and value not in CITIES:
            await update.message.reply_text("Не распознал этот город. Попробуй известный город.")
            return
        if d["last"]:
            needed = d["last"][-1]
            if needed in "ьъы":
                needed = d["last"][-2]
            if value[0] != needed:
                await update.message.reply_text(f"Слово должно начинаться на «{needed.upper()}».")
                return
        d["used"].append(value)
        d["last"] = value
        g["turn"] = g["players"][1-g["players"].index(uid)]
        save_game(g)
        await send_to_players(context, g)
        return
    if k in ("word","character"):
        answer = d["word"] if k == "word" else d["answer"]
        if value == re.sub(r"[^а-яё]", "", answer.lower()):
            await finish(context, g, winner=uid, extra=f"Ответ: <b>{esc(answer)}</b>")
        else:
            g["turn"] = g["players"][1-g["players"].index(uid)]
            save_game(g)
            await update.message.reply_text("❌ Не угадал. Ход переходит сопернику.")
            await send_to_players(context, g)
        return

async def callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    uid = q.from_user.id
    data = q.data
    if data.startswith("admin:"):
        if not is_admin(uid) or not context.user_data.get("admin_ok"):
            await q.message.reply_text("⛔ Сначала авторизуйся командой /admin."); return
        parts = data.split(":")
        action = parts[1]
        if action == "broadcast":
            context.user_data["admin_step"] = "broadcast"
            await q.message.reply_text("📢 Отправь следующим сообщением текст рассылки. Для отмены нажми «В админ-панель».")
            return
        if action == "games":
            rows = []
            for kind, title in GAME_NAMES.items():
                state = "🟢 ВКЛ" if game_is_enabled(kind) else "🔴 ВЫКЛ"
                rows.append([(f"{state} · {title}", f"admin:game:{kind}")])
            rows.append([("⬅️ В админ-панель", "admin:home")])
            await q.message.reply_text("🎮 <b>Управление играми</b>\nНажми на игру, чтобы переключить её состояние.", parse_mode=ParseMode.HTML, reply_markup=kb(rows))
            return
        if action == "game":
            kind = parts[2] if len(parts) > 2 else ""
            if kind not in GAME_NAMES:
                await q.answer("Неизвестная игра.", show_alert=True); return
            enabled = not game_is_enabled(kind)
            with conn:
                conn.execute("INSERT INTO bot_settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (f"game_enabled:{kind}", "1" if enabled else "0"))
            log_admin_event(f"Администратор {uid} {'включил' if enabled else 'отключил'} игру {kind}")
            rows = []
            for game_id, title in GAME_NAMES.items():
                state = "🟢 ВКЛ" if game_is_enabled(game_id) else "🔴 ВЫКЛ"
                rows.append([(f"{state} · {title}", f"admin:game:{game_id}")])
            rows.append([("⬅️ В админ-панель", "admin:home")])
            await q.message.reply_text(f"{'✅ Игра включена' if enabled else '⛔ Игра отключена'}: {GAME_NAMES[kind]}", reply_markup=kb(rows))
            return
        if action == "logs":
            rows = conn.execute("SELECT created,level,message FROM admin_logs ORDER BY id DESC LIMIT 20").fetchall()
            if not rows:
                body = "Записей пока нет. Ошибки уровня ERROR и действия администраторов будут появляться здесь."
            else:
                body = "\n\n".join(f"[{datetime.fromtimestamp(r['created']).strftime('%d.%m %H:%M:%S')}] {esc(r['level'])}: {esc(r['message'])}" for r in rows)
            await q.message.reply_text("📝 <b>Последние действия и ошибки</b>\n\n" + body, parse_mode=ParseMode.HTML, reply_markup=kb([[ ("🔄 Обновить", "admin:logs") ], [ ("⬅️ В админ-панель", "admin:home") ]]))
            return
        if action == "backup":
            await q.message.reply_text("⏳ Создаю согласованную резервную копию базы данных...")
            try:
                backup_path = await asyncio.to_thread(create_db_backup)
                with open(backup_path, "rb") as backup_file:
                    await context.bot.send_document(
                        chat_id=uid, document=backup_file,
                        filename=os.path.basename(backup_path),
                        caption="✅ Резервная копия базы данных. Сохрани этот файл вне хостинга."
                    )
            except Exception as exc:
                log.exception("Manual database backup failed")
                await context.bot.send_message(uid, f"❌ Не удалось создать резервную копию: {esc(exc)}")
            return
        if action == "visits":
            offset = 0
            if len(parts) > 2:
                try:
                    offset = max(0, int(parts[2]))
                except ValueError:
                    offset = 0
            total = conn.execute("SELECT COUNT(*) AS n FROM visit_logs").fetchone()["n"]
            unique_users = conn.execute("SELECT COUNT(DISTINCT user_id) AS n FROM visit_logs").fetchone()["n"]
            rows = conn.execute(
                "SELECT user_id, username, full_name, visited_at, start_payload "
                "FROM visit_logs ORDER BY visited_at DESC, id DESC LIMIT 10 OFFSET ?",
                (offset,)
            ).fetchall()
            lines = [
                "📥 <b>Журнал посещений</b>",
                f"Всего запусков: <b>{total}</b>",
                f"Уникальных пользователей: <b>{unique_users}</b>",
                "",
            ]
            if not rows:
                lines.append("Записей пока нет.")
            else:
                moscow_tz = timezone(timedelta(hours=3))
                for r in rows:
                    name = esc(r["full_name"] or "Без имени")
                    username = ("@" + esc(r["username"])) if r["username"] else "без username"
                    stamp = datetime.fromtimestamp(float(r["visited_at"]), moscow_tz).strftime("%d.%m.%Y %H:%M:%S")
                    payload = esc(r["start_payload"] or "обычный запуск")
                    lines.append(
                        f"• <b>{name}</b> ({username})\n"
                        f"  ID: <code>{r['user_id']}</code>\n"
                        f"  🕒 {stamp} МСК\n"
                        f"  Источник: {payload}"
                    )
            nav = []
            if offset > 0:
                nav.append(("⬅️ Новее", f"admin:visits:{max(0, offset - 10)}"))
            if offset + 10 < total:
                nav.append(("Старее ➡️", f"admin:visits:{offset + 10}"))
            buttons = [nav] if nav else []
            buttons.append([("⬅️ В админ-панель", "admin:home")])
            await q.message.reply_text(
                "\n".join(lines), parse_mode=ParseMode.HTML, reply_markup=kb(buttons)
            )
            return
        if action == "admins":
            if uid != ADMIN_ID:
                await q.answer("Управлять администраторами может только главный администратор.", show_alert=True); return
            admins = conn.execute("SELECT user_id FROM admin_users ORDER BY added_at").fetchall()
            listing = "\n".join(f"• <code>{r['user_id']}</code>" for r in admins) or "Пока нет дополнительных администраторов."
            await q.message.reply_text("👥 <b>Администраторы</b>\nГлавный: <code>" + str(ADMIN_ID) + "</code>\n" + listing,
                                       parse_mode=ParseMode.HTML, reply_markup=_admin_list_kb()); return
        if action == "add":
            if uid != ADMIN_ID:
                await q.answer("Недостаточно прав.", show_alert=True); return
            context.user_data["admin_step"] = "add_admin"
            await q.message.reply_text("Отправь числовой Telegram ID нового администратора."); return
        if action == "remove":
            if uid != ADMIN_ID:
                await q.answer("Недостаточно прав.", show_alert=True); return
            target = int(parts[2])
            if target == ADMIN_ID:
                await q.answer("Главного администратора удалить нельзя.", show_alert=True); return
            with conn:
                cur = conn.execute("DELETE FROM admin_users WHERE user_id=?", (target,))
                if cur.rowcount:
                    conn.execute("DELETE FROM admin_credentials WHERE user_id=?", (target,))
            msg = f"✅ Администратор {target} удалён." if cur.rowcount else "Этот администратор уже отсутствует."
            admins = conn.execute("SELECT user_id FROM admin_users ORDER BY added_at").fetchall()
            listing = "\n".join(f"• <code>{r['user_id']}</code>" for r in admins) or "Пока нет дополнительных администраторов."
            await q.message.reply_text(msg + "\n\n👥 <b>Администраторы</b>\nГлавный: <code>" + str(ADMIN_ID) + "</code>\n" + listing,
                                       parse_mode=ParseMode.HTML, reply_markup=_admin_list_kb()); return
        if action == "password":
            context.user_data["admin_step"] = "set_password"
            await q.message.reply_text("Отправь новый личный пароль (не менее 10 символов). Он изменится только у твоего аккаунта администратора.")
            return
        if action == "home":
            context.user_data.pop("admin_step", None)
            await q.message.reply_text("🛠 Админ-панель", reply_markup=_admin_kb(uid)); return
        if action == "stats":
            users = conn.execute("SELECT COUNT(*) n FROM users").fetchone()["n"]
            games = conn.execute("SELECT COUNT(*) n FROM matches WHERE status='finished'").fetchone()["n"]
            coins = conn.execute("SELECT COALESCE(SUM(coins),0) n FROM users").fetchone()["n"]
            banned = conn.execute("SELECT COUNT(*) n FROM users WHERE is_banned=1").fetchone()["n"]
            await q.message.reply_text(f"📊 <b>Статистика</b>\nИгроков: {users}\nЗавершённых матчей: {games}\nМонет в системе: {coins}\nЗаблокировано: {banned}", parse_mode=ParseMode.HTML, reply_markup=_admin_kb(uid)); return
        if action == "top":
            rows = conn.execute("SELECT * FROM users ORDER BY wins DESC,games DESC LIMIT 10").fetchall()
            lines = ["🏆 <b>Топ игроков</b>"] + [f"{i}. {esc(r['full_name'] or r['username'] or r['user_id'])} — {r['wins']} побед, {r['coins']} 🪙" for i,r in enumerate(rows,1)]
            await q.message.reply_text("\n".join(lines), parse_mode=ParseMode.HTML, reply_markup=_admin_kb(uid)); return
        if action == "find":
            context.user_data["admin_step"] = "find_player"
            await q.message.reply_text("Отправь Telegram ID или @username игрока."); return
        if action == "coins":
            _, _, mode, target = parts
            context.user_data["admin_step"] = f"coins:{mode}:{target}"
            prompt = {"add":"Сколько монет добавить?", "sub":"Сколько монет снять?", "set":"Какой установить баланс?"}[mode]
            await q.message.reply_text(prompt); return
        if action == "ban":
            target, value = int(parts[2]), int(parts[3])
            log_admin_event(f"Администратор {uid} {'заблокировал' if value else 'разблокировал'} пользователя {target}")
            with conn: conn.execute("UPDATE users SET is_banned=? WHERE user_id=?", (value,target))
            row = get_user(target)
            if row: await q.message.reply_text("✅ Статус изменён.\n"+_admin_player_text(row), parse_mode=ParseMode.HTML, reply_markup=_admin_player_kb(target,bool(value)))
            return
    if not is_admin(uid):
        row = get_user(uid)
        if row and row["is_banned"]:
            await q.answer("Доступ ограничен администрацией.", show_alert=True); return
    if data == "botgames":
        await show_botgames(update, context)
        return
    if data.startswith("newbot:"):
        kind = data.split(":", 1)[1]
        if kind not in GAME_NAMES or not game_is_enabled(kind):
            await q.message.reply_text("Эта игра сейчас отключена администратором."); return
        await q.message.reply_text(
            f"🤖 {GAME_NAMES[kind]}\nВыбери режим партии:",
            reply_markup=kb([[ ("🤝 Без ставки", f"stake:bot:{kind}:0") ],
                             [("🪙 Ставка 10", f"stake:bot:{kind}:10"), ("🪙 Ставка 25", f"stake:bot:{kind}:25")],
                             [("🪙 Ставка 50", f"stake:bot:{kind}:50"), ("🪙 Ставка 100", f"stake:bot:{kind}:100")],
                             [("⬅️ К выбору игр", "botgames")]]))
        return
    if data == "mystats":
        await mystats(update, context)
        return
    if data == "settings":
        await show_settings(update, context)
        return
    if data == "toggle_notifications":
        row = conn.execute("SELECT notifications_enabled FROM user_preferences WHERE user_id=?", (uid,)).fetchone()
        enabled = not (bool(row["notifications_enabled"]) if row else True)
        with conn:
            conn.execute("INSERT INTO user_preferences(user_id, notifications_enabled) VALUES(?,?) ON CONFLICT(user_id) DO UPDATE SET notifications_enabled=excluded.notifications_enabled", (uid, int(enabled)))
        await q.message.reply_text("🔔 Уведомления " + ("включены." if enabled else "выключены."), reply_markup=settings_kb(uid))
        return
    if data == "help":
        await show_help(update, context)
        return
    if data.startswith("newgame:"):
        kind = data.split(":", 1)[1]
        if kind not in GAME_NAMES or not game_is_enabled(kind):
            await q.message.reply_text("Эта игра сейчас отключена администратором.")
            return
        await q.message.reply_text(
            f"🎮 {GAME_NAMES[kind]}\nС кем сыграем?",
            reply_markup=kb([[ ("🤖 С роботом", f"opponent:bot:{kind}"),
                              ("👥 С собеседником", f"opponent:friend:{kind}")],
                             [("⬅️ Назад", "menu")]]))
        return
    if data.startswith("opponent:"):
        _, opponent_mode, kind = data.split(":", 2)
        await q.message.reply_text(
            "Выбери тип партии:",
            reply_markup=kb([[("🤝 Дружеская · без ставки", f"stake:{opponent_mode}:{kind}:0")],
                             [("🪙 Ставка 10", f"stake:{opponent_mode}:{kind}:10"),
                              ("🪙 Ставка 25", f"stake:{opponent_mode}:{kind}:25")],
                             [("🪙 Ставка 50", f"stake:{opponent_mode}:{kind}:50"),
                              ("🪙 Ставка 100", f"stake:{opponent_mode}:{kind}:100")],
                             [("⬅️ Назад", f"newgame:{kind}")]]))
        return
    if data.startswith("stake:"):
        _, opponent_mode, kind, amount = data.split(":", 3)
        await create_selected_game(update, context, kind, opponent_mode, int(amount))
        return
    if data == "menu":
        await q.message.reply_text("🎮 <b>Выбери игру</b>", parse_mode=ParseMode.HTML,
                                   reply_markup=main_menu_kb())
        return
    if data == "home":
        await show_home(update, context)
        return
    if data == "profile":
        await profile(update, context)
        return
    if data == "top":
        await top(update, context)
        return
    if data.startswith("textmode:"):
        mode = data.split(":", 1)[1]
        prompts = {"cities": "Напиши название города сообщением сюда.",
                   "chain": "Напиши слово сообщением сюда.",
                   "character": "Напиши свой вариант ответа сообщением сюда."}
        await q.message.reply_text(prompts.get(mode, "Напиши ответ сообщением сюда."))
        return
    if data.startswith("share:"):
        code = data.split(":",1)[1]
        g = load_game(code)
        if g:
            link = f"https://t.me/{BOT_USERNAME}?start=join_{code}"
            await q.message.reply_text(f"Ссылка-приглашение:\n{link}")
        return
    if data.startswith("replay:"):
        old = load_game(data.split(":",1)[1])
        if not old or uid not in old["players"] or old.get("kind") not in GAME_NAMES:
            await q.message.reply_text("Реванш недоступен: эта игра удалена или недоступна."); return
        votes = old.setdefault("rematch_votes", [])
        if uid not in votes:
            votes.append(uid)
        if old.get("mode") == "bot":
            votes = [uid, BOT_ID]
            old["rematch_votes"] = votes
        if len(votes) < 2:
            save_game(old)
            await q.message.reply_text("🔄 Запрос на реванш отправлен. Ждём второго игрока.")
            other = old["players"][1-old["players"].index(uid)]
            pref = conn.execute("SELECT notifications_enabled FROM user_preferences WHERE user_id=?", (other,)).fetchone()
            if not pref or pref["notifications_enabled"]:
                try:
                    await context.bot.send_message(other, f"{mention(uid)} хочет реванш!",
                        reply_markup=kb([[ ("🔄 Согласиться", f"replay:{old['code']}")]]))
                except Exception:
                    pass
            return
        newcode = uuid.uuid4().hex[:10]
        stake = int(old.get("stake", 0))
        human_players = [p for p in old["players"] if p != BOT_ID]
        if stake and any(get_user(p)["coins"] < stake for p in human_players):
            await q.message.reply_text("Недостаточно монет для реванша. Выбери дружескую партию.")
            return
        if stake:
            with conn:
                for p in human_players:
                    conn.execute("UPDATE users SET coins=coins-? WHERE user_id=?", (stake, p))
        ng = {"code":newcode,"kind":old["kind"],"players":old["players"][:],
              "status":"active","created":time.time(),"data":create_data(old["kind"]),
              "messages":{},"rematch_votes":[],"mode":old.get("mode","friend"),
              "stake":stake,"stake_paid":bool(stake)}
        start_turn(ng,0)
        save_game(ng)
        await send_to_players(context, ng)
        return
    if data == "howto":
        await q.message.reply_text("Делайте ходы сообщениями в этом личном чате с ботом. Ходы синхронизируются с соперником.")
        return
    # Find game by player and message ID; use latest active game involving user.
    g = find_active_game(uid, q.message.message_id if q.message else None)
    if not g:
        await q.message.reply_text("Активная игра не найдена."); return
    if uid not in g["players"]:
        await q.message.reply_text("Ты не участник этой игры."); return
    idx = g["players"].index(uid)
    k, d = g["kind"], g["data"]
    winner = None
    draw = False
    extra = ""
    if data.startswith("durak:") and k == "durak":
        if g.get("turn") != uid:
            await q.message.reply_text("Сейчас ход соперника.")
            return
        action = data.split(":",2)[1:]
        winner, draw, _message = await _durak_action(context, g, idx, action[1] if action[0]=="card" else action[0])
        # В «Дураке» не отправляем отдельные сообщения после каждого действия:
        # актуальное состояние отображается в основном игровом сообщении.
        if winner is not None or draw:
            await finish(context,g,winner=winner,draw=draw,extra="Партия в дурака завершена.")
        else:
            save_game(g)
            await send_to_players(context,g)
        return
    if data == "surrender":
        winner = g["players"][1-g["players"].index(uid)]
        await finish(context, g, winner=winner, extra=f"{mention(uid)} сдался.")
        return
    if data.startswith("say:") and k in ("cities", "chain"):
        value = data.split(":", 1)[1]
        if g.get("turn") != uid:
            await q.message.reply_text("Сейчас ход соперника."); return
        if value in d["used"]:
            await q.message.reply_text("Это слово уже использовали."); return
        if d["last"]:
            needed = d["last"][-1]
            if needed in "ьъы" and len(d["last"]) > 1: needed = d["last"][-2]
            if not value.startswith(needed):
                await q.message.reply_text(f"Нужно слово на «{needed.upper()}»."); return
        d["used"].append(value)
        d["last"] = value
        g["turn"] = g["players"][1-idx]
        await send_to_players(context, g)
        return
    if data.startswith("character_answer:") and k == "character":
        choice = int(data.split(":", 1)[1])
        answer = d["options"][choice]
        if answer == d["answer"]:
            await finish(context, g, winner=uid, extra=f"Правильный ответ: <b>{esc(answer)}</b>")
        else:
            await finish(context, g, winner=g["players"][1-idx],
                         extra=f"Правильный ответ: <b>{esc(d['answer'])}</b>")
        return
    if uid not in g["players"]:
        return
    if k in ("chess", "checkers", "connect4") and g.get("turn") != uid:
        await q.message.reply_text("Сейчас ход соперника."); return
    if data.startswith("sq:") and k == "chess":
        if chess is None:
            await q.message.reply_text("Установи python-chess: pip install python-chess"); return
        board = chess.Board(d["fen"])
        sq_name = data.split(":",1)[1]
        sq = chess.parse_square(sq_name)
        selected = d.get("selected")
        piece = board.piece_at(sq)
        if selected is None or (piece and piece.color == board.turn):
            if piece and piece.color == board.turn:
                d["selected"] = sq_name
            else:
                await q.message.reply_text("Выбери свою фигуру."); return
        else:
            from_sq = chess.parse_square(selected)
            move = chess.Move(from_sq, sq)
            if board.piece_at(from_sq) and board.piece_at(from_sq).piece_type == chess.PAWN and chess.square_rank(sq) in (0,7):
                move.promotion = chess.QUEEN
            if move not in board.legal_moves:
                await q.message.reply_text("Такой ход невозможен."); return
            board.push(move)
            d["fen"] = board.fen(); d["selected"] = None
            if board.is_checkmate():
                winner = g["players"][idx]
            elif board.is_game_over(claim_draw=True):
                draw = True
            else:
                g["turn"] = g["players"][1-idx]
        if winner is not None or draw:
            await finish(context, g, winner=winner, draw=draw, extra="Шахматная партия завершена.")
        else:
            save_game(g); await send_to_players(context, g)
        return
    if data.startswith("sq:") and k == "checkers":
        pos = int(data.split(":",1)[1]); board = d["board"]
        player = idx
        moves = checkers_all_moves(board, player)
        selected = d.get("selected")
        if selected is None or (board[pos] and board[pos].lower() == ("r" if player == 0 else "b")):
            if board[pos] and board[pos].lower() == ("r" if player == 0 else "b"):
                if d.get("must_continue") is not None and pos != d["must_continue"]:
                    await q.message.reply_text("Нужно продолжить взятие этой шашкой."); return
                d["selected"] = pos
            else:
                await q.message.reply_text("Выбери свою шашку."); return
        else:
            options = moves.get(selected, [])
            chosen = next((m for m in options if m[0] == pos), None)
            if not chosen:
                d["selected"] = None
                if board[pos] and board[pos].lower() == ("r" if player == 0 else "b"):
                    d["selected"] = pos
                else:
                    await q.message.reply_text("Недопустимый ход."); return
            else:
                dest, captured = chosen
                piece = board[selected]; board[selected] = ""; board[dest] = piece
                for cap in captured: board[cap] = ""
                rr, _ = divmod(dest,8)
                if piece == "r" and rr == 0: board[dest] = "R"
                if piece == "b" and rr == 7: board[dest] = "B"
                d["selected"] = None
                if captured and checkers_has_capture(board, player, dest):
                    d["selected"] = dest; d["must_continue"] = dest
                else:
                    d["must_continue"] = None
                    opponent = 1-player
                    if not any(x and x.lower() == ("b" if player == 0 else "r") for x in board) or not checkers_all_moves(board, opponent):
                        winner = uid
                    else:
                        g["turn"] = g["players"][1-idx]
        if winner is not None:
            await finish(context, g, winner=winner, extra="Все шашки соперника побиты или заблокированы.")
        else:
            save_game(g); await send_to_players(context, g)
        return
    if data.startswith("drop:") and k == "connect4":
        col = int(data.split(":",1)[1]); board = d["board"]
        if not 0 <= col < 7:
            await q.message.reply_text("Нет такого столбца."); return
        row = next((r for r in range(5,-1,-1) if not board[r*7+col]), None)
        if row is None:
            await q.message.reply_text("Столбец заполнен."); return
        pos = row*7+col
        board[pos] = "🔴" if idx == 0 else "🟡"
        if connect4_winner(board, pos):
            winner = uid
        elif all(board):
            draw = True
        else:
            g["turn"] = g["players"][1-idx]
        if winner is not None or draw:
            await finish(context, g, winner=winner, draw=draw, extra="Партия «Четыре в ряд» завершена.")
        else:
            save_game(g); await send_to_players(context, g)
        return
    if k in ("ttt","guess","hang","quiz","math","truth","character","cities","chain","word") and g.get("turn") != uid:
        await q.message.reply_text("Сейчас ход соперника."); return
    if data.startswith("move:") and k=="ttt":
        pos=int(data.split(":")[1])
        if d["board"][pos]:
            await q.message.reply_text("Клетка занята."); return
        d["board"][pos] = "❌" if idx==0 else "⭕"
        lines=[(0,1,2),(3,4,5),(6,7,8),(0,3,6),(1,4,7),(2,5,8),(0,4,8),(2,4,6)]
        mark=None
        for a,b,c in lines:
            if d["board"][a] and d["board"][a]==d["board"][b]==d["board"][c]:
                mark=d["board"][a]
        if mark:
            winner=g["players"][0 if mark=="❌" else 1]
        elif all(d["board"]):
            draw=True
        else:
            g["turn"]=g["players"][1-idx]
    elif data.startswith("pick:") and k in ("rps","coin","odd"):
        if str(uid) in d["picks"]:
            await q.message.reply_text("Ты уже выбрал."); return
        d["picks"][str(uid)] = int(data.split(":")[1])
        if len(d["picks"])<2:
            if g.get("mode") == "bot":
                g["turn"] = BOT_ID
            await send_to_players(context,g)
            return
        a,b=[d["picks"][str(p)] for p in g["players"]]
        if k=="rps":
            if a==b: draw=True
            else: winner=g["players"][0 if (a-b)%3==2 else 1]
            labels=["Камень","Ножницы","Бумага"]
            extra=f"Выборы: {labels[a]} — {labels[b]}."
        elif k=="coin":
            toss=random.randrange(2)
            winners=[p for p in g["players"] if d["picks"][str(p)]==toss]
            if len(winners)==1: winner=winners[0]
            else: draw=True
            extra="Выпало: "+("Орёл" if toss==0 else "Решка")
        else:
            n=random.randint(1,6)
            parity=n%2
            matched=[g["players"][i] for i, choice in enumerate((a,b)) if choice==parity]
            if len(matched)==1:
                winner=matched[0]
            else:
                draw=True
            extra=f"Выпало число {n} ({'нечётное' if parity else 'чётное'})."
    elif data.startswith("adjust:") and k=="guess":
        d["value"]=max(1,min(100,d["value"]+int(data.split(":")[1])))
    elif data=="guess_check" and k=="guess":
        if d["value"]==d["target"]:
            winner=uid
        else:
            d["hint"]="Больше ↑" if d["value"]<d["target"] else "Меньше ↓"
            g["turn"]=g["players"][1-idx]
    elif data.startswith("letter:") and k in ("hang", "word"):
        letter=data.split(":")[1]
        if letter in d["used"]:
            await q.message.reply_text("Буква уже проверялась."); return
        d["used"].append(letter)
        if k == "hang":
            if letter not in d["word"]: d["errors"]+=1
            if all(c in d["used"] for c in d["word"]):
                winner=uid
            elif d["errors"]>=7:
                winner=g["players"][1-idx]
                extra=f"Слово было: {d['word']}"
            else:
                g["turn"]=g["players"][1-idx]
        else:
            if all(c in d["used"] for c in d["word"]):
                winner=uid
                extra=f"Слово: <b>{esc(d['word'])}</b>"
            else:
                g["turn"]=g["players"][1-idx]
    elif data.startswith("answer:") and k in ("quiz","math","truth"):
        answer=int(data.split(":")[1])
        if k=="quiz":
            qdata=d["q"]
            if answer==qdata[2]: d["scores"][idx]+=1
            d["round"]+=1
            if d["round"]>=5:
                a,b=d["scores"]
                winner=g["players"][0] if a>b else g["players"][1] if b>a else None
                draw=winner is None
                extra=f"Счёт: {a}:{b}"
            else:
                d["q"]=d["questions"][d["round"]]
                g["turn"]=g["players"][1-idx]
        elif k=="math":
            if answer==d["answer"]: winner=uid
            else:
                winner=g["players"][1-idx]
                extra=f"Правильный ответ: {d['answer']}."
        else:
            if bool(answer)==d["truth"]: winner=uid
            else: winner=g["players"][1-idx]
    elif data=="hint" and k=="character":
        await q.message.reply_text("Первая буква ответа: "+d["hint"])
        return
    elif data.startswith("shot:") and k=="battleship":
        cell=data.split(":")[1]
        shots=d["shots"][idx]
        if cell in shots:
            await q.message.reply_text("Ты уже стрелял сюда."); return
        shots.append(cell)
        d.setdefault("hits", [[], []])
        target_cell=chr(65+d["ships"][1-idx]%4)+str(d["ships"][1-idx]//4+1)
        if cell==target_cell:
            d["hits"][idx].append(cell)
            winner=uid
            extra="🎯 Попадание! Корабль потоплен."
            await send_to_players(context, g)  # показать 💥 на нажатой клетке до завершения партии
        else:
            g["turn"]=g["players"][1-idx]
    elif data=="reaction_ready" and k=="reaction":
        d["scores"][idx]+=1
        d["round"]+=1
        if d["round"]>5:
            a,b=d["scores"]
            winner=g["players"][0] if a>b else g["players"][1] if b>a else None
            draw=winner is None
            extra=f"Счёт реакции: {a}:{b}"
        else:
            g["turn"]=g["players"][1-idx]
    else:
        await q.message.reply_text("Это действие недоступно."); return

    if winner is not None or draw:
        await finish(context,g,winner=winner,draw=draw,extra=extra)
    else:
        save_game(g)
        await send_to_players(context,g)

async def stop(update, context):
    uid=update.effective_user.id
    rows=conn.execute("SELECT state FROM matches WHERE status='active' ORDER BY created DESC").fetchall()
    for row in rows:
        g=json.loads(row["state"])
        if uid in g["players"]:
            await finish(context,g,winner=g["players"][1-g["players"].index(uid)],
                         extra="Игра завершена досрочно.")
            await update.message.reply_text("Игра остановлена.")
            return
    await update.message.reply_text("У тебя нет активной игры.")

async def backup_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    if not is_admin(uid) or not context.user_data.get("admin_ok"):
        await update.effective_message.reply_text("⛔ Сначала войди в админ-панель через /admin.")
        return
    await update.effective_message.reply_text("⏳ Создаю резервную копию базы данных...")
    try:
        backup_path = await asyncio.to_thread(create_db_backup)
        with open(backup_path, "rb") as backup_file:
            await context.bot.send_document(
                chat_id=uid, document=backup_file,
                filename=os.path.basename(backup_path),
                caption="✅ Резервная копия базы данных. Сохрани файл вне хостинга."
            )
    except Exception as exc:
        log.exception("Manual database backup failed")
        await update.effective_message.reply_text(f"❌ Ошибка резервного копирования: {esc(exc)}")


def main():
    global BOT_USERNAME
    token = BOT_TOKEN.strip()
    if not token or token == "ВСТАВЬ_СЮДА_НОВЫЙ_ТОКЕН":
        raise SystemExit("Установи новый токен: export BOT_TOKEN='токен_от_BotFather'")
    init_db()
    db_error_handler = DatabaseErrorLogHandler()
    db_error_handler.setFormatter(logging.Formatter("%(name)s: %(message)s"))
    logging.getLogger().addHandler(db_error_handler)
    async def post_init(application):
        global BOT_USERNAME
        me=await application.bot.get_me()
        BOT_USERNAME=me.username
        log.info("Started as @%s",BOT_USERNAME)
        try:
            await application.bot.set_my_commands([
                BotCommand("start", "🏠 Запуск и главное меню"),
                BotCommand("profile", "👤 Мой профиль"),
                BotCommand("top", "🏆 Рейтинг игроков"),
                BotCommand("wallet", "🪙 Мой баланс"),
            ])
            await application.bot.set_chat_menu_button(menu_button=MenuButtonCommands())
        except Exception:
            log.exception("Не удалось настроить меню команд")
        try:
            first_backup = await asyncio.to_thread(create_db_backup)
            log.info("Startup database backup created: %s", first_backup)
        except Exception:
            log.exception("Startup database backup failed")
        application.bot_data["backup_task"] = asyncio.create_task(automatic_backup_loop(application))

    async def post_shutdown(application):
        task = application.bot_data.get("backup_task")
        if task:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    app=Application.builder().token(token).post_init(post_init).post_shutdown(post_shutdown).build()
    app.add_handler(CommandHandler("start",start))
    app.add_handler(CommandHandler("profile", profile))
    app.add_handler(CommandHandler("top", top))
    app.add_handler(CommandHandler("wallet", wallet))
    app.add_handler(CommandHandler("admin", admin_command))
    app.add_handler(CommandHandler("backup", backup_command))
    # Игры, профиль и рейтинг открываются кнопками; /start нужен для запуска бота.
    app.add_handler(CallbackQueryHandler(callback))
    app.add_handler(MessageHandler(filters.TEXT & filters.Text(list(PANEL_ACTIONS)), panel_button))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND,text_message))
    app.run_polling(allowed_updates=Update.ALL_TYPES)

if __name__=="__main__":
    main()
