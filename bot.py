import asyncio
import logging
import os
import re
from datetime import datetime, timedelta
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.jobstores.memory import MemoryJobStore
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    Application,
    CommandHandler,
    MessageHandler,
    CallbackQueryHandler,
    ContextTypes,
    filters,
    ConversationHandler,
)

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO
)
logger = logging.getLogger(__name__)

BOT_TOKEN = os.environ.get("BOT_TOKEN")
if not BOT_TOKEN:
    raise ValueError("BOT_TOKEN не установлен в переменных окружения!")

# Состояния разговора
WAITING_TARGET = 1
WAITING_MESSAGE = 2
WAITING_DELAY = 3
CONFIRM = 4

# Временное хранилище данных пользователей
user_data_store = {}

scheduler = AsyncIOScheduler(jobstores={"default": MemoryJobStore()})


def parse_delay(text: str) -> int | None:
    """
    Парсит строку задержки в секунды.
    Форматы: '5м', '2ч', '1д', '30с', '1ч30м', '90' (секунды)
    """
    text = text.strip().lower()
    total_seconds = 0
    pattern = re.findall(r"(\d+)\s*([сдмчhmsdhm]?)", text)
    found = False

    units = {
        "с": 1, "s": 1,
        "м": 60, "m": 60,
        "ч": 3600, "h": 3600,
        "д": 86400, "d": 86400,
    }

    for amount, unit in pattern:
        if not amount:
            continue
        if not unit:
            # Если только число — считаем минуты
            total_seconds += int(amount) * 60
            found = True
        elif unit in units:
            total_seconds += int(amount) * units[unit]
            found = True

    return total_seconds if found and total_seconds > 0 else None


async def send_scheduled_message(bot, chat_id: int | str, text: str, sender_id: int, job_id: str):
    """Отправляет запланированное сообщение."""
    try:
        await bot.send_message(chat_id=chat_id, text=text)
        await bot.send_message(
            chat_id=sender_id,
            text=f"✅ Сообщение успешно отправлено!"
        )
        logger.info(f"Сообщение отправлено в {chat_id} от пользователя {sender_id}")
    except Exception as e:
        logger.error(f"Ошибка при отправке сообщения: {e}")
        try:
            await bot.send_message(
                chat_id=sender_id,
                text=f"❌ Не удалось отправить сообщение.\nОшибка: {e}\n\nПроверь, что бот добавлен в нужный чат/канал и имеет права на отправку сообщений."
            )
        except Exception:
            pass


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Стартовое сообщение."""
    text = (
        "👋 Привет! Я бот для отложенных оповещений.\n\n"
        "Ты можешь отправить сообщение в любой чат, канал или личку — через нужное время.\n\n"
        "📌 *Как пользоваться:*\n"
        "1. Напиши /new — начнём создавать оповещение\n"
        "2. Укажи куда отправить (ID чата или перешли сообщение оттуда)\n"
        "3. Напиши текст сообщения\n"
        "4. Укажи через сколько отправить\n\n"
        "📋 *Другие команды:*\n"
        "/list — список запланированных сообщений\n"
        "/cancel — отменить последнее действие\n\n"
        "💡 *Чтобы отправить в чат или канал* — сначала добавь меня туда как администратора!"
    )
    await update.message.reply_text(text, parse_mode="Markdown")


async def new_notification(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Начало создания нового оповещения."""
    user_id = update.effective_user.id
    user_data_store[user_id] = {}

    text = (
        "📍 *Шаг 1 из 3 — Куда отправить?*\n\n"
        "Отправь мне одно из:\n"
        "• *ID чата/канала* — например `-1001234567890`\n"
        "• *@username* канала — например `@mychannel`\n"
        "• Перешли любое сообщение из нужного чата\n\n"
        "Чтобы узнать ID чата — перешли любое сообщение оттуда сюда, я сам его определю.\n\n"
        "_Отправь /cancel для отмены_"
    )
    await update.message.reply_text(text, parse_mode="Markdown")
    return WAITING_TARGET


