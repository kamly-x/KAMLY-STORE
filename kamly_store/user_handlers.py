from __future__ import annotations

import html
import logging
from pathlib import Path
from urllib.parse import quote
from uuid import UUID, uuid4

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, InputMediaPhoto, InputMediaVideo, Update
from telegram.constants import ParseMode
from telegram.error import BadRequest, TelegramError
from telegram.ext import ContextTypes

from .i18n import tr
from .storage import StorageError

logger = logging.getLogger(__name__)
CATEGORIES = ("xml", "packs", "animations")
ORDER_TYPES = ("edit", "xml", "animation")


def _services(context: ContextTypes.DEFAULT_TYPE):
    return context.bot_data["db"], context.bot_data["settings"]


async def _notify_admins(context: ContextTypes.DEFAULT_TYPE, settings) -> None:
    db = context.bot_data["db"]
    for admin_id in settings.admin_ids:
        try:
            language = await db.get_user_language(admin_id)
            await context.bot.send_message(admin_id, tr(language, "admin_owner_missing"))
        except TelegramError:
            logger.warning("Could not notify an admin about missing OWNER_USERNAME")


def _language_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[InlineKeyboardButton("🇷🇺 Русский", callback_data="lang:ru"),
                                  InlineKeyboardButton("🇬🇧 English", callback_data="lang:en")]])


def _home_keyboard(language: str, settings) -> InlineKeyboardMarkup:
    rows = [
        [InlineKeyboardButton(tr(language, "shop"), callback_data="shop"),
         InlineKeyboardButton(tr(language, "orders"), callback_data="orders")],
        [InlineKeyboardButton(tr(language, "channel"), url=settings.channel_url)
         if settings.channel_url else InlineKeyboardButton(tr(language, "channel"), callback_data="link:channel")],
        [InlineKeyboardButton(tr(language, "community"), url=settings.community_url)
         if settings.community_url else InlineKeyboardButton(tr(language, "community"), callback_data="link:community")],
        [InlineKeyboardButton(tr(language, "purchases"), callback_data="purchases"),
         InlineKeyboardButton(tr(language, "language"), callback_data="language")],
    ]
    return InlineKeyboardMarkup(rows)


def _is_media_message(message) -> bool:
    return bool(message.photo or message.video or message.animation or message.document or message.audio)


async def _delete_replaced_message(message) -> None:
    try:
        await message.delete()
    except TelegramError:
        # If Telegram won't delete an old screen, at least remove its stale buttons.
        try:
            await message.edit_reply_markup(reply_markup=None)
        except TelegramError:
            logger.debug("Could not remove replaced screen or its buttons")


async def show_screen(update: Update, context: ContextTypes.DEFAULT_TYPE, text: str,
                      keyboard: InlineKeyboardMarkup | None = None, *, photo: str = "",
                      media=None, parse_mode: ParseMode | None = None) -> None:
    """Render a navigation screen in place when possible, replacing it only across media types."""
    if photo:
        photo_path = Path(photo)
        if photo_path.is_file():
            with photo_path.open("rb") as photo_file:
                await _render_screen(update, context, text, keyboard,
                                     media=InputMediaPhoto(photo_file, caption=text, parse_mode=parse_mode),
                                     parse_mode=parse_mode)
            return
        media = InputMediaPhoto(photo, caption=text, parse_mode=parse_mode)
    await _render_screen(update, context, text, keyboard, media=media, parse_mode=parse_mode)


async def _render_screen(update: Update, context: ContextTypes.DEFAULT_TYPE, text: str,
                         keyboard: InlineKeyboardMarkup | None = None, *, media=None,
                         parse_mode: ParseMode | None = None) -> None:
    """Apply a prepared screen while keeping local upload handles open in the caller."""
    query = update.callback_query
    message = query.message if query else None

    if message is None:
        target = update.effective_message
        if media:
            try:
                if isinstance(media, InputMediaVideo):
                    await target.reply_video(media.media, caption=media.caption, parse_mode=media.parse_mode,
                                             reply_markup=keyboard)
                else:
                    await target.reply_photo(media.media, caption=media.caption, parse_mode=media.parse_mode,
                                             reply_markup=keyboard)
            except TelegramError:
                logger.warning("Could not send screen media; showing text fallback")
                await target.reply_text(text, reply_markup=keyboard, parse_mode=parse_mode)
        else:
            await target.reply_text(text, reply_markup=keyboard, parse_mode=parse_mode)
        return

    try:
        if media:
            await message.edit_media(media=media, reply_markup=keyboard)
            return
        if not media and not _is_media_message(message):
            await message.edit_text(text, reply_markup=keyboard, parse_mode=parse_mode)
            return
    except BadRequest as exc:
        # Repeated taps may produce this response when the screen already matches.
        if "message is not modified" in str(exc).casefold():
            return
        logger.debug("Telegram rejected an in-place screen edit; replacing the screen")

    # Telegram cannot turn a media message into plain text via edit. Send the replacement
    # first, then remove the old screen where Telegram permits it.
    if media:
        try:
            if isinstance(media, InputMediaVideo):
                await context.bot.send_video(message.chat_id, media.media, caption=media.caption,
                                             parse_mode=media.parse_mode, reply_markup=keyboard)
            else:
                await context.bot.send_photo(message.chat_id, media.media, caption=media.caption,
                                             parse_mode=media.parse_mode, reply_markup=keyboard)
        except TelegramError:
            logger.warning("Could not replace screen with media; showing text fallback")
            await context.bot.send_message(message.chat_id, text, reply_markup=keyboard, parse_mode=parse_mode)
    else:
        await context.bot.send_message(message.chat_id, text, reply_markup=keyboard, parse_mode=parse_mode)
    await _delete_replaced_message(message)


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    db, settings = _services(context)
    user = update.effective_user
    language = await db.upsert_user(user)
    await db.mark_user_started(user.id)
    if not await db.language_selected(user.id):
        await show_screen(update, context, tr(language, "choose_language"), _language_keyboard())
        return
    await show_home(update, context, language)


