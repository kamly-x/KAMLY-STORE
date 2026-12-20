from __future__ import annotations

import logging
from uuid import UUID

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, LabeledPrice, Update
from telegram.error import TelegramError
from telegram.ext import ContextTypes

from .i18n import tr
from .user_handlers import deliver_file, show_screen

logger = logging.getLogger(__name__)


async def buy_with_stars(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    db = context.bot_data["db"]
    language = await db.get_user_language(update.effective_user.id)
    payment_id = None
    try:
        product_id = UUID(query.data.split(":", 1)[1])
        product = await db.get_product(product_id)
        if (not product or product["status"] != "published" or not product["delivery_file_id"]
                or not product["storage_key"] or not product["price_stars"]):
            keyboard = InlineKeyboardMarkup([[InlineKeyboardButton(tr(language, "back_home"), callback_data="home")]])
            await show_screen(update, context, tr(language, "payment_invalid"), keyboard)
            return
        payment_id = await db.create_payment_intent(product, update.effective_user.id, language)
        await context.bot.send_invoice(
            chat_id=update.effective_user.id,
            title=product["title"][:32],
            description=(product["description"] or product["title"])[:255],
            payload=f"ks:{payment_id}",
            currency="XTR",
            prices=[LabeledPrice(product["title"][:32], product["discount_price_stars"] or product["price_stars"])],
        )
    except (ValueError, TelegramError) as exc:
        if payment_id:
            await db.fail_payment_intent(payment_id)
        logger.error("Could not create Telegram Stars invoice (%s)", type(exc).__name__)
        keyboard = InlineKeyboardMarkup([[InlineKeyboardButton(tr(language, "back_home"), callback_data="home")]])
        await show_screen(update, context, tr(language, "payment_unavailable"), keyboard)
        return
    except Exception as exc:
        if payment_id:
            await db.fail_payment_intent(payment_id)
        logger.error("Could not prepare Stars invoice (%s)", type(exc).__name__)
        keyboard = InlineKeyboardMarkup([[InlineKeyboardButton(tr(language, "back_home"), callback_data="home")]])
        await show_screen(update, context, tr(language, "payment_unavailable"), keyboard)
        return


async def pre_checkout(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.pre_checkout_query
    try:
        valid = await context.bot_data["db"].validate_precheckout(
            query.invoice_payload, query.from_user.id, query.total_amount, query.currency
        )
    except Exception as exc:
        logger.error("Could not validate Telegram pre-checkout (%s)", type(exc).__name__)
        valid = False
    language = await context.bot_data["db"].get_user_language(query.from_user.id)
    if valid:
        await query.answer(ok=True)
    else:
        await query.answer(ok=False, error_message=tr(language, "payment_invalid"))


async def successful_payment(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    payment = message.successful_payment
    user_id = update.effective_user.id
    db, settings = context.bot_data["db"], context.bot_data["settings"]
    try:
        purchase_id, snapshot, is_new = await db.complete_payment(
            payment.invoice_payload, user_id, payment.telegram_payment_charge_id,
            payment.provider_payment_charge_id, payment.total_amount, payment.currency,
        )
    except Exception as exc:
        logger.error("Could not persist successful Telegram Stars payment (%s)", type(exc).__name__)
        await message.reply_text(tr(await db.get_user_language(user_id), "delivery_failed"))
        return
    if not purchase_id or not snapshot:
        logger.error("Received successful payment update that did not match a stored invoice")
        await message.reply_text(tr(await db.get_user_language(user_id), "payment_invalid"))
        return
    # A repeated Telegram update is acknowledged by the durable unique charge record, but never re-sends.
    if not is_new:
        return
    language = await db.get_user_language(user_id)
    await deliver_file(context, purchase_id, snapshot, user_id, language, settings)


async def refund_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    db, _ = context.bot_data["db"], context.bot_data["settings"]
    user = update.effective_user
    if not await db.is_admin(user.id):
        await update.effective_message.reply_text(tr(await db.get_user_language(user.id), "admin_only"))
        return
    language = await db.get_user_language(user.id)
    if len(context.args) != 2 or not context.args[0].isdigit():
        await update.effective_message.reply_text(tr(language, "refund_usage"))
        return
    target_user_id = int(context.args[0])
    charge_id = context.args[1].strip()
    owner = await db.payment_owner(charge_id)
    if owner != target_user_id:
        await update.effective_message.reply_text(tr(language, "refund_not_found"))
        return
    try:
        await context.bot.refund_star_payment(target_user_id, charge_id)
        await db.record_refund(charge_id)
        await update.effective_message.reply_text(tr(language, "refund_success"))
    except TelegramError as exc:
        logger.error("Telegram Stars refund failed (%s)", type(exc).__name__)
        await update.effective_message.reply_text(tr(language, "refund_failed"))
