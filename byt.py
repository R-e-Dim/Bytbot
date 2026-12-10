import asyncio
import logging
import os
import sqlite3
from datetime import date, datetime
from aiohttp import web
from aiogram import Bot, Dispatcher, F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

logging.basicConfig(level=logging.INFO)

TOKEN = "8874249243:AAHCO9bEJAQKU-S-xdSrwlP0YFt0enqPcuo"
ADMIN_ID = 463567235
DB_PATH = "pets_bot.db"

bot = Bot(token=TOKEN)
router = Router()


def get_conn():
    return sqlite3.connect(DB_PATH)


def init_db():
    conn = get_conn()
    cursor = conn.cursor()

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS pets (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            birth_date TEXT NOT NULL,
            current_weight REAL NOT NULL,
            is_active INTEGER DEFAULT 1
        )
    """)

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS weight_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            pet_id INTEGER NOT NULL,
            log_date TEXT NOT NULL,
            weight REAL NOT NULL,
            diff REAL,
            FOREIGN KEY (pet_id) REFERENCES pets(id)
        )
    """)

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS reminders (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            pet_id INTEGER,
            kind TEXT NOT NULL,          -- 'monthly' или 'once'
            day_of_month INTEGER,      -- 1..31 для 'monthly'
            target_date TEXT,          -- 'YYYY-MM-DD' для 'once'
            notify_time TEXT DEFAULT '10:00', -- 'HH:MM'
            title TEXT NOT NULL,
            last_sent_key TEXT,        -- защита от повторной отправки в тот же день/месяц
            is_done INTEGER DEFAULT 0,
            FOREIGN KEY (pet_id) REFERENCES pets(id)
        )
    """)

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS pet_photos (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            pet_id INTEGER NOT NULL,
            file_id TEXT NOT NULL,
            note TEXT,
            created_at TEXT NOT NULL,
            FOREIGN KEY (pet_id) REFERENCES pets(id)
        )
    """)

    conn.commit()
    conn.close()


init_db()


class PetStates(StatesGroup):
    add_pet_name = State()
    add_pet_birth = State()
    add_pet_weight = State()

    add_weight_value = State()

    rem_monthly_day = State()
    rem_monthly_time = State()
    rem_monthly_title = State()

    rem_once_date = State()
    rem_once_time = State()
    rem_once_title = State()

    photo_upload = State()
    photo_note = State()


def is_owner(user_id: int) -> bool:
    return user_id == ADMIN_ID


def parse_weight(raw: str) -> float | None:
    cleaned = raw.strip().replace(",", ".")
    try:
        val = float(cleaned)
        if val <= 0 or val > 200:
            return None
        return round(val, 3)
    except ValueError:
        return None


