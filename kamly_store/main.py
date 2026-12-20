from __future__ import annotations

import asyncio
import logging
import os
import sys
from pathlib import Path

import asyncpg
from telegram import Update
from telegram.ext import (Application, ApplicationBuilder, CallbackQueryHandler, CommandHandler,
                          ContextTypes, MessageHandler, PreCheckoutQueryHandler, filters)

from . import admin_handlers, payment_handlers, user_handlers
from .config import Settings
from .db import Database
from .health_server import HealthServer
from .storage import SupabaseStorage


def configure_logging(level: str) -> None:
    logging.basicConfig(level=getattr(logging, level, logging.INFO),
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")


async def post_init(application: Application) -> None:
    db: Database = application.bot_data["db"]
    settings: Settings = application.bot_data["settings"]
    delay = 1
    attempt = 0
    while True:
        attempt += 1
        try:
            await db.connect()
            schema_path = Path(__file__).resolve().parent.parent / "schema.sql"
            await db.initialize(schema_path)
            await db.add_admins(settings.admin_ids, settings.owner_id)
            break
        except (OSError, asyncio.TimeoutError, asyncpg.PostgresConnectionError,
                asyncpg.CannotConnectNowError) as exc:
            await db.close()
            logging.getLogger(__name__).warning(
                "PostgreSQL unavailable; retry %s in %s seconds (%s)",
                attempt, delay, type(exc).__name__,
            )
            await asyncio.sleep(delay)
            delay = min(delay * 2, 60)
    application.bot_data["storage"] = SupabaseStorage(
        settings.supabase_url, settings.supabase_secret_key, settings.storage_bucket
    )
    health: HealthServer = application.bot_data["health_server"]
    health.mark_ready()
    logging.getLogger(__name__).info("KAMLY SHOP started; database schema is ready")


async def post_shutdown(application: Application) -> None:
    await application.bot_data["db"].close()
    storage = application.bot_data.get("storage")
    if storage is not None:
        await storage.close()
    health = application.bot_data.get("health_server")
    if health is not None:
        health.mark_not_ready()


async def error_handler(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    # Telegram request errors can contain Bot API URLs, so log only the exception type.
    logging.getLogger(__name__).error("Update failed with %s", type(context.error).__name__)


async def purchases_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await context.bot_data["db"].upsert_user(update.effective_user)
    await user_handlers.show_purchases(update, context, callback=False)


async def admin_panel_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await admin_handlers.admin_panel(update, context)


def build_application(settings: Settings, health: HealthServer) -> Application:
    application = (ApplicationBuilder().token(settings.bot_token).post_init(post_init)
                   .post_shutdown(post_shutdown).build())
    application.bot_data["db"] = Database(settings.database_url)
    application.bot_data["settings"] = settings
    application.bot_data["health_server"] = health
    application.bot_data["storage"] = None

    application.add_handler(CommandHandler("start", user_handlers.start))
    application.add_handler(CommandHandler("terms", user_handlers.terms))
    application.add_handler(CommandHandler("paysupport", user_handlers.payment_support))
    application.add_handler(CommandHandler("purchases", purchases_command))
    application.add_handler(CommandHandler("admin", admin_handlers.admin_panel))
    application.add_handler(CommandHandler("refund", payment_handlers.refund_command))

    application.add_handler(CallbackQueryHandler(user_handlers.choose_language, pattern=r"^(lang:|language$)"))
    application.add_handler(CallbackQueryHandler(user_handlers.home_callback, pattern=r"^home$"))
    application.add_handler(CallbackQueryHandler(user_handlers.shop, pattern=r"^shop$"))
    application.add_handler(CallbackQueryHandler(user_handlers.category, pattern=r"^cat:"))
    application.add_handler(CallbackQueryHandler(user_handlers.product_card, pattern=r"^item:"))
    application.add_handler(CallbackQueryHandler(user_handlers.orders, pattern=r"^orders$"))
    application.add_handler(CallbackQueryHandler(user_handlers.order_type, pattern=r"^ordertype:"))
    application.add_handler(CallbackQueryHandler(user_handlers.manual_purchase, pattern=r"^manual:"))
    application.add_handler(CallbackQueryHandler(payment_handlers.buy_with_stars, pattern=r"^pay:"))
    application.add_handler(CallbackQueryHandler(user_handlers.link_callback, pattern=r"^link:"))
    application.add_handler(CallbackQueryHandler(user_handlers.purchases, pattern=r"^purchases$"))
    application.add_handler(CallbackQueryHandler(user_handlers.redeliver_purchase, pattern=r"^get:"))

    application.add_handler(CallbackQueryHandler(admin_panel_callback, pattern=r"^admin$"))
    application.add_handler(CallbackQueryHandler(admin_handlers.admin_actions, pattern=r"^admin:"))
    application.add_handler(CallbackQueryHandler(admin_handlers.admin_new_category, pattern=r"^adminnew:"))
    application.add_handler(CallbackQueryHandler(admin_handlers.set_product_category, pattern=r"^admincategory:"))
    application.add_handler(CallbackQueryHandler(admin_handlers.list_product_callback, pattern=r"^adminprod:"))
    application.add_handler(CallbackQueryHandler(admin_handlers.edit_product_callback, pattern=r"^adminedit:"))
    application.add_handler(CallbackQueryHandler(admin_handlers.product_status_callback, pattern=r"^adminstatus:"))
    application.add_handler(CallbackQueryHandler(admin_handlers.file_upload_callback, pattern=r"^adminfile:"))
    application.add_handler(CallbackQueryHandler(admin_handlers.user_history_callback, pattern=r"^adminhistory:"))
    application.add_handler(CallbackQueryHandler(admin_handlers.discount_callback, pattern=r"^admindiscount:"))
    application.add_handler(CallbackQueryHandler(admin_handlers.broadcast_callback, pattern=r"^broadcast:"))

    application.add_handler(PreCheckoutQueryHandler(payment_handlers.pre_checkout))
    application.add_handler(MessageHandler(filters.SUCCESSFUL_PAYMENT, payment_handlers.successful_payment))
    application.add_handler(MessageHandler(filters.ALL & ~filters.COMMAND, admin_handlers.process_admin_message), group=1)
    application.add_error_handler(error_handler)
    return application


def main() -> int:
    try:
        settings = Settings.from_env()
    except (ValueError, OSError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    configure_logging(settings.log_level)
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    try:
        port = int(os.getenv("PORT", "10000"))
        if not 1 <= port <= 65535:
            raise ValueError
    except ValueError:
        print("PORT must be an integer between 1 and 65535.", file=sys.stderr)
        return 2
    health = HealthServer(port)
    try:
        health.start()
        build_application(settings, health).run_polling(
            allowed_updates=Update.ALL_TYPES,
            drop_pending_updates=False,
            bootstrap_retries=-1,
        )
    finally:
        health.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
