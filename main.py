import asyncio
import logging
import os
import re
from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone

from fastapi import FastAPI, Request, HTTPException
from telegram import Update, ChatPermissions
from telegram.constants import ChatMemberStatus
from telegram.ext import (
    Application, CommandHandler, MessageHandler, ContextTypes, filters
)

TOKEN = os.environ["BOT_TOKEN"].strip()
PUBLIC_URL = os.environ["PUBLIC_URL"].rstrip("/")
WEBHOOK_SECRET = os.environ["WEBHOOK_SECRET"].strip()
WELCOME = os.getenv("WELCOME", "true").lower() == "true"
BLOCK_LINKS = os.getenv("BLOCK_LINKS", "false").lower() == "true"
MAX_WARNINGS = int(os.getenv("MAX_WARNINGS", "3"))
SPAM_LIMIT = int(os.getenv("SPAM_LIMIT", "6"))
SPAM_WINDOW = int(os.getenv("SPAM_WINDOW", "8"))

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("GroupGuardian")

bot_app = Application.builder().token(TOKEN).build()
api = FastAPI(title="GroupGuardian Telegram Bot")

# Temporary storage: resets when the free hosting instance restarts.
warnings = defaultdict(int)
recent_messages = defaultdict(deque)
chat_rules = {}

async def is_admin(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    if not update.effective_chat or not update.effective_user:
        return False
    try:
        member = await context.bot.get_chat_member(update.effective_chat.id, update.effective_user.id)
        return member.status in (ChatMemberStatus.ADMINISTRATOR, ChatMemberStatus.OWNER)
    except Exception:
        return False

async def require_admin(update, context):
    if not await is_admin(update, context):
        await update.effective_message.reply_text("⛔ این دستور فقط برای مدیران گروه است.")
        return False
    return True

def target_from_reply(update):
    msg = update.effective_message
    if msg and msg.reply_to_message and msg.reply_to_message.from_user:
        return msg.reply_to_message.from_user
    return None

async def start(update, context):
    await update.effective_message.reply_text(
        "سلام! من ربات مدیریت گروه هستم.\nبرای دیدن دستورها /help را بزنید."
    )

async def help_cmd(update, context):
    await update.effective_message.reply_text(
        "📋 دستورها:\n"
        "/rules — نمایش قوانین\n"
        "/setrules متن قوانین — تنظیم قوانین (مدیر)\n"
        "/warn — اخطار با ریپلای (مدیر)\n"
        "/warnings — شمارش اخطار با ریپلای\n"
        "/ban — مسدودسازی با ریپلای (مدیر)\n"
        "/unban شناسه — رفع مسدودیت (مدیر)\n"
        "/mute [دقیقه] — سکوت با ریپلای (مدیر؛ پیش‌فرض ۱۰ دقیقه)\n"
        "/unmute — رفع سکوت با ریپلای (مدیر)\n"
        "/lock و /unlock — قفل/بازکردن ارسال پیام (مدیر)\n\n"
        "برای عملکرد مدیریتی، ربات را مدیر گروه کنید و مجوزهای لازم را بدهید."
    )

async def rules_cmd(update, context):
    await update.effective_message.reply_text(
        f"📜 قوانین گروه:\n{chat_rules.get(update.effective_chat.id, 'هنوز قانونی ثبت نشده است.')}"
    )

async def setrules_cmd(update, context):
    if not await require_admin(update, context): return
    value = " ".join(context.args).strip()
    if not value:
        await update.effective_message.reply_text("روش استفاده: /setrules متن قوانین")
        return
    chat_rules[update.effective_chat.id] = value
    await update.effective_message.reply_text("✅ قوانین ثبت شد.")

async def warn_cmd(update, context):
    if not await require_admin(update, context): return
    target = target_from_reply(update)
    if not target:
        await update.effective_message.reply_text("روی پیام کاربر ریپلای کنید و /warn را بزنید.")
        return
    if target.is_bot:
        await update.effective_message.reply_text("به ربات‌ها اخطار نمی‌دهم.")
        return
    key = (update.effective_chat.id, target.id)
    warnings[key] += 1
    count = warnings[key]
    if count >= MAX_WARNINGS:
        try:
            until = datetime.now(timezone.utc) + timedelta(hours=1)
            await context.bot.restrict_chat_member(
                update.effective_chat.id, target.id,
                permissions=ChatPermissions(can_send_messages=False), until_date=until
            )
            warnings[key] = 0
            await update.effective_message.reply_text(
                f"⚠️ {target.mention_html()} به سقف اخطار رسید و یک ساعت محدود شد.",
                parse_mode="HTML"
            )
        except Exception as exc:
            log.warning("Auto restrict failed: %s", exc)
            await update.effective_message.reply_text(
                f"اخطار {count}/{MAX_WARNINGS} ثبت شد؛ محدودسازی انجام نشد. مجوز Restrict Members را بررسی کنید."
            )
    else:
        await update.effective_message.reply_text(
            f"⚠️ به {target.mention_html()} اخطار داده شد ({count}/{MAX_WARNINGS}).",
            parse_mode="HTML"
        )

async def warnings_cmd(update, context):
    target = target_from_reply(update)
    if not target:
        await update.effective_message.reply_text("روی پیام کاربر ریپلای کنید و /warnings را بزنید.")
        return
    await update.effective_message.reply_text(
        f"تعداد اخطارها: {warnings[(update.effective_chat.id, target.id)]}"
    )

async def ban_cmd(update, context):
    if not await require_admin(update, context): return
    target = target_from_reply(update)
    if not target:
        await update.effective_message.reply_text("روی پیام کاربر ریپلای کنید و /ban را بزنید.")
        return
    try:
        await context.bot.ban_chat_member(update.effective_chat.id, target.id)
        await update.effective_message.reply_text("🚫 کاربر مسدود شد.")
    except Exception as exc:
        log.warning("Ban failed: %s", exc)
        await update.effective_message.reply_text("مسدودسازی ناموفق بود؛ مجوزها و جایگاه مدیران را بررسی کنید.")

async def unban_cmd(update, context):
    if not await require_admin(update, context): return
    if not context.args or not context.args[0].isdigit():
        await update.effective_message.reply_text("روش استفاده: /unban شناسه_عددی")
        return
    try:
        await context.bot.unban_chat_member(update.effective_chat.id, int(context.args[0]))
        await update.effective_message.reply_text("✅ مسدودیت برداشته شد.")
    except Exception as exc:
        log.warning("Unban failed: %s", exc)
        await update.effective_message.reply_text("رفع مسدودیت ناموفق بود؛ شناسه و مجوزها را بررسی کنید.")

async def mute_cmd(update, context):
    if not await require_admin(update, context): return
    target = target_from_reply(update)
    if not target:
        await update.effective_message.reply_text("روی پیام کاربر ریپلای کنید و /mute [دقیقه] را بزنید.")
        return
    try:
        minutes = int(context.args[0]) if context.args else 10
        if not 1 <= minutes <= 10080: raise ValueError()
    except ValueError:
        await update.effective_message.reply_text("مدت باید بین ۱ تا ۱۰۰۸۰ دقیقه باشد.")
        return
    try:
        await context.bot.restrict_chat_member(
            update.effective_chat.id, target.id,
            permissions=ChatPermissions(can_send_messages=False),
            until_date=datetime.now(timezone.utc) + timedelta(minutes=minutes)
        )
        await update.effective_message.reply_text(f"🔇 کاربر برای {minutes} دقیقه محدود شد.")
    except Exception as exc:
        log.warning("Mute failed: %s", exc)
        await update.effective_message.reply_text("محدودسازی ناموفق بود؛ مجوز Restrict Members را بررسی کنید.")

async def unmute_cmd(update, context):
    if not await require_admin(update, context): return
    target = target_from_reply(update)
    if not target:
        await update.effective_message.reply_text("روی پیام کاربر ریپلای کنید و /unmute را بزنید.")
        return
    try:
        await context.bot.restrict_chat_member(
            update.effective_chat.id, target.id,
            permissions=ChatPermissions(
                can_send_messages=True, can_send_audios=True, can_send_documents=True,
                can_send_photos=True, can_send_videos=True, can_send_video_notes=True,
                can_send_voice_notes=True, can_send_polls=True, can_send_other_messages=True,
                can_add_web_page_previews=True
            )
        )
        await update.effective_message.reply_text("🔊 محدودیت برداشته شد.")
    except Exception as exc:
        log.warning("Unmute failed: %s", exc)
        await update.effective_message.reply_text("رفع محدودیت ناموفق بود؛ مجوزها را بررسی کنید.")

async def lock_cmd(update, context):
    if not await require_admin(update, context): return
    try:
        await context.bot.set_chat_permissions(
            update.effective_chat.id, permissions=ChatPermissions(can_send_messages=False)
        )
        await update.effective_message.reply_text("🔒 ارسال پیام اعضا بسته شد.")
    except Exception as exc:
        log.warning("Lock failed: %s", exc)
        await update.effective_message.reply_text("قفل گروه ناموفق بود؛ مجوزهای ربات را بررسی کنید.")

async def unlock_cmd(update, context):
    if not await require_admin(update, context): return
    try:
        await context.bot.set_chat_permissions(
            update.effective_chat.id,
            permissions=ChatPermissions(
                can_send_messages=True, can_send_audios=True, can_send_documents=True,
                can_send_photos=True, can_send_videos=True, can_send_video_notes=True,
                can_send_voice_notes=True, can_send_polls=True, can_send_other_messages=True,
                can_add_web_page_previews=True
            )
        )
        await update.effective_message.reply_text("🔓 ارسال پیام اعضا باز شد.")
    except Exception as exc:
        log.warning("Unlock failed: %s", exc)
        await update.effective_message.reply_text("بازکردن گروه ناموفق بود؛ مجوزهای ربات را بررسی کنید.")

async def welcome_new_members(update, context):
    if WELCOME:
        for user in update.effective_message.new_chat_members:
            if not user.is_bot:
                await update.effective_message.reply_text(
                    f"👋 خوش آمدی {user.mention_html()}!\nبرای دیدن قوانین /rules را بزن.",
                    parse_mode="HTML"
                )

async def moderation_filter(update, context):
    msg, user, chat = update.effective_message, update.effective_user, update.effective_chat
    if not msg or not user or user.is_bot or not chat: return
    try:
        member = await context.bot.get_chat_member(chat.id, user.id)
        if member.status in (ChatMemberStatus.ADMINISTRATOR, ChatMemberStatus.OWNER): return
    except Exception:
        pass

    now = datetime.now().timestamp()
    key = (chat.id, user.id)
    q = recent_messages[key]
    q.append(now)
    while q and now - q[0] > SPAM_WINDOW: q.popleft()
    if len(q) > SPAM_LIMIT:
        try:
            await msg.delete()
            await context.bot.restrict_chat_member(
                chat.id, user.id, permissions=ChatPermissions(can_send_messages=False),
                until_date=datetime.now(timezone.utc) + timedelta(minutes=2)
            )
            await context.bot.send_message(chat.id, "🚫 به دلیل پیام‌های پیاپی، کاربر برای ۲ دقیقه محدود شد.")
        except Exception as exc:
            log.warning("Spam moderation failed: %s", exc)
        return

    if BLOCK_LINKS:
        text = (msg.text or msg.caption or "").lower()
        if re.search(r"(https?://|www\\.|t\\.me/)", text):
            try:
                await msg.delete()
                await context.bot.send_message(chat.id, "🔗 ارسال لینک در این گروه مجاز نیست.")
            except Exception as exc:
                log.warning("Link deletion failed: %s", exc)

async def on_error(update, context):
    log.exception("Unhandled bot error", exc_info=context.error)

def register_handlers():
    bot_app.add_handler(CommandHandler("start", start))
    bot_app.add_handler(CommandHandler("help", help_cmd))
    bot_app.add_handler(CommandHandler("rules", rules_cmd))
    bot_app.add_handler(CommandHandler("setrules", setrules_cmd))
    bot_app.add_handler(CommandHandler("warn", warn_cmd))
    bot_app.add_handler(CommandHandler("warnings", warnings_cmd))
    bot_app.add_handler(CommandHandler("ban", ban_cmd))
    bot_app.add_handler(CommandHandler("unban", unban_cmd))
    bot_app.add_handler(CommandHandler("mute", mute_cmd))
    bot_app.add_handler(CommandHandler("unmute", unmute_cmd))
    bot_app.add_handler(CommandHandler("lock", lock_cmd))
    bot_app.add_handler(CommandHandler("unlock", unlock_cmd))
    bot_app.add_handler(MessageHandler(filters.ChatType.GROUPS & filters.StatusUpdate.NEW_CHAT_MEMBERS, welcome_new_members))
    bot_app.add_handler(MessageHandler(filters.ChatType.GROUPS & ~filters.COMMAND, moderation_filter))
    bot_app.add_error_handler(on_error)

@api.on_event("startup")
async def startup():
    register_handlers()
    await bot_app.initialize()
    await bot_app.start()
    await bot_app.bot.set_webhook(
        url=f"{PUBLIC_URL}/telegram/{WEBHOOK_SECRET}",
        secret_token=WEBHOOK_SECRET,
        allowed_updates=Update.ALL_TYPES,
        drop_pending_updates=True,
    )
    log.info("Webhook registered; bot is online.")

@api.on_event("shutdown")
async def shutdown():
    try:
        await bot_app.bot.delete_webhook()
        await bot_app.stop()
        await bot_app.shutdown()
    except Exception:
        log.exception("Shutdown cleanup failed")

@api.get("/")
async def home():
    return {"status": "ok", "service": "GroupGuardian"}

@api.post("/telegram/{secret}")
async def telegram_webhook(secret: str, request: Request):
    if secret != WEBHOOK_SECRET:
        raise HTTPException(status_code=403, detail="Forbidden")
    if request.headers.get("X-Telegram-Bot-Api-Secret-Token") != WEBHOOK_SECRET:
        raise HTTPException(status_code=403, detail="Invalid webhook token")
    data = await request.json()
    update = Update.de_json(data, bot_app.bot)
    await bot_app.update_queue.put(update)
    return {"ok": True}