def parse_date_str(raw: str) -> date | None:
    s = raw.strip()
    for fmt in ("%d.%m.%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    return None


def parse_time_str(raw: str) -> str | None:
    s = raw.strip()
    for fmt in ("%H:%M", "%H.%M"):
        try:
            dt = datetime.strptime(s, fmt)
            return dt.strftime("%H:%M")
        except ValueError:
            continue
    return None


def format_age(birth_date_str: str) -> str:
    b_date = date.fromisoformat(birth_date_str)
    today = date.today()
    if b_date > today:
        return "еще не родился"

    years = today.year - b_date.year
    months = today.month - b_date.month
    days = today.day - b_date.day

    if days < 0:
        months -= 1
    if months < 0:
        years -= 1
        months += 12

    parts = []
    if years > 0:
        if years % 10 == 1 and years % 100 != 11:
            y_word = "год"
        elif 2 <= years % 10 <= 4 and not (12 <= years % 100 <= 14):
            y_word = "года"
        else:
            y_word = "лет"
        parts.append(f"{years} {y_word}")

    if months > 0:
        if months == 1:
            m_word = "месяц"
        elif 2 <= months <= 4:
            m_word = "месяца"
        else:
            m_word = "месяцев"
        parts.append(f"{months} {m_word}")

    if not parts:
        diff_days = (today - b_date).days
        return f"{diff_days} дн."

    return ", ".join(parts)


def get_active_pet():
    conn = get_conn()
    cursor = conn.cursor()
    cursor.execute("SELECT id, name, birth_date, current_weight FROM pets WHERE is_active = 1 LIMIT 1")
    row = cursor.fetchone()
    if not row:
        cursor.execute("SELECT id, name, birth_date, current_weight FROM pets ORDER BY id DESC LIMIT 1")
        row = cursor.fetchone()
        if row:
            cursor.execute("UPDATE pets SET is_active = 1 WHERE id = ?", (row[0],))
            conn.commit()
    conn.close()
    return row  # (id, name, birth_date, current_weight) или None


def set_active_pet(pet_id: int):
    conn = get_conn()
    cursor = conn.cursor()
    cursor.execute("UPDATE pets SET is_active = 0")
    cursor.execute("UPDATE pets SET is_active = 1 WHERE id = ?", (pet_id,))
    conn.commit()
    conn.close()


def main_menu_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="🐾 Питомцы и профиль", callback_data="pet_profile"),
            InlineKeyboardButton(text="⚖️ Учет веса", callback_data="weight_menu"),
        ],
        [
            InlineKeyboardButton(text="⏰ Напоминания", callback_data="rem_menu"),
            InlineKeyboardButton(text="📸 Фото-дневник", callback_data="photos_menu"),
        ],
        [
            InlineKeyboardButton(text="➕ Добавить питомца", callback_data="add_pet"),
        ],
    ])


def back_home_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🏠 В главное меню", callback_data="home")]
    ])


async def render_home(target_message: Message, edit: bool = False):
    pet = get_active_pet()
    if not pet:
        text = (
            "🐾 **Дневник питомцев**\n\n"
            "Пока не добавлено ни одного питомца.\n"
            "Нажми кнопку ниже, чтобы добавить первого питомца."
        )
        kb = InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="➕ Добавить питомца", callback_data="add_pet")]
        ])
    else:
        _, name, b_date, weight = pet
        age_str = format_age(b_date)
        b_formatted = date.fromisoformat(b_date).strftime("%d.%m.%Y")
        text = (
            f"🐾 **Активный питомец: {name}**\n"
            f"🎂 Возраст: **{age_str}** (д.р. {b_formatted})\n"
            f"⚖️ Текущий вес: **{weight:g} кг**\n\n"
            f"Выбери раздел:"
        )
        kb = main_menu_kb()

    if edit:
        await target_message.edit_text(text, reply_markup=kb, parse_mode="Markdown")
    else:
        await target_message.answer(text, reply_markup=kb, parse_mode="Markdown")


@router.message(Command("start"))
async def cmd_start(message: Message, state: FSMContext):
    if not is_owner(message.from_user.id):
        return
    await state.clear()
    await render_home(message, edit=False)


@router.callback_query(F.data == "home")
async def cb_home(callback: CallbackQuery, state: FSMContext):
    if not is_owner(callback.from_user.id):
        await callback.answer()
        return
    await state.clear()
    await render_home(callback.message, edit=True)
    await callback.answer()


# ---------------- ДОБАВЛЕНИЕ И ВЫБОР ПИТОМЦА ----------------

@router.callback_query(F.data == "add_pet")
async def cb_add_pet(callback: CallbackQuery, state: FSMContext):
    if not is_owner(callback.from_user.id):
        await callback.answer()
        return
    await state.clear()
    await state.set_state(PetStates.add_pet_name)
    await callback.message.edit_text(
        "🐾 **Новый питомец**\n\nВведи кличку питомца:",
        reply_markup=back_home_kb(),
        parse_mode="Markdown",
    )
    await callback.answer()


@router.message(PetStates.add_pet_name)
async def msg_pet_name(message: Message, state: FSMContext):
    if not is_owner(message.from_user.id):
        return
    name = (message.text or "").strip()
    if not name:
        await message.answer("Кличка не может быть пустой. Введи кличку:")
        return
    await state.update_data(pet_name=name)
    await state.set_state(PetStates.add_pet_birth)
    await message.answer(
        f"Кличка: **{name}**\nТеперь введи день рождения (например, `15.05.2023` или `2023-05-15`):",
        parse_mode="Markdown",
    )


