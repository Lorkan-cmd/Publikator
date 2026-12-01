import os
import html
import sqlite3
import json
import threading
import logging
import re
from datetime import datetime, timedelta
import telebot
from telebot import types

# ===== НАСТРОЙКИ =====
BOT_TOKEN = os.environ.get("BOT_TOKEN")
MAIN_ADMIN_ID = int(os.environ.get("MAIN_ADMIN_ID", "6782892398"))
CHANNEL_ID = int(os.environ.get("CHANNEL_ID", "-1004439876034"))
DAILY_SUBMISSION_LIMIT = int(os.environ.get("DAILY_SUBMISSION_LIMIT", "3"))

if not BOT_TOKEN:
    raise ValueError("BOT_TOKEN не найден в переменных окружения!")

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
bot = telebot.TeleBot(BOT_TOKEN)
BOT_ID = bot.get_me().id  # ID самого бота (для защиты от отправки уведомлений боту)


# ===================================================================
# ===== БАЗА ДАННЫХ =====
# ===================================================================
def init_db():
    conn = sqlite3.connect("bot.db")
    c = conn.cursor()
    c.execute("""
        CREATE TABLE IF NOT EXISTS submissions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            author_id INTEGER NOT NULL,
            author_username TEXT,
            author_name TEXT,
            photos TEXT NOT NULL,
            description TEXT NOT NULL,
            channel_link TEXT NOT NULL,
            admin_message_id INTEGER,
            status TEXT DEFAULT 'pending',
            rejection_reason TEXT,
            message_to_admin TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    c.execute("""
        CREATE TABLE IF NOT EXISTS admins (
            user_id INTEGER PRIMARY KEY,
            username TEXT,
            expires_at TIMESTAMP NOT NULL,
            granted_by INTEGER NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    c.execute("""
        CREATE TABLE IF NOT EXISTS users (
            user_id INTEGER PRIMARY KEY,
            username TEXT,
            first_seen TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            last_seen TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    c.execute("""
        CREATE TABLE IF NOT EXISTS banned_users (
            user_id INTEGER PRIMARY KEY,
            reason TEXT,
            banned_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            banned_by INTEGER NOT NULL
        )
    """)
    conn.commit()
    conn.close()


def add_user(user_id, username):
    conn = sqlite3.connect("bot.db")
    c = conn.cursor()
    c.execute(
        "INSERT INTO users (user_id, username, last_seen) VALUES (?, ?, ?) "
        "ON CONFLICT(user_id) DO UPDATE SET username=excluded.username, last_seen=excluded.last_seen",
        (user_id, username, datetime.now().isoformat()),
    )
    conn.commit()
    conn.close()


def is_banned(user_id):
    conn = sqlite3.connect("bot.db")
    c = conn.cursor()
    c.execute("SELECT 1 FROM banned_users WHERE user_id = ?", (user_id,))
    row = c.fetchone()
    conn.close()
    return row is not None


def ban_user(user_id, reason, banned_by):
    conn = sqlite3.connect("bot.db")
    c = conn.cursor()
    c.execute(
        "INSERT OR REPLACE INTO banned_users (user_id, reason, banned_by) VALUES (?, ?, ?)",
        (user_id, reason, banned_by),
    )
    conn.commit()
    conn.close()


def unban_user(user_id):
    conn = sqlite3.connect("bot.db")
    c = conn.cursor()
    c.execute("DELETE FROM banned_users WHERE user_id = ?", (user_id,))
    conn.commit()
    conn.close()


def get_banned_list():
    conn = sqlite3.connect("bot.db")
    c = conn.cursor()
    c.execute("SELECT user_id, reason, banned_at, banned_by FROM banned_users ORDER BY banned_at DESC")
    rows = c.fetchall()
    conn.close()
    return [{"user_id": r[0], "reason": r[1], "banned_at": r[2], "banned_by": r[3]} for r in rows]


def get_today_submissions_count(user_id):
    conn = sqlite3.connect("bot.db")
    c = conn.cursor()
    today = datetime.now().strftime("%Y-%m-%d")
    c.execute(
        "SELECT COUNT(*) FROM submissions WHERE author_id = ? AND created_at LIKE ?",
        (user_id, f"{today}%"),
    )
    count = c.fetchone()[0]
    conn.close()
    return count


def get_user_submissions(user_id, limit=10):
    conn = sqlite3.connect("bot.db")
    c = conn.cursor()
    c.execute(
        "SELECT id, status, description, channel_link, created_at, rejection_reason FROM submissions "
        "WHERE author_id = ? ORDER BY id DESC LIMIT ?",
        (user_id, limit),
    )
    rows = c.fetchall()
    conn.close()
    return [
        {
            "id": r[0], "status": r[1], "description": r[2],
            "channel_link": r[3], "created_at": r[4], "rejection_reason": r[5],
        }
        for r in rows
    ]


def cancel_submission(submission_id, user_id):
    conn = sqlite3.connect("bot.db")
    c = conn.cursor()
    c.execute(
        "UPDATE submissions SET status = 'cancelled' WHERE id = ? AND author_id = ? AND status = 'pending'",
        (submission_id, user_id),
    )
    changed = c.rowcount > 0
    conn.commit()
    conn.close()
    return changed


def update_rejection_reason(submission_id, reason):
    conn = sqlite3.connect("bot.db")
    c = conn.cursor()
    c.execute(
        "UPDATE submissions SET rejection_reason = ?, status = 'rejected' WHERE id = ?",
        (reason, submission_id),
    )
    conn.commit()
    conn.close()


def save_submission(author_id, author_username, author_name, photos, description, channel_link, admin_message_id, message_to_admin=None):
    conn = sqlite3.connect("bot.db")
    c = conn.cursor()
    c.execute(
        "INSERT INTO submissions (author_id, author_username, author_name, photos, description, channel_link, admin_message_id, message_to_admin) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (author_id, author_username, author_name, json.dumps(photos), description, channel_link, admin_message_id, message_to_admin),
    )
    conn.commit()
    conn.close()


def update_submission_status(submission_id, status):
    conn = sqlite3.connect("bot.db")
    c = conn.cursor()
    c.execute("UPDATE submissions SET status = ? WHERE id = ?", (status, submission_id))
    conn.commit()
    conn.close()


def add_temp_admin(user_id, username, expires_at, granted_by):
    conn = sqlite3.connect("bot.db")
    c = conn.cursor()
    c.execute(
        "INSERT OR REPLACE INTO admins (user_id, username, expires_at, granted_by) VALUES (?, ?, ?, ?)",
        (user_id, username, expires_at, granted_by),
    )
    conn.commit()
    conn.close()


def is_admin(user_id):
    if user_id == MAIN_ADMIN_ID:
        return True
    conn = sqlite3.connect("bot.db")
    c = conn.cursor()
    c.execute("SELECT expires_at FROM admins WHERE user_id = ?", (user_id,))
    row = c.fetchone()
    conn.close()
    if row:
        expires_at = datetime.fromisoformat(row[0])
        return datetime.now() < expires_at
    return False


def get_active_admins():
    conn = sqlite3.connect("bot.db")
    c = conn.cursor()
    c.execute("SELECT user_id, username, expires_at FROM admins")
    rows = c.fetchall()
    conn.close()
    result = []
    for r in rows:
        if datetime.now() < datetime.fromisoformat(r[2]):
            result.append({"user_id": r[0], "username": r[1], "expires_at": r[2]})
    return result


def remove_admin(user_id):
    conn = sqlite3.connect("bot.db")
    c = conn.cursor()
    c.execute("DELETE FROM admins WHERE user_id = ?", (user_id,))
    conn.commit()
    conn.close()


def get_stats():
    conn = sqlite3.connect("bot.db")
    c = conn.cursor()
    c.execute("SELECT COUNT(*) FROM submissions")
    total = c.fetchone()[0]
    c.execute("SELECT COUNT(*) FROM submissions WHERE status = 'approved'")
    approved = c.fetchone()[0]
    c.execute("SELECT COUNT(*) FROM submissions WHERE status = 'rejected'")
    rejected = c.fetchone()[0]
    c.execute("SELECT COUNT(*) FROM submissions WHERE status = 'pending'")
    pending = c.fetchone()[0]
    c.execute("SELECT COUNT(*) FROM submissions WHERE status = 'cancelled'")
    cancelled = c.fetchone()[0]
    c.execute("SELECT COUNT(DISTINCT author_id) FROM submissions")
    unique_users = c.fetchone()[0]
    c.execute("SELECT COUNT(*) FROM users")
    total_users = c.fetchone()[0]
    c.execute("SELECT COUNT(*) FROM banned_users")
    banned_count = c.fetchone()[0]
    conn.close()
    return {
        "total": total, "approved": approved, "rejected": rejected,
        "pending": pending, "cancelled": cancelled,
        "unique_users": unique_users, "total_users": total_users,
        "banned_count": banned_count,
    }


def get_all_user_ids():
    conn = sqlite3.connect("bot.db")
    c = conn.cursor()
    c.execute("SELECT DISTINCT user_id FROM users")
    ids = [r[0] for r in c.fetchall()]
    c.execute("SELECT DISTINCT author_id FROM submissions")
    ids.extend([r[0] for r in c.fetchall()])
    conn.close()
    return list(set(ids))


def normalize_photos(raw):
    """Совместимость: старые заявки хранили фото как строки, новые — как словари."""
    return [
        p if isinstance(p, dict) else {"file_id": p, "has_spoiler": False}
        for p in raw
    ]


# ===================================================================
# ===== FSM =====
# ===================================================================
user_states = {}
user_data = {}
album_timers = {}

STATE_ART = "waiting_art"
STATE_AUTHOR_NAME = "waiting_author_name"
STATE_DESC = "waiting_description"
STATE_LINK = "waiting_channel_link"
STATE_READY_POST = "waiting_ready_post"
STATE_MESSAGE_TO_ADMIN = "waiting_message_to_admin"

ADMIN_ADD_USER = "admin_add_user"
ADMIN_ADD_HOURS = "admin_add_hours"
ADMIN_REMOVE_USER = "admin_remove_user"
ADMIN_REJECT_REASON = "admin_reject_reason"
ADMIN_BROADCAST_TEXT = "admin_broadcast_text"
ADMIN_BROADCAST_CONFIRM = "admin_broadcast_confirm"

SUPPORT_TEXT = "support_text"
SUPPORT_CONFIRM = "support_confirm"
SUPPORT_ADMIN_REPLY = "support_admin_reply"


def set_state(user_id, state):
    user_states[user_id] = state


def get_state(user_id):
    return user_states.get(user_id)


# ===================================================================
# ===== ПРОВЕРКА БАНА =====
# ===================================================================
def check_banned_user(message):
    if is_banned(message.from_user.id):
        bot.send_message(message.chat.id, "⛔ Ваш аккаунт заблокирован администрацией.")
        return True
    return False


# ===================================================================
# ===== ТЕКСТ ПРАВИЛ =====
# ===================================================================
RULES_TEXT = (
    "📜 <b>ПРАВИЛА ПУБЛИКАЦИИ</b>\n\n"
    "<b>1. Общие правила</b>\n"
    "Пожалуйста, ознакомьтесь с правилами перед отправкой заявки и общением.\n\n"
    "• В заявке <b>обязательно</b> должна быть указана ссылка на канал и/или имя автора — в противном случае заявка будет отклонена.\n"
    "• Если в заявке присутствуют арты с контентом 18+ или кровавыми сценами, ставьте <b>спойлер</b> — иначе заявка будет отклонена.\n\n"
    "<b>2. Что принимается</b>\n"
    "• Только визуальное искусство: иллюстрация, живопись, графика, цифровое искусство, скульптура, коллаж, комиксы и т. п.\n"
    "• Работы, на которые у автора есть авторские права.\n"
    "• Указание автора в посте <b>обязательно</b>.\n\n"
    "<b>3. Что не принимается</b>\n"
    "• Работы, созданные нейросетью без существенной ручной доработки.\n"
    "• Чужие работы, кражи, репосты без разрешения автора.\n"
    "• Спам, массовые рассылки, накрутка.\n"
    "• Порнографический контент с участием несовершеннолетних.\n\n"
    "<b>4. Условия публикации</b>\n"
    "• Один пост — от 1 до 10 артов в одном посте.\n"
    "• Очередь публикаций обсуждается индивидуально; пиар не мгновенный.\n"
    "• Администратор вправе отклонить заявку без объяснения причин.\n\n"
    "⛔ <b>Строго запрещается</b> любой политический контент, а также контент, оскорбляющий чьи-либо религиозные чувства."
)


# ===================================================================
# ===== /start =====
# ===================================================================
@bot.message_handler(commands=["start"])
def cmd_start(message):
    if check_banned_user(message):
        return
    add_user(message.from_user.id, message.from_user.username)
    set_state(message.from_user.id, None)
    kb = types.InlineKeyboardMarkup(row_width=1)
    kb.add(
        types.InlineKeyboardButton("📝 Заполнить по шагам", callback_data="mode_step_by_step"),
        types.InlineKeyboardButton("📋 Отправить готовым постом", callback_data="mode_ready_post"),
        types.InlineKeyboardButton("📜 Правила публикации", callback_data="show_rules"),
        types.InlineKeyboardButton("📊 Мои заявки", callback_data="my_status"),
    )
    bot.send_message(
        message.chat.id,
        "👋 Привет! Как ты хочешь отправить арт на рассмотрение?",
        reply_markup=kb
    )


# ===================================================================
# ===== /rules =====
# ===================================================================
@bot.message_handler(commands=["rules"])
def cmd_rules(message):
    if check_banned_user(message):
        return
    kb = types.InlineKeyboardMarkup()
    kb.add(types.InlineKeyboardButton("🔙 В главное меню", callback_data="back_to_start"))
    bot.send_message(message.chat.id, RULES_TEXT, parse_mode="HTML", reply_markup=kb)


@bot.callback_query_handler(func=lambda c: c.data == "show_rules")
def show_rules_callback(call):
    kb = types.InlineKeyboardMarkup()
    kb.add(types.InlineKeyboardButton("🔙 В главное меню", callback_data="back_to_start"))
    bot.edit_message_text(RULES_TEXT, call.message.chat.id, call.message.message_id, parse_mode="HTML", reply_markup=kb)
    bot.answer_callback_query(call.id)


@bot.callback_query_handler(func=lambda c: c.data == "back_to_start")
def back_to_start_callback(call):
    kb = types.InlineKeyboardMarkup(row_width=1)
    kb.add(
        types.InlineKeyboardButton("📝 Заполнить по шагам", callback_data="mode_step_by_step"),
        types.InlineKeyboardButton("📋 Отправить готовым постом", callback_data="mode_ready_post"),
        types.InlineKeyboardButton("📜 Правила публикации", callback_data="show_rules"),
        types.InlineKeyboardButton("📊 Мои заявки", callback_data="my_status"),
    )
    bot.edit_message_text(
        "👋 Привет! Как ты хочешь отправить арт на рассмотрение?",
        call.message.chat.id, call.message.message_id, reply_markup=kb,
    )
    bot.answer_callback_query(call.id)


# ===================================================================
# ===== /status =====
# ===================================================================
@bot.message_handler(commands=["status"])
def cmd_status(message):
    if check_banned_user(message):
        return
    _send_user_status(message.chat.id, message.from_user.id)


@bot.callback_query_handler(func=lambda c: c.data == "my_status")
def my_status_callback(call):
    _send_user_status(call.message.chat.id, call.from_user.id, call.message.message_id)
    bot.answer_callback_query(call.id)


def _send_user_status(chat_id, user_id, message_id=None):
    subs = get_user_submissions(user_id, limit=10)
    if not subs:
        text = "📭 У тебя пока нет заявок."
        kb = types.InlineKeyboardMarkup()
        kb.add(types.InlineKeyboardButton("🔙 В главное меню", callback_data="back_to_start"))
        if message_id:
            bot.edit_message_text(text, chat_id, message_id, reply_markup=kb)
        else:
            bot.send_message(chat_id, text, reply_markup=kb)
        return

    text = "📊 <b>Твои заявки:</b>\n\n"
    kb = types.InlineKeyboardMarkup(row_width=1)
    for s in subs:
        status_emoji = {"pending": "⏳", "approved": "✅", "rejected": "❌", "cancelled": "🚫"}.get(s["status"], "❓")
        date = s["created_at"][:16].replace("T", " ") if s["created_at"] else "?"
        text += f"<b>#{s['id']}</b> {status_emoji} {s['status'].upper()} — {date}\n"
        if s["status"] == "rejected" and s["rejection_reason"]:
            text += f"   Причина: {html.escape(s['rejection_reason'])}\n"
        text += "\n"
        if s["status"] == "pending":
            kb.add(types.InlineKeyboardButton(f"🚫 Отменить #{s['id']}", callback_data=f"cancel_sub:{s['id']}"))

    kb.add(types.InlineKeyboardButton("🔙 В главное меню", callback_data="back_to_start"))
    if message_id:
        bot.edit_message_text(text, chat_id, message_id, parse_mode="HTML", reply_markup=kb)
    else:
        bot.send_message(chat_id, text, parse_mode="HTML", reply_markup=kb)


@bot.callback_query_handler(func=lambda c: c.data.startswith("cancel_sub:"))
def cancel_sub_callback(call):
    sub_id = int(call.data.split(":", 1)[1])
    if cancel_submission(sub_id, call.from_user.id):
        bot.answer_callback_query(call.id, "Заявка отменена")
        bot.edit_message_text(
            f"🚫 Заявка #{sub_id} отменена.",
            call.message.chat.id, call.message.message_id,
        )
    else:
        bot.answer_callback_query(call.id, "Не удалось отменить (уже обработана?)", show_alert=True)


# ===================================================================
# ===== /support =====
# ===================================================================
@bot.message_handler(commands=["support"])
def cmd_support(message):
    if check_banned_user(message):
        return
    set_state(message.from_user.id, SUPPORT_TEXT)
    bot.send_message(
        message.chat.id,
        "✉️ Напиши сообщение в поддержку (текст или фото с подписью).\n\n"
        "Чтобы отменить — отправь /cancel"
    )


# ===================================================================
# ===== /cancel =====
# ===================================================================
@bot.message_handler(commands=["cancel"])
def cmd_cancel(message):
    uid = message.from_user.id
    state = get_state(uid)
    if state in (SUPPORT_TEXT, SUPPORT_CONFIRM, STATE_MESSAGE_TO_ADMIN,
                 ADMIN_REJECT_REASON, ADMIN_BROADCAST_TEXT, ADMIN_BROADCAST_CONFIRM):
        set_state(uid, None)
        user_data.pop(uid, None)
        bot.send_message(message.chat.id, "❌ Отменено.")
    elif state == SUPPORT_ADMIN_REPLY:
        set_state(uid, None)
        user_data.pop(uid, None)
        bot.send_message(message.chat.id, "❌ Ответ не отправлен.")
    else:
        bot.send_message(message.chat.id, "Нечего отменять.")


# ===================================================================
# ===== /admin =====
# ===================================================================
@bot.message_handler(commands=["admin"])
def cmd_admin(message):
    if check_banned_user(message):
        return
    if not is_admin(message.from_user.id):
        bot.send_message(message.chat.id, "⛔ У тебя нет доступа к админ-панели")
        return
    _send_admin_panel(message.chat.id)


def _send_admin_panel(chat_id, message_id=None):
    kb = types.InlineKeyboardMarkup(row_width=2)
    kb.add(
        types.InlineKeyboardButton("➕ Назначить админа", callback_data="admin_add"),
        types.InlineKeyboardButton("👥 Список админов", callback_data="admin_list"),
        types.InlineKeyboardButton("➖ Отозвать админа", callback_data="admin_remove"),
        types.InlineKeyboardButton("📊 Статистика", callback_data="admin_stats"),
        types.InlineKeyboardButton("📢 Рассылка", callback_data="admin_broadcast"),
        types.InlineKeyboardButton("🚫 Бан-лист", callback_data="admin_bans"),
    )
    if message_id:
        bot.edit_message_text("⚙️ Админ-панель:", chat_id, message_id, reply_markup=kb)
    else:
        bot.send_message(chat_id, "⚙️ Админ-панель:", reply_markup=kb)


@bot.callback_query_handler(func=lambda c: c.data.startswith("admin_"))
def admin_panel_callback(call):
    if not is_admin(call.from_user.id):
        bot.answer_callback_query(call.id, "⛔ Нет доступа", show_alert=True)
        return

    # ИСПРАВЛЕНО: split("_", 1) — чтобы admin_ban_add давал "ban_add", а не "ban"
    action = call.data.split("_", 1)[1] if "_" in call.data else ""

    if action == "add":
        set_state(call.from_user.id, ADMIN_ADD_USER)
        bot.edit_message_text("➕ Назначение админа\n\nВведите user_id:", call.message.chat.id, call.message.message_id)
    elif action == "list":
        admins = get_active_admins()
        if not admins:
            text = "👥 Временных админов нет"
        else:
            text = "👥 Временные админы:\n\n"
            for a in admins:
                exp = datetime.fromisoformat(a["expires_at"])
                text += f"🆔 {a['user_id']}"
                if a["username"]:
                    text += f" (@{a['username']})"
                text += f"\n⏰ До: {exp.strftime('%d.%m.%Y %H:%M')}\n\n"
        kb = types.InlineKeyboardMarkup()
        kb.add(types.InlineKeyboardButton("🔙 Назад", callback_data="admin_back"))
        bot.edit_message_text(text, call.message.chat.id, call.message.message_id, reply_markup=kb)
    elif action == "remove":
        set_state(call.from_user.id, ADMIN_REMOVE_USER)
        bot.edit_message_text("➖ Отозвать права админа\n\nВведите user_id:", call.message.chat.id, call.message.message_id)
    elif action == "stats":
        stats = get_stats()
        text = (
            "📊 <b>Статистика бота:</b>\n\n"
            f"👥 Всего пользователей: {stats['total_users']}\n"
            f"📝 Уникальных авторов: {stats['unique_users']}\n"
            f"📨 Всего заявок: {stats['total']}\n"
            f"✅ Одобрено: {stats['approved']}\n"
            f"❌ Отклонено: {stats['rejected']}\n"
            f"🚫 Отменено автором: {stats['cancelled']}\n"
            f"⏳ Ожидают: {stats['pending']}\n"
            f"⛔ Забанено: {stats['banned_count']}"
        )
        kb = types.InlineKeyboardMarkup()
        kb.add(types.InlineKeyboardButton("🔙 Назад", callback_data="admin_back"))
        bot.edit_message_text(text, call.message.chat.id, call.message.message_id, parse_mode="HTML", reply_markup=kb)
    elif action == "broadcast":
        set_state(call.from_user.id, ADMIN_BROADCAST_TEXT)
        bot.edit_message_text(
            "📢 <b>Рассылка</b>\n\nНапиши текст сообщения для всех пользователей бота.\n\n"
            "Чтобы отменить — /cancel",
            call.message.chat.id, call.message.message_id, parse_mode="HTML",
        )
    elif action == "bans":
        banned = get_banned_list()
        if not banned:
            text = "🚫 Бан-лист пуст"
        else:
            text = "🚫 <b>Забаненные пользователи:</b>\n\n"
            for b in banned[:20]:
                date = b["banned_at"][:16].replace("T", " ") if b["banned_at"] else "?"
                reason = html.escape(b["reason"]) if b["reason"] else "—"
                text += f"🆔 {b['user_id']}\n   Причина: {reason}\n   Дата: {date}\n\n"
        kb = types.InlineKeyboardMarkup(row_width=2)
        kb.add(
            types.InlineKeyboardButton("➕ Забанить", callback_data="admin_ban_add"),
            types.InlineKeyboardButton("➖ Разбанить", callback_data="admin_ban_remove"),
        )
        kb.add(types.InlineKeyboardButton("🔙 Назад", callback_data="admin_back"))
        bot.edit_message_text(text, call.message.chat.id, call.message.message_id, parse_mode="HTML", reply_markup=kb)
    elif action == "ban_add":
        set_state(call.from_user.id, "admin_ban_user")
        bot.edit_message_text("⛔ Бан пользователя\n\nВведите user_id:", call.message.chat.id, call.message.message_id)
    elif action == "ban_remove":
        set_state(call.from_user.id, "admin_unban_user")
        bot.edit_message_text("✅ Разбан пользователя\n\nВведите user_id:", call.message.chat.id, call.message.message_id)
    elif action == "back":
        _send_admin_panel(call.message.chat.id, call.message.message_id)

    bot.answer_callback_query(call.id)


# ===== Обработка ввода в админ-панели =====
@bot.message_handler(func=lambda m: get_state(m.from_user.id) == ADMIN_ADD_USER)
def admin_add_user_handler(message):
    if check_banned_user(message):
        return
    try:
        user_id = int(message.text)
        user_data[message.from_user.id] = {"add_user_id": user_id}
        set_state(message.from_user.id, ADMIN_ADD_HOURS)
        bot.send_message(message.chat.id, "⏰ Введите количество часов:")
    except ValueError:
        bot.send_message(message.chat.id, "❌ Неверный формат. Введите число.")


@bot.message_handler(func=lambda m: get_state(m.from_user.id) == ADMIN_ADD_HOURS)
def admin_add_hours_handler(message):
    if check_banned_user(message):
        return
    try:
        hours = int(message.text)
        data = user_data.get(message.from_user.id, {})
        user_id = data.get("add_user_id")
        if not user_id:
            bot.send_message(message.chat.id, "❌ Ошибка. Начните заново через /admin")
            set_state(message.from_user.id, None)
            return
        expires_at = datetime.now() + timedelta(hours=hours)
        try:
            user = bot.get_chat(user_id)
            username = user.username
        except Exception:
            username = None
        add_temp_admin(user_id, username, expires_at.isoformat(), message.from_user.id)
        set_state(message.from_user.id, None)
        bot.send_message(message.chat.id, f"✅ Пользователь {user_id} назначен админом на {hours} ч (до {expires_at.strftime('%d.%m.%Y %H:%M')})")
    except ValueError:
        bot.send_message(message.chat.id, "❌ Неверный формат. Введите число.")


@bot.message_handler(func=lambda m: get_state(m.from_user.id) == ADMIN_REMOVE_USER)
def admin_remove_user_handler(message):
    if check_banned_user(message):
        return
    try:
        user_id = int(message.text)
        remove_admin(user_id)
        set_state(message.from_user.id, None)
        bot.send_message(message.chat.id, f"✅ Права пользователя {user_id} отозваны")
    except ValueError:
        bot.send_message(message.chat.id, "❌ Неверный формат. Введите число.")


@bot.message_handler(func=lambda m: get_state(m.from_user.id) == "admin_ban_user")
def admin_ban_user_handler(message):
    if check_banned_user(message):
        return
    try:
        user_id = int(message.text)
        user_data[message.from_user.id] = {"ban_user_id": user_id}
        set_state(message.from_user.id, "admin_ban_reason")
        bot.send_message(message.chat.id, "📝 Введите причину бана (или «-» для без причины):")
    except ValueError:
        bot.send_message(message.chat.id, "❌ Неверный формат. Введите число.")


@bot.message_handler(func=lambda m: get_state(m.from_user.id) == "admin_ban_reason")
def admin_ban_reason_handler(message):
    if check_banned_user(message):
        return
    data = user_data.get(message.from_user.id, {})
    user_id = data.get("ban_user_id")
    if not user_id:
        bot.send_message(message.chat.id, "❌ Ошибка. Начните заново.")
        set_state(message.from_user.id, None)
        return
    reason = message.text.strip() if message.text.strip() != "-" else None
    ban_user(user_id, reason, message.from_user.id)
    set_state(message.from_user.id, None)
    user_data.pop(message.from_user.id, None)
    bot.send_message(message.chat.id, f"⛔ Пользователь {user_id} забанен.")
    try:
        reason_text = f"\nПричина: {reason}" if reason else ""
        bot.send_message(user_id, f"⛔ Ваш аккаунт заблокирован администрацией.{reason_text}")
    except Exception as e:
        logging.error(f"Не удалось уведомить забаненного {user_id}: {e}")


@bot.message_handler(func=lambda m: get_state(m.from_user.id) == "admin_unban_user")
def admin_unban_user_handler(message):
    if check_banned_user(message):
        return
    try:
        user_id = int(message.text)
        unban_user(user_id)
        set_state(message.from_user.id, None)
        bot.send_message(message.chat.id, f"✅ Пользователь {user_id} разбанен.")
    except ValueError:
        bot.send_message(message.chat.id, "❌ Неверный формат. Введите число.")


# ===================================================================
# ===== РАССЫЛКА =====
# ===================================================================
@bot.message_handler(func=lambda m: get_state(m.from_user.id) == ADMIN_BROADCAST_TEXT, content_types=["text"])
def admin_broadcast_text_handler(message):
    if check_banned_user(message):
        return
    user_data[message.from_user.id] = {"broadcast_text": message.text}
    set_state(message.from_user.id, ADMIN_BROADCAST_CONFIRM)
    kb = types.InlineKeyboardMarkup(row_width=2)
    kb.add(
        types.InlineKeyboardButton("✅ Отправить всем", callback_data="broadcast_send"),
        types.InlineKeyboardButton("❌ Отменить", callback_data="broadcast_cancel"),
    )
    bot.send_message(
        message.chat.id,
        f"📢 <b>Превью рассылки:</b>\n\n{html.escape(message.text)}\n\n"
        f"Отправить всем пользователям?",
        parse_mode="HTML", reply_markup=kb,
    )


@bot.callback_query_handler(func=lambda c: c.data.startswith("broadcast_"))
def broadcast_callback(call):
    if not is_admin(call.from_user.id):
        bot.answer_callback_query(call.id, "⛔ Нет доступа", show_alert=True)
        return

    action = call.data.split("_", 1)[1]
    if action == "cancel":
        set_state(call.from_user.id, None)
        user_data.pop(call.from_user.id, None)
        bot.edit_message_text("❌ Рассылка отменена.", call.message.chat.id, call.message.message_id)
        bot.answer_callback_query(call.id)
        return

    if action == "send":
        data = user_data.get(call.from_user.id, {})
        text = data.get("broadcast_text")
        if not text:
            bot.answer_callback_query(call.id, "Текст не найден", show_alert=True)
            return

        user_ids = get_all_user_ids()
        bot.edit_message_text(
            f"📢 Рассылка запущена...\nПолучателей: {len(user_ids)}",
            call.message.chat.id, call.message.message_id,
        )
        bot.answer_callback_query(call.id)

        success = 0
        failed = 0
        for uid in user_ids:
            if uid == BOT_ID:
                continue
            try:
                bot.send_message(uid, f"📢 <b>Объявление от администрации:</b>\n\n{html.escape(text)}", parse_mode="HTML")
                success += 1
            except Exception:
                failed += 1
            import time
            time.sleep(0.05)

        try:
            bot.send_message(
                call.from_user.id,
                f"✅ Рассылка завершена.\nДоставлено: {success}\nОшибок: {failed}",
            )
        except Exception:
            pass
        set_state(call.from_user.id, None)
        user_data.pop(call.from_user.id, None)


# ===================================================================
# ===== ВЫБОР РЕЖИМА =====
# ===================================================================
@bot.callback_query_handler(func=lambda c: c.data.startswith("mode_"))
def handle_mode_choice(call):
    # ИСПРАВЛЕНО: проверяем бан пользователя, а не бота
    if is_banned(call.from_user.id):
        bot.answer_callback_query(call.id, "⛔ Ваш аккаунт заблокирован.", show_alert=True)
        return
    uid = call.from_user.id
    add_user(uid, call.from_user.username)
    bot.answer_callback_query(call.id)
    bot.delete_message(call.message.chat.id, call.message.message_id)

    if call.data == "mode_step_by_step":
        set_state(uid, STATE_ART)
        user_data[uid] = {"photos": [], "is_ready_post": False}
        bot.send_message(uid, "👉 Отправь мне свой арт (одно фото или сразу альбомом).")
    elif call.data == "mode_ready_post":
        set_state(uid, STATE_READY_POST)
        user_data[uid] = {"is_ready_post": True, "photos": []}
        bot.send_message(
            uid,
            "👉 Перешли или отправь пост с артом и текстом (описание + ссылка на канал).\n"
            "Можно альбомом — бот соберёт все арты."
        )


# ===================================================================
# ===== РЕЖИМ "ПО ШАГАМ" =====
# ===================================================================
@bot.message_handler(func=lambda m: get_state(m.from_user.id) == STATE_ART, content_types=["photo"])
def handle_photo(message):
    if check_banned_user(message):
        return
    uid = message.from_user.id
    photo = message.photo[-1].file_id
    has_spoiler = getattr(message, 'has_media_spoiler', False)
    data = user_data.setdefault(uid, {"photos": [], "is_ready_post": False})
    # ИСПРАВЛЕНО: сохраняем автора сразу, чтобы кнопка «Пропустить» не теряла его
    data["author_id"] = message.from_user.id
    data["author_username"] = message.from_user.username or ""
    data["photos"].append({"file_id": photo, "has_spoiler": has_spoiler})

    if message.media_group_id:
        if uid in album_timers:
            album_timers[uid].cancel()
        timer = threading.Timer(1.5, _finish_album, args=[uid, message.chat.id])
        timer.start()
        album_timers[uid] = timer
        return

    set_state(uid, STATE_AUTHOR_NAME)
    bot.send_message(message.chat.id, "✍️ Укажи имя автора (или отправь «-», если хочешь остаться анонимным).")


def _finish_album(uid, chat_id):
    if get_state(uid) == STATE_ART:
        set_state(uid, STATE_AUTHOR_NAME)
        bot.send_message(chat_id, "✍️ Укажи имя автора (или отправь «-», если хочешь остаться анонимным).")


@bot.message_handler(func=lambda m: get_state(m.from_user.id) == STATE_AUTHOR_NAME, content_types=["text"])
def handle_author_name(message):
    if check_banned_user(message):
        return
    uid = message.from_user.id
    name = message.text.strip()
    if name == "-":
        name = None
    user_data[uid]["author_name"] = name
    set_state(uid, STATE_DESC)
    bot.send_message(message.chat.id, "📝 Теперь напиши описание к арту.")


@bot.message_handler(func=lambda m: get_state(m.from_user.id) == STATE_DESC, content_types=["text"])
def handle_description(message):
    if check_banned_user(message):
        return
    uid = message.from_user.id
    user_data[uid]["description"] = message.text
    set_state(uid, STATE_LINK)
    bot.send_message(message.chat.id, "🔗 Теперь пришли ссылку на свой канал/портфолио.")


@bot.message_handler(func=lambda m: get_state(m.from_user.id) == STATE_LINK, content_types=["text"])
def handle_link(message):
    if check_banned_user(message):
        return
    uid = message.from_user.id
    data = user_data.get(uid, {})
    data["channel_link"] = message.text
    data["is_ready_post"] = False
    _ask_message_to_admin(uid)


# ===================================================================
# ===== РЕЖИМ "ГОТОВЫЙ ПОСТ" =====
# ===================================================================
@bot.message_handler(func=lambda m: get_state(m.from_user.id) == STATE_READY_POST, content_types=["photo"])
def handle_ready_post(message):
    if check_banned_user(message):
        return
    uid = message.from_user.id
    data = user_data.setdefault(uid, {"is_ready_post": True, "photos": []})
    data.setdefault("photos", [])
    data["is_ready_post"] = True
    data["author_id"] = message.from_user.id
    data["author_username"] = message.from_user.username or ""

    photo = message.photo[-1].file_id
    has_spoiler = getattr(message, 'has_media_spoiler', False)
    data["photos"].append({"file_id": photo, "has_spoiler": has_spoiler})

    if message.caption:
        data["caption"] = message.caption

    if message.media_group_id:
        if uid in album_timers:
            album_timers[uid].cancel()
        timer = threading.Timer(1.5, _finish_ready_post, args=[uid])
        timer.start()
        album_timers[uid] = timer
        return

    _finalize_ready_post(uid)


def _finish_ready_post(uid):
    if get_state(uid) == STATE_READY_POST:
        _finalize_ready_post(uid)


def _finalize_ready_post(uid):
    data = user_data.get(uid, {})
    caption = data.get("caption", "")

    urls = re.findall(r'(https?://\S+|t\.me/\S+|@\w+)', caption)
    data["channel_link"] = urls[0] if urls else "Не указана"

    caption_text = caption
    if urls:
        caption_text = caption_text.replace(urls[0], "").strip()
    data["description"] = caption_text if caption_text else "Без описания"

    data["author_name"] = None
    _ask_message_to_admin(uid)


# ===================================================================
# ===== СООБЩЕНИЕ АДМИНУ =====
# ===================================================================
def _ask_message_to_admin(uid):
    set_state(uid, STATE_MESSAGE_TO_ADMIN)
    kb = types.InlineKeyboardMarkup()
    kb.add(types.InlineKeyboardButton("⏭️ Пропустить", callback_data="skip_message"))
    bot.send_message(
        uid,
        "💬 Хочешь написать личное сообщение админу? (например, «загрузите в пятницу»)\n\n"
        "Напиши текст или нажми «Пропустить».",
        reply_markup=kb,
    )


@bot.message_handler(func=lambda m: get_state(m.from_user.id) == STATE_MESSAGE_TO_ADMIN, content_types=["text"])
def handle_message_to_admin(message):
    if check_banned_user(message):
        return
    uid = message.from_user.id
    text = message.text.strip()
    data = user_data.get(uid, {})
    data["message_to_admin"] = None if text == "-" else text
    set_state(uid, None)
    _process_submission(message, data)


@bot.callback_query_handler(func=lambda c: c.data == "skip_message")
def skip_message_callback(call):
    uid = call.from_user.id
    if get_state(uid) != STATE_MESSAGE_TO_ADMIN:
        bot.answer_callback_query(call.id)
        return
    data = user_data.get(uid, {})
    data["message_to_admin"] = None
    set_state(uid, None)
    _process_submission(call.message, data)
    bot.answer_callback_query(call.id, "Пропущено")


# ===================================================================
# ===== ОБРАБОТКА ЗАЯВКИ =====
# ===================================================================
def _process_submission(message, data):
    author_id = data.get("author_id") or message.from_user.id
    # ИСПРАВЛЕНО: пустой username автора не заменяется username бота
    author_username = data.get("author_username")
    if author_username is None:
        author_username = message.from_user.username or ""
    author_name = data.get("author_name")
    message_to_admin = data.get("message_to_admin")

    today_count = get_today_submissions_count(author_id)
    if today_count >= DAILY_SUBMISSION_LIMIT:
        bot.send_message(
            message.chat.id,
            f"⚠️ Превышен лимит заявок: {DAILY_SUBMISSION_LIMIT} в день. Попробуй завтра.",
        )
        return

    photos = data.get("photos", [])
    description = data.get("description", "")
    channel_link = data.get("channel_link", "")
    is_ready = data.get("is_ready_post", False)

    mode_text = "📦 Готовый пост" if is_ready else "📝 По шагам"

    parts = [
        f"📮 Режим: {mode_text}",
        f"🆔 ID: <code>{author_id}</code>",
    ]
    if author_username:
        parts.append(f"🔗 @{author_username}")
    if author_name:
        parts.append(f"👤 Автор: {html.escape(author_name)}")
    else:
        parts.append("👤 Автор: анонимно")
    if channel_link and channel_link != "Не указана":
        parts.append(f"🌐 Канал: {html.escape(channel_link)}")
    if message_to_admin:
        parts.append(f"💬 Сообщение админу: {html.escape(message_to_admin)}")
    parts.append(f"📝 {html.escape(description)}")

    caption = "\n".join(parts)

    admin_ids = [MAIN_ADMIN_ID]
    for a in get_active_admins():
        admin_ids.append(a["user_id"])
    admin_ids = list(set(admin_ids))

    sent_msg_id = None

    try:
        for admin_id in admin_ids:
            try:
                if len(photos) == 1:
                    bot.send_photo(
                        admin_id, photos[0]["file_id"],
                        caption=caption, parse_mode="HTML",
                        has_spoiler=photos[0].get("has_spoiler", False),
                    )
                else:
                    media = [
                        types.InputMediaPhoto(
                            photos[0]["file_id"],
                            caption=caption, parse_mode="HTML",
                            has_spoiler=photos[0].get("has_spoiler", False),
                        )
                    ]
                    for p in photos[1:]:
                        media.append(
                            types.InputMediaPhoto(
                                p["file_id"],
                                has_spoiler=p.get("has_spoiler", False),
                            )
                        )
                    bot.send_media_group(admin_id, media)

                kb = types.InlineKeyboardMarkup(row_width=2)
                kb.add(
                    types.InlineKeyboardButton("✅ Одобрить", callback_data=f"approve:{author_id}"),
                    types.InlineKeyboardButton("❌ Отклонить", callback_data=f"reject_ask:{author_id}"),
                )
                btn_msg = bot.send_message(admin_id, "📋 Заявка на рассмотрение:", reply_markup=kb)
                sent_msg_id = btn_msg.message_id
                logging.info(f"✅ Заявка от {author_id} отправлена админу {admin_id}")
            except Exception as e:
                logging.error(f"❌ Ошибка отправки админу {admin_id}: {e}")

        save_submission(
            author_id=author_id,
            author_username=author_username,
            author_name=author_name or "анонимно",
            photos=photos,
            description=description,
            channel_link=channel_link,
            admin_message_id=sent_msg_id,
            message_to_admin=message_to_admin,
        )

        bot.send_message(message.chat.id, "✅ Заявка отправлена на рассмотрение. Ожидай решения админа!")
    except Exception as e:
        bot.send_message(message.chat.id, f"⚠️ Произошла ошибка: {e}")
        logging.error(e)


# ===================================================================
# ===== ОДОБРЕНИЕ / ОТКЛОНЕНИЕ =====
# ===================================================================
@bot.callback_query_handler(func=lambda c: c.data.startswith("approve:"))
def approve_callback(call):
    if not is_admin(call.from_user.id):
        bot.answer_callback_query(call.id, "У тебя нет прав", show_alert=True)
        return

    author_id = int(call.data.split(":", 1)[1])
    conn = sqlite3.connect("bot.db")
    c = conn.cursor()
    c.execute(
        "SELECT * FROM submissions WHERE author_id = ? AND status = 'pending' ORDER BY id DESC LIMIT 1",
        (author_id,),
    )
    row = c.fetchone()
    conn.close()

    if not row:
        bot.answer_callback_query(call.id, "Заявка не найдена", show_alert=True)
        return

    # ИСПРАВЛЕНО: нормализация фото (старые заявки хранили строки)
    sub = {
        "id": row[0], "author_id": row[1], "author_username": row[2], "author_name": row[3],
        "photos": normalize_photos(json.loads(row[4])),
        "description": row[5], "channel_link": row[6],
        "admin_message_id": row[7], "status": row[8],
    }

    try:
        parts = [html.escape(sub["description"])]
        if sub["author_name"] and sub["author_name"] != "анонимно":
            parts.append(f"👤 Автор: {html.escape(sub['author_name'])}")
        if sub["channel_link"] and sub["channel_link"] != "Не указана":
            parts.append(f"🔗 Канал автора: {html.escape(sub['channel_link'])}")
        caption_for_channel = "\n\n".join(parts)

        if len(sub["photos"]) == 1:
            bot.send_photo(
                CHANNEL_ID, sub["photos"][0]["file_id"],
                caption=caption_for_channel, parse_mode="HTML",
                has_spoiler=sub["photos"][0].get("has_spoiler", False),
            )
        else:
            media = [
                types.InputMediaPhoto(
                    sub["photos"][0]["file_id"],
                    caption=caption_for_channel, parse_mode="HTML",
                    has_spoiler=sub["photos"][0].get("has_spoiler", False),
                )
            ]
            for p in sub["photos"][1:]:
                media.append(
                    types.InputMediaPhoto(
                        p["file_id"],
                        has_spoiler=p.get("has_spoiler", False),
                    )
                )
            bot.send_media_group(CHANNEL_ID, media)

        update_submission_status(sub["id"], "approved")
        bot.edit_message_text(
            "✅ <b>ОДОБРЕНО И ОПУБЛИКОВАНО</b>",
            call.message.chat.id, call.message.message_id, parse_mode="HTML",
        )
    except Exception as e:
        bot.answer_callback_query(call.id, f"Ошибка публикации: {e}", show_alert=True)
        logging.error(e)
        return

    # ИСПРАВЛЕНО: уведомление автору — отдельно, с логированием ошибки
    try:
        bot.send_message(sub["author_id"], "🎉 Твоя заявка одобрена и опубликована в канале!")
    except Exception as e:
        logging.error(f"Не удалось уведомить автора {sub['author_id']} об одобрении: {e}")
        try:
            bot.send_message(call.from_user.id, "⚠️ Опубликовано, но уведомление автору не доставлено (возможно, он заблокировал бота).")
        except Exception:
            pass

    bot.answer_callback_query(call.id, "Готово")


@bot.callback_query_handler(func=lambda c: c.data.startswith("reject_ask:"))
def reject_ask_callback(call):
    if not is_admin(call.from_user.id):
        bot.answer_callback_query(call.id, "У тебя нет прав", show_alert=True)
        return

    author_id = int(call.data.split(":", 1)[1])
    user_data[call.from_user.id] = {"reject_author_id": author_id}
    set_state(call.from_user.id, ADMIN_REJECT_REASON)
    bot.edit_message_text(
        f"❌ Отклонение заявки от пользователя {author_id}\n\n"
        f"Напиши причину отказа (будет отправлена автору).\n"
        f"Или отправь «-» чтобы отклонить без причины.\n\n"
        f"Чтобы отменить — /cancel",
        call.message.chat.id, call.message.message_id,
    )
    bot.answer_callback_query(call.id)


@bot.message_handler(func=lambda m: get_state(m.from_user.id) == ADMIN_REJECT_REASON, content_types=["text"])
def admin_reject_reason_handler(message):
    if check_banned_user(message):
        return
    admin_id = message.from_user.id
    data = user_data.get(admin_id, {})
    author_id = data.get("reject_author_id")

    if not author_id:
        bot.send_message(message.chat.id, "❌ Ошибка. Начни заново.")
        set_state(admin_id, None)
        return

    reason = message.text.strip()
    if reason == "-":
        reason = None

    conn = sqlite3.connect("bot.db")
    c = conn.cursor()
    c.execute(
        "SELECT id FROM submissions WHERE author_id = ? AND status = 'pending' ORDER BY id DESC LIMIT 1",
        (author_id,),
    )
    row = c.fetchone()
    conn.close()

    if not row:
        bot.send_message(message.chat.id, "❌ Заявка уже обработана.")
        set_state(admin_id, None)
        return

    sub_id = row[0]
    update_rejection_reason(sub_id, reason)
    bot.send_message(message.chat.id, f"✅ Заявка #{sub_id} отклонена.")

    # ИСПРАВЛЕНО: экранирование причины + логирование + сообщение админу при неудаче
    if reason:
        notify_text = f"😔 Твоя заявка отклонена.\n\n<b>Причина:</b> {html.escape(reason)}"
    else:
        notify_text = "😔 К сожалению, твоя заявка отклонена."

    try:
        bot.send_message(author_id, notify_text, parse_mode="HTML")
    except Exception as e:
        logging.error(f"Не удалось уведомить автора {author_id} об отклонении: {e}")
        try:
            bot.send_message(
                admin_id,
                f"⚠️ Заявка отклонена, но уведомление автору не доставлено.\nОшибка: {e}"
            )
        except Exception:
            pass

    set_state(admin_id, None)
    user_data.pop(admin_id, None)


# ===================================================================
# ===== ТЕХПОДДЕРЖКА =====
# ===================================================================
@bot.message_handler(func=lambda m: get_state(m.from_user.id) == SUPPORT_TEXT, content_types=["text", "photo"])
def support_receive(message):
    if check_banned_user(message):
        return
    uid = message.from_user.id
    draft = {"type": None, "text": None, "photo_id": None}

    if message.photo:
        draft["type"] = "photo"
        draft["photo_id"] = message.photo[-1].file_id
        draft["text"] = message.caption or ""
    elif message.text:
        draft["type"] = "text"
        draft["text"] = message.text

    user_data[uid] = {"support_draft": draft}
    set_state(uid, SUPPORT_CONFIRM)

    if draft["type"] == "photo":
        preview_text = f"📷 Фото с подписью:\n{draft['text']}" if draft["text"] else "📷 Фото без подписи"
        bot.send_photo(uid, draft["photo_id"], caption=preview_text)
    else:
        bot.send_message(uid, f"📄 Твоё сообщение:\n\n{draft['text']}")

    kb = types.InlineKeyboardMarkup(row_width=3)
    kb.add(
        types.InlineKeyboardButton("✅ Отправить", callback_data="support_send"),
        types.InlineKeyboardButton("✏️ Изменить", callback_data="support_edit"),
        types.InlineKeyboardButton("❌ Отменить", callback_data="support_cancel"),
    )
    bot.send_message(uid, "Всё верно?", reply_markup=kb)


@bot.callback_query_handler(func=lambda c: c.data.startswith("support_"))
def support_confirm_callback(call):
    uid = call.from_user.id
    action = call.data.split("_", 1)[1]

    if action == "cancel":
        set_state(uid, None)
        user_data.pop(uid, None)
        bot.edit_message_text("❌ Отменено. Начать заново — /support", call.message.chat.id, call.message.message_id)
        bot.answer_callback_query(call.id)
        return

    if action == "edit":
        set_state(uid, SUPPORT_TEXT)
        user_data.pop(uid, None)
        bot.edit_message_text("✏️ Напиши новое сообщение (текст или фото с подписью):", call.message.chat.id, call.message.message_id)
        bot.answer_callback_query(call.id)
        return

    if action == "send":
        data = user_data.get(uid, {})
        draft = data.get("support_draft")
        if not draft:
            bot.answer_callback_query(call.id, "Черновик не найден", show_alert=True)
            return

        admin_ids = [MAIN_ADMIN_ID]
        for a in get_active_admins():
            admin_ids.append(a["user_id"])
        admin_ids = list(set(admin_ids))

        author_name = call.from_user.full_name
        author_username = call.from_user.username or ""
        author_id = uid

        header = (
            f"✉️ <b>Сообщение в поддержку</b>\n\n"
            f"👤 От: {html.escape(author_name)}\n"
            f"🆔 ID: <code>{author_id}</code>\n"
            + (f"🔗 @{author_username}\n" if author_username else "")
        )

        try:
            for admin_id in admin_ids:
                try:
                    if draft["type"] == "photo":
                        bot.send_photo(
                            admin_id, draft["photo_id"],
                            caption=header + (f"\n📝 {html.escape(draft['text'])}" if draft["text"] else ""),
                            parse_mode="HTML",
                        )
                    else:
                        bot.send_message(admin_id, header + f"\n📝 {html.escape(draft['text'])}", parse_mode="HTML")

                    kb = types.InlineKeyboardMarkup()
                    kb.add(types.InlineKeyboardButton("💬 Ответить", callback_data=f"reply_to:{author_id}"))
                    bot.send_message(admin_id, "Выбери действие:", reply_markup=kb)
                except Exception as e:
                    logging.error(f"❌ Ошибка отправки в поддержку админу {admin_id}: {e}")

            set_state(uid, None)
            user_data.pop(uid, None)
            bot.edit_message_text(
                "✅ Сообщение отправлено в поддержку. Админ ответит тебе в личные сообщения.",
                call.message.chat.id, call.message.message_id,
            )
        except Exception as e:
            bot.answer_callback_query(call.id, f"Ошибка: {e}", show_alert=True)
            logging.error(e)

    bot.answer_callback_query(call.id)


@bot.callback_query_handler(func=lambda c: c.data.startswith("reply_to:"))
def admin_reply_callback(call):
    if not is_admin(call.from_user.id):
        bot.answer_callback_query(call.id, "⛔ Нет доступа", show_alert=True)
        return

    target_id = int(call.data.split(":", 1)[1])
    try:
        user = bot.get_chat(target_id)
    except Exception:
        bot.answer_callback_query(call.id, "Пользователь не найден", show_alert=True)
        return

    user_data[call.from_user.id] = {"reply_target_id": target_id}
    set_state(call.from_user.id, SUPPORT_ADMIN_REPLY)
    bot.edit_message_text(
        f"💬 Напиши ответ для пользователя {user.full_name} (ID: {target_id}):\n\nЧтобы отменить — /cancel",
        call.message.chat.id, call.message.message_id,
    )
    bot.answer_callback_query(call.id)


@bot.message_handler(func=lambda m: get_state(m.from_user.id) == SUPPORT_ADMIN_REPLY, content_types=["text"])
def admin_send_reply(message):
    if check_banned_user(message):
        return
    admin_id = message.from_user.id
    data = user_data.get(admin_id, {})
    target_id = data.get("reply_target_id")

    if not target_id:
        bot.send_message(message.chat.id, "❌ Ошибка. Начни заново через кнопку «Ответить».")
        set_state(admin_id, None)
        return

    try:
        bot.send_message(target_id, f"💬 <b>Ответ от поддержки:</b>\n\n{html.escape(message.text)}", parse_mode="HTML")
        bot.send_message(message.chat.id, f"✅ Ответ отправлен пользователю {target_id}.")
    except Exception as e:
        bot.send_message(
            message.chat.id,
            f"❌ Не удалось отправить ответ. Возможно, пользователь заблокировал бота.\n\nОшибка: {e}"
        )
        logging.error(f"Ошибка отправки ответа пользователю {target_id}: {e}")

    set_state(admin_id, None)
    user_data.pop(admin_id, None)


# ===================================================================
# ===== МЕНЮ КОМАНД =====
# ===================================================================
def set_bot_commands():
    commands = [
        types.BotCommand("start", "🚀 Начать работу с ботом"),
        types.BotCommand("rules", "📜 Правила публикации"),
        types.BotCommand("status", "📊 Мои заявки"),
        types.BotCommand("support", "✉️ Написать в поддержку"),
        types.BotCommand("cancel", "❌ Отменить действие"),
    ]
    bot.set_my_commands(commands)


# ===================================================================
# ===== ЗАПУСК =====
# ===================================================================
if __name__ == "__main__":
    init_db()
    set_bot_commands()
    logging.info("Бот запущен")
    bot.infinity_polling()