async def show_home(update: Update, context: ContextTypes.DEFAULT_TYPE, language: str | None = None) -> None:
    db, settings = _services(context)
    if language is None:
        language = await db.get_user_language(update.effective_user.id)
    await show_screen(update, context, tr(language, "home"), _home_keyboard(language, settings),
                      photo=settings.home_photo)


async def choose_language(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    if query.data.startswith("lang:"):
        language = query.data.split(":", 1)[1]
        await context.bot_data["db"].set_language(update.effective_user.id, language)
        await show_home(update, context, language)
    else:
        await show_screen(update, context,
                          tr(await context.bot_data["db"].get_user_language(update.effective_user.id), "choose_language"),
                          _language_keyboard())


async def shop(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    db, settings = _services(context)
    language = await db.get_user_language(update.effective_user.id)
    keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton(tr(language, key), callback_data=f"cat:{category}")]
        for key, category in zip(("xml", "packs", "animations"), CATEGORIES)
    ] + [[InlineKeyboardButton(tr(language, "back_home"), callback_data="home")]])
    description = settings.shop_description_ru if language == "ru" else settings.shop_description_en
    await show_screen(update, context, description or tr(language, "shop_intro"), keyboard,
                      photo=settings.shop_photo)


async def category(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    db, _ = _services(context)
    _, category_name = query.data.split(":", 1)
    if category_name not in CATEGORIES:
        return
    language = await db.get_user_language(update.effective_user.id)
    products = await db.list_products(category_name)
    if not products:
        keyboard = InlineKeyboardMarkup([[InlineKeyboardButton(tr(language, "back"), callback_data="shop")]])
        await show_screen(update, context, tr(language, "empty"), keyboard)
        return
    rows = [[InlineKeyboardButton(f"{p['title']} · {p['discount_price_stars'] or p['price_stars']} ⭐", callback_data=f"item:{category_name}:{i}:open")]
            for i, p in enumerate(products)]
    rows.append([InlineKeyboardButton(tr(language, "back"), callback_data="shop")])
    await show_screen(update, context, tr(language, "category_products"), InlineKeyboardMarkup(rows))


def _card_text(product, index: int, total: int, language: str) -> str:
    description = html.escape((product["description"] or "")[:700])
    sale_price = product["discount_price_stars"]
    if sale_price:
        return tr(language, "card_discount", title=html.escape(product["title"]), description=description,
                  old_price=product["price_stars"], price=sale_price,
                  reason=html.escape(product["discount_reason"] or ""), number=index + 1, total=total)
    return tr(language, "card", title=html.escape(product["title"]), description=description,
              price=product["price_stars"], number=index + 1, total=total)


def _product_keyboard(product, category_name: str, index: int, total: int, language: str) -> InlineKeyboardMarkup:
    product_id = str(product["id"])
    nav = []
    if index > 0:
        nav.append(InlineKeyboardButton(tr(language, "prev"), callback_data=f"item:{category_name}:{index-1}:nav"))
    if index < total - 1:
        nav.append(InlineKeyboardButton(tr(language, "next"), callback_data=f"item:{category_name}:{index+1}:nav"))
    rows = [nav] if nav else []
    rows.append([InlineKeyboardButton(tr(language, "buy_manual"), callback_data=f"manual:{product_id}"),
                 InlineKeyboardButton(tr(language, "buy_stars", price=product["discount_price_stars"] or product["price_stars"]), callback_data=f"pay:{product_id}")])
    rows.append([InlineKeyboardButton(tr(language, "back"), callback_data=f"cat:{category_name}")])
    return InlineKeyboardMarkup(rows)


async def _show_product(update: Update, context: ContextTypes.DEFAULT_TYPE, category_name: str, index: int,
                        *, count_view: bool = False) -> None:
    db, _ = _services(context)
    language = await db.get_user_language(update.effective_user.id)
    products = await db.list_products(category_name)
    if not products:
        text = tr(language, "empty")
        keyboard = InlineKeyboardMarkup([[InlineKeyboardButton(tr(language, "back"), callback_data="shop")]])
        await show_screen(update, context, text, keyboard)
        return
    index = max(0, min(index, len(products) - 1))
    product = products[index]
    if count_view:
        await db.record_product_view(product["id"], update.effective_user.id)
    caption = _card_text(product, index, len(products), language)
    keyboard = _product_keyboard(product, category_name, index, len(products), language)
    media_id, media_type = product["preview_file_id"], product["preview_type"]
    preview = None
    if media_id and media_type == "photo":
        preview = InputMediaPhoto(media_id, caption=caption, parse_mode=ParseMode.HTML)
    elif media_id and media_type == "video":
        preview = InputMediaVideo(media_id, caption=caption, parse_mode=ParseMode.HTML)
    await show_screen(update, context, caption, keyboard, media=preview, parse_mode=ParseMode.HTML)


async def product_card(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    _, category_name, raw_index, mode = query.data.split(":")
    await _show_product(update, context, category_name, int(raw_index), count_view=mode == "open")


async def orders(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    db, settings = _services(context)
    language = await db.get_user_language(update.effective_user.id)
    rows = [
        [InlineKeyboardButton(tr(language, "order_edit"), callback_data="ordertype:edit")],
        [InlineKeyboardButton(tr(language, "order_xml"), callback_data="ordertype:xml")],
        [InlineKeyboardButton(tr(language, "order_animation"), callback_data="ordertype:animation")],
        [InlineKeyboardButton(tr(language, "back_home"), callback_data="home")],
    ]
    description = settings.orders_description_ru if language == "ru" else settings.orders_description_en
    await show_screen(update, context, description or tr(language, "orders_intro"),
                      InlineKeyboardMarkup(rows), photo=settings.orders_photo)


async def order_type(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    db, settings = _services(context)
    language = await db.get_user_language(update.effective_user.id)
    kind = query.data.split(":", 1)[1]
    if kind not in ORDER_TYPES:
        return
    message_key = {"edit": "ask_edit", "xml": "ask_xml", "animation": "ask_animation"}[kind]
    await db.track_order_intent(update.effective_user.id, kind, language)
    if not settings.owner_username:
        logger.error("Manual order requested but OWNER_USERNAME is not configured")
        await _notify_admins(context, settings)
        keyboard = InlineKeyboardMarkup([[InlineKeyboardButton(tr(language, "back_home"), callback_data="home")]])
        await show_screen(update, context, tr(language, "manual_missing"), keyboard)
        return
    url = f"https://t.me/{quote(settings.owner_username)}?text={quote(tr(language, message_key))}"
    keyboard = InlineKeyboardMarkup([[InlineKeyboardButton("@" + settings.owner_username, url=url)],
                                     [InlineKeyboardButton(tr(language, "back_home"), callback_data="home")]])
    await show_screen(update, context, tr(language, "orders_intro"), keyboard)


async def manual_purchase(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    db, settings = _services(context)
    language = await db.get_user_language(update.effective_user.id)
    product_id = UUID(query.data.split(":", 1)[1])
    product = await db.get_product(product_id)
    if not product or product["status"] != "published":
        keyboard = InlineKeyboardMarkup([[InlineKeyboardButton(tr(language, "back_home"), callback_data="home")]])
        await show_screen(update, context, tr(language, "product_missing"), keyboard)
        return
    if not settings.owner_username:
        logger.error("Manual purchase requested but OWNER_USERNAME is not configured")
        await _notify_admins(context, settings)
        keyboard = InlineKeyboardMarkup([[InlineKeyboardButton(tr(language, "back_home"), callback_data="home")]])
        await show_screen(update, context, tr(language, "manual_missing"), keyboard)
        return
    await db.track_order_intent(update.effective_user.id, f"manual_product:{product_id}", language)
    text = tr(language, "manual_product", title=product["title"])
    url = f"https://t.me/{quote(settings.owner_username)}?text={quote(text)}"
    await show_screen(update, context, "@" + settings.owner_username, InlineKeyboardMarkup(
        [[InlineKeyboardButton(tr(language, "buy_manual"), url=url)],
         [InlineKeyboardButton(tr(language, "back_home"), callback_data="home")]]))


async def link_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    db, settings = _services(context)
    language = await db.get_user_language(update.effective_user.id)
    link = settings.channel_url if query.data.endswith("channel") else settings.community_url
    keyboard = InlineKeyboardMarkup([[InlineKeyboardButton(tr(language, "back_home"), callback_data="home")]])
    if link:
        await show_screen(update, context, link, keyboard)
    else:
        await show_screen(update, context, tr(language, "link_missing"), keyboard)


async def home_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.callback_query.answer()
    await show_home(update, context)


async def purchases(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    await show_purchases(update, context, callback=True)


async def show_purchases(update: Update, context: ContextTypes.DEFAULT_TYPE, *, callback: bool) -> None:
    db, _ = _services(context)
    language = await db.get_user_language(update.effective_user.id)
    rows = []
    for purchase in await db.list_purchases(update.effective_user.id):
        snapshot = purchase["product_snapshot"]
        title = snapshot.get("title", "Product")
        rows.append([InlineKeyboardButton(f"{title} · {purchase['amount_stars']} ⭐",
                                          callback_data=f"get:{purchase['id']}")])
    rows.append([InlineKeyboardButton(tr(language, "back_home"), callback_data="home")])
    text = tr(language, "no_purchases") if len(rows) == 1 else tr(language, "purchase_list")
    await show_screen(update, context, text, InlineKeyboardMarkup(rows))


async def redeliver_purchase(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    db, settings = _services(context)
    language = await db.get_user_language(update.effective_user.id)
    try:
        purchase_id = UUID(query.data.split(":", 1)[1])
    except ValueError:
        keyboard = InlineKeyboardMarkup([[InlineKeyboardButton(tr(language, "back_home"), callback_data="home")]])
        await show_screen(update, context, tr(language, "order_not_found"), keyboard)
        return
    purchase = await db.get_purchase(purchase_id, update.effective_user.id)
    if not purchase:
        keyboard = InlineKeyboardMarkup([[InlineKeyboardButton(tr(language, "back_home"), callback_data="home")]])
        await show_screen(update, context, tr(language, "order_not_found"), keyboard)
        return
    await deliver_file(context, purchase_id, purchase["product_snapshot"], update.effective_user.id, language, settings,
                       purchase["delivery_status"] == "delivered")


async def deliver_file(context: ContextTypes.DEFAULT_TYPE, purchase_id: UUID | None, snapshot: dict,
                       user_id: int, language: str, settings, already_delivered: bool = False) -> bool:
    file_id, file_type = snapshot.get("delivery_file_id"), snapshot.get("delivery_type")
    storage_key = snapshot.get("storage_key")
    storage_path = snapshot.get("storage_path")
    caption = tr(language, "delivered", username=settings.review_username or settings.owner_username or "kam1ly")
    temp_path: Path | None = None
    try:
        source_path = None
        if storage_key:
            settings.media_dir.mkdir(parents=True, exist_ok=True)
            temp_path = settings.media_dir / f"deliver-{uuid4().hex}.bin"
            try:
                await context.bot_data["storage"].download_file(storage_key, temp_path)
                source_path = temp_path
            except StorageError as exc:
                logger.error("Supabase delivery backup unavailable (%s)", type(exc).__name__)
        if source_path is None and not storage_key and storage_path and Path(storage_path).is_file():
            source_path = Path(storage_path)
        sender = {"video": context.bot.send_video, "photo": context.bot.send_photo,
                  "audio": context.bot.send_audio, "animation": context.bot.send_animation}.get(
                      file_type, context.bot.send_document)
        if source_path is not None:
            with source_path.open("rb") as stream:
                await sender(user_id, stream, caption=caption)
        elif file_id:
            await sender(user_id, file_id, caption=caption)
        else:
            raise ValueError("No delivery file reference is stored")
        if purchase_id:
            await context.bot_data["db"].mark_delivery(purchase_id, True)
        return True
    except (TelegramError, OSError, ValueError, StorageError) as exc:
        logger.error("Product delivery failed for purchase %s (%s)", purchase_id, type(exc).__name__)
        if purchase_id:
            await context.bot_data["db"].mark_delivery(purchase_id, False, str(exc))
        await context.bot.send_message(user_id, tr(language, "delivery_failed"))
        return False
    finally:
        if temp_path:
            try:
                temp_path.unlink(missing_ok=True)
            except OSError:
                logger.warning("Could not remove temporary delivery file")


async def terms(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    db, _ = _services(context)
    language = await db.get_user_language(update.effective_user.id)
    await update.effective_message.reply_text(tr(language, "terms"))


async def payment_support(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    db, settings = _services(context)
    language = await db.get_user_language(update.effective_user.id)
    text = tr(language, "support", username=settings.owner_username) if settings.owner_username else tr(language, "support_missing")
    await update.effective_message.reply_text(text)