@router.message(PetStates.add_pet_birth)
async def msg_pet_birth(message: Message, state: FSMContext):
    if not is_owner(message.from_user.id):
        return
    parsed = parse_date_str(message.text or "")
    if not parsed:
        await message.answer("Не понял дату. Введи в формате `ДД.ММ.ГГГГ`, например `15.05.2023`:", parse_mode="Markdown")
        return
    await state.update_data(pet_birth=parsed.isoformat())
    await state.set_state(PetStates.add_pet_weight)
    await message.answer(
        f"Дата рождения: **{parsed.strftime('%d.%m.%Y')}**\nТеперь введи текущий вес в кг (например, `4.2` или `4,2`):",
        parse_mode="Markdown",
    )


@router.message(PetStates.add_pet_weight)
async def msg_pet_weight(message: Message, state: FSMContext):
    if not is_owner(message.from_user.id):
        return
    w = parse_weight(message.text or "")
    if w is None:
        await message.answer("Введи корректный вес числом больше 0, например `4.2` или `4,2`:")
        return

    data = await state.get_data()
    name = data["pet_name"]
    birth_iso = data["pet_birth"]
    today_iso = date.today().isoformat()

    conn = get_conn()
    cursor = conn.cursor()
    cursor.execute("UPDATE pets SET is_active = 0")
    cursor.execute(
        "INSERT INTO pets (name, birth_date, current_weight, is_active) VALUES (?, ?, ?, 1)",
        (name, birth_iso, w),
    )
    pet_id = cursor.lastrowid
    cursor.execute(
        "INSERT INTO weight_logs (pet_id, log_date, weight, diff) VALUES (?, ?, ?, NULL)",
        (pet_id, today_iso, w),
    )
    conn.commit()
    conn.close()

    await state.clear()
    await message.answer(f"✅ Питомец **{name}** добавлен!", parse_mode="Markdown")
    await render_home(message, edit=False)


@router.callback_query(F.data == "pet_profile")
async def cb_pet_profile(callback: CallbackQuery):
    if not is_owner(callback.from_user.id):
        await callback.answer()
        return

    conn = get_conn()
    cursor = conn.cursor()
    cursor.execute("SELECT id, name, birth_date, current_weight, is_active FROM pets ORDER BY id ASC")
    pets = cursor.fetchall()
    conn.close()

    if not pets:
        await render_home(callback.message, edit=True)
        await callback.answer()
        return

    lines = ["🐾 **Все питомцы:**\n"]
    buttons = []
    for p_id, name, b_iso, w, is_act in pets:
        age_str = format_age(b_iso)
        b_fmt = date.fromisoformat(b_iso).strftime("%d.%m.%Y")
        mark = "🟢 " if is_act else "⚪ "
        lines.append(f"{mark}**{name}** — {age_str} (д.р. {b_fmt}), вес: **{w:g} кг**")
        if not is_act:
            buttons.append([InlineKeyboardButton(text=f"Сделать активным: {name}", callback_data=f"set_pet_{p_id}")])

    buttons.append([InlineKeyboardButton(text="➕ Добавить питомца", callback_data="add_pet")])
    buttons.append([InlineKeyboardButton(text="🏠 В главное меню", callback_data="home")])

    await callback.message.edit_text(
        "\n".join(lines),
        reply_markup=InlineKeyboardMarkup(inline_keyboard=buttons),
        parse_mode="Markdown",
    )
    await callback.answer()


@router.callback_query(F.data.startswith("set_pet_"))
async def cb_set_pet(callback: CallbackQuery):
    if not is_owner(callback.from_user.id):
        await callback.answer()
        return
    pet_id = int(callback.data.split("_")[-1])
    set_active_pet(pet_id)
    await callback.answer("Активный питомец переключен")
    await cb_pet_profile(callback)