async def receive_target(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Получаем цель — куда отправить."""
    user_id = update.effective_user.id
    msg = update.message

    target_id = None
    target_display = None

    # Если переслано сообщение
    if msg.forward_from_chat:
        target_id = msg.forward_from_chat.id
        target_display = msg.forward_from_chat.title or str(target_id)
    elif msg.forward_from:
        target_id = msg.forward_from.id
        target_display = msg.forward_from.full_name or str(target_id)
    else:
        # Пробуем распарсить текст
        raw = msg.text.strip()
        if raw.startswith("@"):
            target_id = raw
            target_display = raw
        else:
            try:
                target_id = int(raw)
                target_display = str(target_id)
            except ValueError:
                await msg.reply_text(
                    "❌ Не понял куда отправлять.\n\n"
                    "Отправь ID чата (число), @username канала, или перешли сообщение оттуда."
                )
                return WAITING_TARGET

    user_data_store[user_id]["target_id"] = target_id
    user_data_store[user_id]["target_display"] = target_display

    text = (
        f"✅ Цель: *{target_display}*\n\n"
        f"✏️ *Шаг 2 из 3 — Текст сообщения*\n\n"
        f"Напиши текст, который нужно отправить:"
    )
    await msg.reply_text(text, parse_mode="Markdown")
    return WAITING_MESSAGE


async def receive_message_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Получаем текст сообщения."""
    user_id = update.effective_user.id
    user_data_store[user_id]["message_text"] = update.message.text

    text = (
        "⏰ *Шаг 3 из 3 — Через сколько отправить?*\n\n"
        "Напиши задержку в любом формате:\n"
        "• `30с` — через 30 секунд\n"
        "• `5м` — через 5 минут\n"
        "• `2ч` — через 2 часа\n"
        "• `1д` — через 1 день\n"
        "• `1ч30м` — через 1 час 30 минут\n"
        "• `10` — через 10 минут (просто число = минуты)"
    )
    await update.message.reply_text(text, parse_mode="Markdown")
    return WAITING_DELAY


async def receive_delay(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Получаем задержку и показываем подтверждение."""
    user_id = update.effective_user.id
    delay_seconds = parse_delay(update.message.text)

    if delay_seconds is None:
        await update.message.reply_text(
            "❌ Не понял формат времени.\n\n"
            "Примеры: `5м`, `2ч`, `1д`, `30с`, `1ч30м`, `10` (минуты)",
            parse_mode="Markdown"
        )
        return WAITING_DELAY

    user_data_store[user_id]["delay_seconds"] = delay_seconds

    data = user_data_store[user_id]
    send_at = datetime.now() + timedelta(seconds=delay_seconds)

    # Форматируем задержку для отображения
    def format_delay(secs):
        parts = []
        if secs >= 86400:
            parts.append(f"{secs // 86400}д")
            secs %= 86400
        if secs >= 3600:
            parts.append(f"{secs // 3600}ч")
            secs %= 3600
        if secs >= 60:
            parts.append(f"{secs // 60}м")
            secs %= 60
        if secs > 0:
            parts.append(f"{secs}с")
        return " ".join(parts) if parts else "0с"

    delay_str = format_delay(delay_seconds)

    msg_preview = data["message_text"]
    if len(msg_preview) > 200:
        msg_preview = msg_preview[:200] + "..."

    text = (
        f"📋 *Подтверди отправку:*\n\n"
        f"📍 Куда: `{data['target_display']}`\n"
        f"⏰ Через: *{delay_str}*\n"
        f"🕐 Время отправки: `{send_at.strftime('%d.%m.%Y %H:%M:%S')}`\n\n"
        f"💬 *Сообщение:*\n{msg_preview}"
    )

    keyboard = InlineKeyboardMarkup([
        [
            InlineKeyboardButton("✅ Запланировать", callback_data="confirm"),
            InlineKeyboardButton("❌ Отмена", callback_data="cancel"),
        ]
    ])

    await update.message.reply_text(text, parse_mode="Markdown", reply_markup=keyboard)
    return CONFIRM


async def confirm_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Подтверждение или отмена создания оповещения."""
    query = update.callback_query
    await query.answer()
    user_id = update.effective_user.id

    if query.data == "cancel":
        user_data_store.pop(user_id, None)
        await query.edit_message_text("❌ Отменено.")
        return ConversationHandler.END

    data = user_data_store.get(user_id)
    if not data:
        await query.edit_message_text("❌ Что-то пошло не так. Начни заново с /new")
        return ConversationHandler.END

    # Создаём задачу в планировщике
    send_at = datetime.now() + timedelta(seconds=data["delay_seconds"])
    job_id = f"notify_{user_id}_{int(send_at.timestamp())}"

    scheduler.add_job(
        send_scheduled_message,
        "date",
        run_date=send_at,
        args=[context.bot, data["target_id"], data["message_text"], user_id, job_id],
        id=job_id,
        replace_existing=True,
    )

    def format_delay(secs):
        parts = []
        if secs >= 86400:
            parts.append(f"{secs // 86400}д")
            secs %= 86400
        if secs >= 3600:
            parts.append(f"{secs // 3600}ч")
            secs %= 3600
        if secs >= 60:
            parts.append(f"{secs // 60}м")
            secs %= 60
        if secs > 0:
            parts.append(f"{secs}с")
        return " ".join(parts) if parts else "0с"

    delay_str = format_delay(data["delay_seconds"])

    await query.edit_message_text(
        f"✅ *Запланировано!*\n\n"
        f"📍 Куда: `{data['target_display']}`\n"
        f"⏰ Через: *{delay_str}*\n"
        f"🕐 Отправка: `{send_at.strftime('%d.%m.%Y %H:%M:%S')}`\n\n"
        f"Я уведомлю тебя когда сообщение будет отправлено.\n\n"
        f"Создать ещё: /new",
        parse_mode="Markdown"
    )

    user_data_store.pop(user_id, None)
    return ConversationHandler.END


async def list_notifications(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Список запланированных сообщений."""
    jobs = scheduler.get_jobs()

    if not jobs:
        await update.message.reply_text(
            "📭 Нет запланированных сообщений.\n\nСоздай новое: /new"
        )
        return

    text = f"📅 *Запланировано: {len(jobs)}*\n\n"
    for i, job in enumerate(jobs[:10], 1):
        run_time = job.next_run_time
        if run_time:
            time_str = run_time.strftime("%d.%m.%Y %H:%M:%S")
        else:
            time_str = "неизвестно"
        text += f"{i}. ⏰ `{time_str}` — ID: `{job.id}`\n"

    if len(jobs) > 10:
        text += f"\n...и ещё {len(jobs) - 10}"

    await update.message.reply_text(text, parse_mode="Markdown")


async def cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Отмена текущего диалога."""
    user_id = update.effective_user.id
    user_data_store.pop(user_id, None)
    await update.message.reply_text("❌ Отменено. Начни заново: /new")
    return ConversationHandler.END


async def handle_group_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Показываем ID чата когда бот упомянут в группе."""
    if update.message and update.message.text and f"@{context.bot.username}" in update.message.text:
        chat = update.effective_chat
        await update.message.reply_text(
            f"💬 ID этого чата: `{chat.id}`\n"
            f"Используй его в /new чтобы отправить сюда сообщение.",
            parse_mode="Markdown"
        )


def main():
    app = Application.builder().token(BOT_TOKEN).build()

    conv_handler = ConversationHandler(
        entry_points=[CommandHandler("new", new_notification)],
        states={
            WAITING_TARGET: [MessageHandler(filters.ALL & ~filters.COMMAND, receive_target)],
            WAITING_MESSAGE: [MessageHandler(filters.TEXT & ~filters.COMMAND, receive_message_text)],
            WAITING_DELAY: [MessageHandler(filters.TEXT & ~filters.COMMAND, receive_delay)],
            CONFIRM: [CallbackQueryHandler(confirm_handler, pattern="^(confirm|cancel)$")],
        },
        fallbacks=[CommandHandler("cancel", cancel)],
    )

    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("list", list_notifications))
    app.add_handler(conv_handler)
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_group_message))

    scheduler.start()
    logger.info("Бот запущен!")
    app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()