# ---------------- УЧЕТ ВЕСА ----------------

@router.callback_query(F.data == "weight_menu")
async def cb_weight_menu(callback: CallbackQuery):
    if not is_owner(callback.from_user.id):
        await callback.answer()
        return
    pet = get_active_pet()
    if not pet:
        await render_home(callback.message, edit=True)
        await callback.answer()
        return

    pet_id, name, _, cur_weight = pet
    conn = get_conn()
    cursor = conn.cursor()
    cursor.execute(
        "SELECT log_date, weight, diff FROM weight_logs WHERE pet_id = ? ORDER BY id DESC LIMIT 12",
        (pet_id,),
    )
    logs = cursor.fetchall()
    conn.close()

    lines = [
        f"⚖️ **Журнал веса — {name}**",
        f"Текущий вес: **{cur_weight:g} кг**\n",
        "**История (дата | вес | разница):**",
    ]

    if not logs:
        lines.append("Записей пока нет.")
    else:
        for d_iso, w, diff in logs:
            d_fmt = date.fromisoformat(d_iso).strftime("%d.%m.%Y")
            if diff is None:
                diff_str = "—"
            elif diff > 0:
                diff_str = f"+{diff:g} кг"
            elif diff < 0:
                diff_str = f"{diff:g} кг"
            else:
                diff_str = "0 кг"
            lines.append(f"• `{d_fmt}` | **{w:g} кг** | {diff_str}")

    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="➕ Записать новый вес", callback_data="add_weight")],
        [InlineKeyboardButton(text="🏠 В главное меню", callback_data="home")],
    ])

    await callback.message.edit_text("\n".join(lines), reply_markup=kb, parse_mode="Markdown")
    await callback.answer()


@router.callback_query(F.data == "add_weight")
async def cb_add_weight(callback: CallbackQuery, state: FSMContext):
    if not is_owner(callback.from_user.id):
        await callback.answer()
        return
    pet = get_active_pet()
    if not pet:
        await callback.answer()
        return
    await state.set_state(PetStates.add_weight_value)
    await callback.message.edit_text(
        f"⚖️ **Новый замер веса для {pet[1]}**\n\nВведи вес в кг (например, `4.45` или `4,45`):",
        reply_markup=back_home_kb(),
        parse_mode="Markdown",
    )
    await callback.answer()


@router.message(PetStates.add_weight_value)
async def msg_add_weight(message: Message, state: FSMContext):
    if not is_owner(message.from_user.id):
        return
    w = parse_weight(message.text or "")
    if w is None:
        await message.answer("Некорректный вес. Введи число больше 0, например `4.45`:")
        return

    pet = get_active_pet()
    if not pet:
        await state.clear()
        return

    pet_id, name, _, prev_weight = pet
    diff = round(w - prev_weight, 3)
    today_iso = date.today().isoformat()

    conn = get_conn()
    cursor = conn.cursor()
    cursor.execute(
        "INSERT INTO weight_logs (pet_id, log_date, weight, diff) VALUES (?, ?, ?, ?)",
        (pet_id, today_iso, w, diff),
    )
    cursor.execute("UPDATE pets SET current_weight = ? WHERE id = ?", (w, pet_id))
    conn.commit()
    conn.close()

    await state.clear()
    diff_text = f"+{diff:g} кг" if diff > 0 else f"{diff:g} кг"
    await message.answer(
        f"✅ Записано для **{name}**: **{w:g} кг** (разница с прошлым замером: **{diff_text}**)",
        parse_mode="Markdown",
    )
    await render_home(message, edit=False)


# ---------------- НАПОМИНАНИЯ (РЕГУЛЯРНЫЕ И РАЗОВЫЕ) ----------------

@router.callback_query(F.data == "rem_menu")
async def cb_rem_menu(callback: CallbackQuery):
    if not is_owner(callback.from_user.id):
        await callback.answer()
        return

    conn = get_conn()
    cursor = conn.cursor()
    cursor.execute("""
        SELECT r.id, r.kind, r.day_of_month, r.target_date, r.notify_time, r.title, p.name
        FROM reminders r
        LEFT JOIN pets p ON r.pet_id = p.id
        WHERE r.is_done = 0
        ORDER BY r.kind ASC, r.day_of_month ASC, r.target_date ASC, r.id ASC
    """)
    rows = cursor.fetchall()
    conn.close()

    lines = ["⏰ **Активные напоминания:**\n"]
    del_buttons = []

    if not rows:
        lines.append("Напоминаний пока нет.")
    else:
        for r_id, kind, day_m, t_date, n_time, title, p_name in rows:
            pet_tag = f"[{p_name}] " if p_name else ""
            if kind == "monthly":
                lines.append(f"🔁 Каждое **{day_m}-е число** в `{n_time}` — {pet_tag}{title}")
            else:
                d_fmt = date.fromisoformat(t_date).strftime("%d.%m.%Y")
                lines.append(f"📌 **{d_fmt}** в `{n_time}` — {pet_tag}{title}")
            del_buttons.append(
                [InlineKeyboardButton(text=f"🗑 Удалить: {title[:25]}", callback_data=f"del_rem_{r_id}")]
            )

    kb_rows = [
        [InlineKeyboardButton(text="🔁 Регулярное (по дню месяца)", callback_data="add_rem_monthly")],
        [InlineKeyboardButton(text="📌 Разовое (на конкретную дату)", callback_data="add_rem_once")],
    ] + del_buttons + [
        [InlineKeyboardButton(text="🏠 В главное меню", callback_data="home")]
    ]

    await callback.message.edit_text(
        "\n".join(lines),
        reply_markup=InlineKeyboardMarkup(inline_keyboard=kb_rows),
        parse_mode="Markdown",
    )
    await callback.answer()


@router.callback_query(F.data == "add_rem_monthly")
async def cb_add_rem_monthly(callback: CallbackQuery, state: FSMContext):
    if not is_owner(callback.from_user.id):
        await callback.answer()
        return
    await state.set_state(PetStates.rem_monthly_day)
    await callback.message.edit_text(
        "🔁 **Регулярное напоминание (раз в месяц)**\n\n"
        "Введи день месяца от `1` до `28` (например, `10` для взвешивания или `20` для когтей):",
        reply_markup=back_home_kb(),
        parse_mode="Markdown",
    )
    await callback.answer()


@router.message(PetStates.rem_monthly_day)
async def msg_rem_monthly_day(message: Message, state: FSMContext):
    if not is_owner(message.from_user.id):
        return
    try:
        day_num = int((message.text or "").strip())
        if not (1 <= day_num <= 28):
            raise ValueError
    except ValueError:
        await message.answer("Введи число от `1` до `28` (чтобы напоминание точно приходило каждый месяц):", parse_mode="Markdown")
        return

    await state.update_data(rem_day=day_num)
    await state.set_state(PetStates.rem_monthly_time)
    await message.answer(
        f"День: **{day_num}-е число**\nВведи время в формате `ЧЧ:ММ` (например, `10:00` или `19:30`):",
        parse_mode="Markdown",
    )


@router.message(PetStates.rem_monthly_time)
async def msg_rem_monthly_time(message: Message, state: FSMContext):
    if not is_owner(message.from_user.id):
        return
    t_str = parse_time_str(message.text or "")
    if not t_str:
        await message.answer("Неверный формат времени. Введи `ЧЧ:ММ`, например `10:00`:")
        return

    await state.update_data(rem_time=t_str)
    await state.set_state(PetStates.rem_monthly_title)
    await message.answer(
        f"Время: `{t_str}`\nТеперь напиши текст напоминания (например, *подстричь когти* или *взвесить*):",
        parse_mode="Markdown",
    )


@router.message(PetStates.rem_monthly_title)
async def msg_rem_monthly_title(message: Message, state: FSMContext):
    if not is_owner(message.from_user.id):
        return
    title = (message.text or "").strip()
    if not title:
        await message.answer("Текст не может быть пустым. Напиши напоминание:")
        return

    data = await state.get_data()
    pet = get_active_pet()
    pet_id = pet[0] if pet else None

    conn = get_conn()
    cursor = conn.cursor()
    cursor.execute(
        """
        INSERT INTO reminders (pet_id, kind, day_of_month, notify_time, title, is_done)
        VALUES (?, 'monthly', ?, ?, ?, 0)
        """,
        (pet_id, data["rem_day"], data["rem_time"], title),
    )
    conn.commit()
    conn.close()

    await state.clear()
    await message.answer(
        f"✅ Регулярное напоминание добавлено: каждое **{data['rem_day']}-е число** в `{data['rem_time']}` — {title}",
        parse_mode="Markdown",
    )
    await render_home(message, edit=False)


@router.callback_query(F.data == "add_rem_once")
async def cb_add_rem_once(callback: CallbackQuery, state: FSMContext):
    if not is_owner(callback.from_user.id):
        await callback.answer()
        return
    await state.set_state(PetStates.rem_once_date)
    await callback.message.edit_text(
        "📌 **Разовое напоминание**\n\n"
        "Введи дату в формате `ДД.ММ.ГГГГ` (например, `25.12.2026` — визит к ветеринару или конец курса таблеток):",
        reply_markup=back_home_kb(),
        parse_mode="Markdown",
    )
    await callback.answer()


@router.message(PetStates.rem_once_date)
async def msg_rem_once_date(message: Message, state: FSMContext):
    if not is_owner(message.from_user.id):
        return
    parsed = parse_date_str(message.text or "")
    if not parsed:
        await message.answer("Не понял дату. Введи в формате `ДД.ММ.ГГГГ`, например `25.12.2026`:")
        return

    await state.update_data(rem_date=parsed.isoformat())
    await state.set_state(PetStates.rem_once_time)
    await message.answer(
        f"Дата: **{parsed.strftime('%d.%m.%Y')}**\nВведи время в формате `ЧЧ:ММ` (например, `11:00`):",
        parse_mode="Markdown",
    )


@router.message(PetStates.rem_once_time)
async def msg_rem_once_time(message: Message, state: FSMContext):
    if not is_owner(message.from_user.id):
        return
    t_str = parse_time_str(message.text or "")
    if not t_str:
        await message.answer("Неверный формат времени. Введи `ЧЧ:ММ`, например `11:00`:")
        return

    await state.update_data(rem_time=t_str)
    await state.set_state(PetStates.rem_once_title)
    await message.answer("Напиши текст напоминания (например, *осмотр у ветеринара* или *конец курса антибиотика*):", parse_mode="Markdown")


@router.message(PetStates.rem_once_title)
async def msg_rem_once_title(message: Message, state: FSMContext):
    if not is_owner(message.from_user.id):
        return
    title = (message.text or "").strip()
    if not title:
        await message.answer("Текст не может быть пустым. Напиши напоминание:")
        return

    data = await state.get_data()
    pet = get_active_pet()
    pet_id = pet[0] if pet else None
    d_fmt = date.fromisoformat(data["rem_date"]).strftime("%d.%m.%Y")

    conn = get_conn()
    cursor = conn.cursor()
    cursor.execute(
        """
        INSERT INTO reminders (pet_id, kind, target_date, notify_time, title, is_done)
        VALUES (?, 'once', ?, ?, ?, 0)
        """,
        (pet_id, data["rem_date"], data["rem_time"], title),
    )
    conn.commit()
    conn.close()

    await state.clear()
    await message.answer(
        f"✅ Напоминание добавлено на **{d_fmt}** в `{data['rem_time']}` — {title}",
        parse_mode="Markdown",
    )
    await render_home(message, edit=False)


@router.callback_query(F.data.startswith("del_rem_"))
async def cb_del_rem(callback: CallbackQuery):
    if not is_owner(callback.from_user.id):
        await callback.answer()
        return
    rem_id = int(callback.data.split("_")[-1])
    conn = get_conn()
    cursor = conn.cursor()
    cursor.execute("DELETE FROM reminders WHERE id = ?", (rem_id,))
    conn.commit()
    conn.close()
    await callback.answer("Удалено")
    await cb_rem_menu(callback)


# ---------------- ФОТО-ДНЕВНИК (ДИНАМИКА) ----------------

@router.callback_query(F.data == "photos_menu")
async def cb_photos_menu(callback: CallbackQuery):
    if not is_owner(callback.from_user.id):
        await callback.answer()
        return
    pet = get_active_pet()
    if not pet:
        await render_home(callback.message, edit=True)
        await callback.answer()
        return

    pet_id, name, _, _ = pet
    conn = get_conn()
    cursor = conn.cursor()
    cursor.execute("SELECT COUNT(*) FROM pet_photos WHERE pet_id = ?", (pet_id,))
    cnt = cursor.fetchone()[0]
    conn.close()

    kb = InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="➕ Добавить фото", callback_data="add_photo")],
        [InlineKeyboardButton(text=f"🖼 Посмотреть записи ({cnt})", callback_data="view_photos")],
        [InlineKeyboardButton(text="🏠 В главное меню", callback_data="home")],
    ])

    await callback.message.edit_text(
        f"📸 **Фото-дневник — {name}**\n\n"
        f"Сохранено фото-заметок: **{cnt}**.\n"
        f"Удобно отслеживать динамику (например, заживление или состояние зуба по датам).",
        reply_markup=kb,
        parse_mode="Markdown",
    )
    await callback.answer()


@router.callback_query(F.data == "add_photo")
async def cb_add_photo(callback: CallbackQuery, state: FSMContext):
    if not is_owner(callback.from_user.id):
        await callback.answer()
        return
    pet = get_active_pet()
    if not pet:
        await callback.answer()
        return

    await state.set_state(PetStates.photo_upload)
    await callback.message.edit_text(
        f"📸 **Новое фото для {pet[1]}**\n\nОтправь фотографию сюда:",
        reply_markup=back_home_kb(),
        parse_mode="Markdown",
    )
    await callback.answer()


@router.message(PetStates.photo_upload, F.photo)
async def msg_photo_upload(message: Message, state: FSMContext):
    if not is_owner(message.from_user.id):
        return
    best_photo = message.photo[-1]
    await state.update_data(photo_file_id=best_photo.file_id)
    await state.set_state(PetStates.photo_note)
    await message.answer(
        "Фото получено! Теперь напиши заметку (например, *сломанный зуб — день 7* или *без изменений*), либо отправь `-` если заметка не нужна:",
        parse_mode="Markdown",
    )


@router.message(PetStates.photo_upload)
async def msg_photo_not_photo(message: Message):
    if not is_owner(message.from_user.id):
        return
    await message.answer("Пожалуйста, отправь именно фотографию (картинку).")


@router.message(PetStates.photo_note)
async def msg_photo_note(message: Message, state: FSMContext):
    if not is_owner(message.from_user.id):
        return
    raw_note = (message.text or "").strip()
    note = "" if raw_note == "-" else raw_note

    data = await state.get_data()
    pet = get_active_pet()
    if not pet:
        await state.clear()
        return

    pet_id, name, _, _ = pet
    now_str = datetime.now().strftime("%d.%m.%Y %H:%M")

    conn = get_conn()
    cursor = conn.cursor()
    cursor.execute(
        "INSERT INTO pet_photos (pet_id, file_id, note, created_at) VALUES (?, ?, ?, ?)",
        (pet_id, data["photo_file_id"], note, now_str),
    )
    conn.commit()
    conn.close()

    await state.clear()
    await message.answer(f"✅ Фото сохранено в дневник питомца **{name}**!", parse_mode="Markdown")
    await render_home(message, edit=False)


@router.callback_query(F.data == "view_photos")
async def cb_view_photos(callback: CallbackQuery):
    if not is_owner(callback.from_user.id):
        await callback.answer()
        return
    pet = get_active_pet()
    if not pet:
        await callback.answer()
        return

    pet_id, name, _, _ = pet
    conn = get_conn()
    cursor = conn.cursor()
    cursor.execute(
        "SELECT file_id, note, created_at FROM pet_photos WHERE pet_id = ? ORDER BY id ASC",
        (pet_id,),
    )
    photos = cursor.fetchall()
    conn.close()

    await callback.answer()

    if not photos:
        await callback.message.answer(f"У питомца **{name}** пока нет фото в дневнике.", parse_mode="Markdown")
        return

    await callback.message.answer(f"🖼 **Хронология фото — {name}** (всего: {len(photos)}):", parse_mode="Markdown")
    for idx, (file_id, note, created_at) in enumerate(photos, start=1):
        caption = f"#{idx} • {created_at}"
        if note:
            caption += f"\n{note}"
        await callback.message.answer_photo(photo=file_id, caption=caption)

    await callback.message.answer("Навигация:", reply_markup=back_home_kb())


# ---------------- ФОНОВАЯ ПРОВЕРКА НАПОМИНАНИЙ ----------------

async def reminder_loop():
    while True:
        try:
            now = datetime.now()
            today_iso = now.date().isoformat()
            today_fmt = now.date().strftime("%d.%m.%Y")
            cur_time = now.strftime("%H:%M")
            cur_day = now.day

            conn = get_conn()
            cursor = conn.cursor()

            # Регулярные ежемесячные напоминания
            cursor.execute("""
                SELECT r.id, r.notify_time, r.title, r.last_sent_key, p.name
                FROM reminders r
                LEFT JOIN pets p ON r.pet_id = p.id
                WHERE r.kind = 'monthly' AND r.is_done = 0 AND r.day_of_month = ?
            """, (cur_day,))
            monthly_rows = cursor.fetchall()

            for r_id, n_time, title, last_key, p_name in monthly_rows:
                sent_key = f"{today_iso}"
                if last_key != sent_key and cur_time >= n_time:
                    pet_tag = f" ({p_name})" if p_name else ""
                    await bot.send_message(
                        ADMIN_ID,
                        f"⏰ **Напоминание{pet_tag}:**\n{title}",
                        parse_mode="Markdown",
                    )
                    cursor.execute("UPDATE reminders SET last_sent_key = ? WHERE id = ?", (sent_key, r_id))

            # Разовые напоминания на конкретную дату
            cursor.execute("""
                SELECT r.id, r.notify_time, r.title, r.last_sent_key, p.name
                FROM reminders r
                LEFT JOIN pets p ON r.pet_id = p.id
                WHERE r.kind = 'once' AND r.is_done = 0 AND r.target_date <= ?
            """, (today_iso,))
            once_rows = cursor.fetchall()

            for r_id, n_time, title, last_key, p_name in once_rows:
                sent_key = f"{today_iso}"
                if last_key != sent_key and cur_time >= n_time:
                    pet_tag = f" ({p_name})" if p_name else ""
                    await bot.send_message(
                        ADMIN_ID,
                        f"📌 **Напоминание на {today_fmt}{pet_tag}:**\n{title}",
                        parse_mode="Markdown",
                    )
                    cursor.execute("UPDATE reminders SET last_sent_key = ?, is_done = 1 WHERE id = ?", (sent_key, r_id))

            conn.commit()
            conn.close()
        except Exception as e:
            logging.error(f"Ошибка в reminder_loop: {e}")

        await asyncio.sleep(30)


# ---------------- ВЕБ-СЕРВЕР ДЛЯ RENDER FREE ----------------

async def handle_health(request):
    return web.Response(text="OK")


async def start_web_server():
    app = web.Application()
    app.router.add_get("/", handle_health)
    app.router.add_get("/health", handle_health)
    runner = web.AppRunner(app)
    await runner.setup()
    port = int(os.environ.get("PORT", 10000))
    site = web.TCPSite(runner, "0.0.0.0", port)
    await site.start()


async def main():
    dp = Dispatcher()
    dp.include_router(router)
    await bot.delete_webhook(drop_pending_updates=True)

    await start_web_server()
    asyncio.create_task(reminder_loop())
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())