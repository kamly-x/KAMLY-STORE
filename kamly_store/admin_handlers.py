from __future__ import annotations

import asyncio
import logging
import mimetypes
from pathlib import Path
from uuid import UUID, uuid4

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.error import RetryAfter, TelegramError
from telegram.ext import ContextTypes

from .i18n import tr
from .storage import StorageError
from .user_handlers import show_screen

logger = logging.getLogger(__name__)
CATEGORIES = ("xml", "packs", "animations")
ALLOWED_DELIVERY_TYPES = {"document", "video", "photo", "audio", "animation"}
MAX_BACKUP_BYTES = 20 * 1024 * 1024


def _services(context: ContextTypes.DEFAULT_TYPE):
    return context.bot_data["db"], context.bot_data["settings"]


def _category_name(language: str, category: str) -> str:
    return {"xml": "XML", "packs": "PACKS", "animations": "ANIMATIONS"}[category]


def _category_keyboard(language: str, prefix: str) -> InlineKeyboardMarkup:
    rows = [[InlineKeyboardButton(_category_name(language, cat), callback_data=f"{prefix}:{cat}")]
            for cat in CATEGORIES]
    return InlineKeyboardMarkup(rows)


def _panel_keyboard(language: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton(tr(language, "admin_add"), callback_data="admin:add")],
        [InlineKeyboardButton(tr(language, "admin_products"), callback_data="admin:products")],
        [InlineKeyboardButton(tr(language, "admin_discounts"), callback_data="admin:discounts")],
        [InlineKeyboardButton(tr(language, "admin_broadcast"), callback_data="admin:broadcast")],
        [InlineKeyboardButton(tr(language, "admin_stats"), callback_data="admin:stats")],
        [InlineKeyboardButton(tr(language, "admin_find"), callback_data="admin:find")],
        [InlineKeyboardButton(tr(language, "admin_home"), callback_data="home")],
    ])


async def _show_product_details(update: Update, context: ContextTypes.DEFAULT_TYPE,
                                product_id: UUID, language: str) -> None:
    product = await context.bot_data["db"].get_product(product_id)
    if not product or product["status"] == "archived":
        keyboard = InlineKeyboardMarkup([[InlineKeyboardButton(tr(language, "back"), callback_data="admin:products")]])
        await show_screen(update, context, tr(language, "product_missing"), keyboard)
        return
    rows = [
        [InlineKeyboardButton(tr(language, "edit_title"), callback_data=f"adminedit:title:{product_id}"),
         InlineKeyboardButton(tr(language, "edit_description"), callback_data=f"adminedit:description:{product_id}")],
        [InlineKeyboardButton(tr(language, "edit_price"), callback_data=f"adminedit:price_stars:{product_id}"),
         InlineKeyboardButton(tr(language, "edit_category"), callback_data=f"adminedit:category:{product_id}")],
        [InlineKeyboardButton(tr(language, "replace_delivery"), callback_data=f"adminfile:delivery:{product_id}"),
         InlineKeyboardButton(tr(language, "edit_preview"), callback_data=f"adminfile:preview:{product_id}")],
        [InlineKeyboardButton(tr(language, "hide") if product["status"] == "published" else tr(language, "publish"),
                              callback_data=f"adminstatus:{'hidden' if product['status']=='published' else 'published'}:{product_id}")],
        [InlineKeyboardButton(tr(language, "archive"), callback_data=f"adminstatus:archived:{product_id}")],
        [InlineKeyboardButton(tr(language, "back"), callback_data="admin:products")],
    ]
    price_text = (f"{product['price_stars']} ⭐ → {product['discount_price_stars']} ⭐ · "
                  f"{product['discount_reason']}" if product["discount_price_stars"] else f"{product['price_stars']} ⭐")
    text = f"{product['title']}\n{product['description']}\n\n{price_text} · {product['status']}"
    rows.insert(3, [InlineKeyboardButton(tr(language, "admin_discount_edit"),
                                         callback_data=f"admindiscount:select:{product_id}")])
    await show_screen(update, context, text, InlineKeyboardMarkup(rows))


async def require_admin(update: Update, context: ContextTypes.DEFAULT_TYPE) -> tuple[bool, str]:
    db = context.bot_data["db"]
    user = update.effective_user
    if not await db.is_admin(user.id):
        language = await db.get_user_language(user.id)
        if update.callback_query:
            await update.callback_query.answer(tr(language, "admin_only"), show_alert=True)
        else:
            await update.effective_message.reply_text(tr(language, "admin_only"))
        return False, language
    await db.upsert_user(user)
    return True, await db.get_user_language(user.id)


async def admin_panel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    allowed, language = await require_admin(update, context)
    if not allowed:
        return
    if update.callback_query:
        await update.callback_query.answer()
        await show_screen(update, context, tr(language, "admin_title"), _panel_keyboard(language))
    else:
        await update.effective_message.reply_text(tr(language, "admin_title"),
                                                  reply_markup=_panel_keyboard(language))


async def admin_actions(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    allowed, language = await require_admin(update, context)
    if not allowed:
        return
    await query.answer()
    db, _ = _services(context)
    action = query.data.removeprefix("admin:")
    if action == "add":
        category_rows = [list(row) for row in _category_keyboard(language, "adminnew").inline_keyboard]
        category_rows.append([InlineKeyboardButton(tr(language, "admin_cancel"), callback_data="admin:cancel")])
        keyboard = InlineKeyboardMarkup(category_rows)
        await show_screen(update, context, tr(language, "choose_category"), keyboard)
    elif action == "products":
        products = await db.list_all_products()
        if not products:
            keyboard = InlineKeyboardMarkup([[InlineKeyboardButton(tr(language, "back"), callback_data="admin")]])
            await show_screen(update, context, tr(language, "empty_products_admin"), keyboard)
            return
        rows = [[InlineKeyboardButton(f"{p['title']} · {p['status']}", callback_data=f"adminprod:{p['id']}")]
                for p in products]
        rows.append([InlineKeyboardButton(tr(language, "back"), callback_data="admin")])
        await show_screen(update, context, tr(language, "admin_products"), InlineKeyboardMarkup(rows))
    elif action == "stats":
        await send_stats(update, context, language)
    elif action == "find":
        context.user_data["admin_state"] = "search_user"
        await show_screen(update, context, tr(language, "ask_search"), InlineKeyboardMarkup(
            [[InlineKeyboardButton(tr(language, "admin_cancel"), callback_data="admin:cancel")]]))
    elif action == "discounts":
        products = await db.list_all_products()
        if not products:
            await show_screen(update, context, tr(language, "empty_products_admin"),
                              InlineKeyboardMarkup([[InlineKeyboardButton(tr(language, "back"), callback_data="admin")]]))
            return
        rows = [[InlineKeyboardButton(f"{p['title']} · {p['discount_price_stars'] or p['price_stars']} ⭐",
                                      callback_data=f"admindiscount:select:{p['id']}")] for p in products]
        rows.append([InlineKeyboardButton(tr(language, "back"), callback_data="admin")])
        await show_screen(update, context, tr(language, "admin_discounts"), InlineKeyboardMarkup(rows))
    elif action == "broadcast":
        owner = context.bot_data.get("broadcast_owner")
        if owner is not None and owner != update.effective_user.id:
            await show_screen(update, context, tr(language, "broadcast_busy"),
                              InlineKeyboardMarkup([[InlineKeyboardButton(tr(language, "back"), callback_data="admin")]]))
            return
        context.bot_data["broadcast_owner"] = update.effective_user.id
        context.user_data["admin_state"] = "broadcast_text"
        await show_screen(update, context, tr(language, "broadcast_prompt"), InlineKeyboardMarkup(
            [[InlineKeyboardButton(tr(language, "admin_cancel"), callback_data="admin:cancel")]]))
    elif action == "cancel":
        if context.bot_data.get("broadcast_owner") == update.effective_user.id:
            context.bot_data.pop("broadcast_owner", None)
        context.user_data.pop("admin_state", None)
        context.user_data.pop("broadcast_text", None)
        context.user_data.pop("admin_draft", None)
        context.user_data.pop("admin_product_id", None)
        context.user_data.pop("discount_product_id", None)
        await show_screen(update, context, tr(language, "admin_title"), _panel_keyboard(language))


async def discount_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    allowed, language = await require_admin(update, context)
    if not allowed:
        return
    await query.answer()
    _, action, raw_id = query.data.split(":", 2)
    product_id = UUID(raw_id)
    db = context.bot_data["db"]
    product = await db.get_product(product_id)
    if not product or product["status"] == "archived":
        await show_screen(update, context, tr(language, "product_missing"), InlineKeyboardMarkup(
            [[InlineKeyboardButton(tr(language, "back"), callback_data="admin:discounts")]]))
        return
    if action == "select":
        rows = [[InlineKeyboardButton(tr(language, "admin_discount_set"), callback_data=f"admindiscount:set:{product_id}")]]
        if product["discount_price_stars"]:
            rows.append([InlineKeyboardButton(tr(language, "admin_discount_remove"), callback_data=f"admindiscount:remove:{product_id}")])
        rows.append([InlineKeyboardButton(tr(language, "back"), callback_data="admin:discounts")])
        await show_screen(update, context, tr(language, "discount_current", price=product["price_stars"],
                                              sale=product["discount_price_stars"] or "—",
                                              reason=product["discount_reason"] or "—"), InlineKeyboardMarkup(rows))
    elif action == "set":
        context.user_data["discount_product_id"] = str(product_id)
        context.user_data["admin_state"] = "discount_original_price"
        await show_screen(update, context, tr(language, "discount_ask_original"), InlineKeyboardMarkup(
            [[InlineKeyboardButton(tr(language, "admin_cancel"), callback_data="admin:cancel")]]))
    elif action == "remove":
        await db.remove_product_discount(product_id)
        await show_screen(update, context, tr(language, "discount_removed"), InlineKeyboardMarkup(
            [[InlineKeyboardButton(tr(language, "back"), callback_data=f"adminprod:{product_id}")]]))


async def broadcast_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    allowed, language = await require_admin(update, context)
    if not allowed:
        return
    await query.answer()
    owner = context.bot_data.get("broadcast_owner")
    action = query.data.split(":", 1)[1]
    if action == "cancel":
        if owner == update.effective_user.id:
            context.bot_data.pop("broadcast_owner", None)
        context.user_data.pop("admin_state", None)
        context.user_data.pop("broadcast_text", None)
        await show_screen(update, context, tr(language, "broadcast_cancelled"), _panel_keyboard(language))
        return
    if owner != update.effective_user.id or context.user_data.get("admin_state") != "broadcast_preview":
        await show_screen(update, context, tr(language, "broadcast_cancelled"), _panel_keyboard(language))
        return
    if action != "confirm":
        return
    context.user_data["admin_state"] = "broadcast_sending"
    db = context.bot_data["db"]
    recipient_ids = [row["telegram_id"] for row in await db.list_user_ids()]
    sent = errors = 0
    try:
        for user_id in recipient_ids:
            for attempt in range(5):
                try:
                    await context.bot.send_message(chat_id=user_id, text=context.user_data["broadcast_text"])
                    sent += 1
                    break
                except RetryAfter as exc:
                    if attempt == 4:
                        errors += 1
                        break
                    delay = exc.retry_after.total_seconds() if hasattr(exc.retry_after, "total_seconds") else float(exc.retry_after)
                    await asyncio.sleep(delay + 0.1)
                except TelegramError as exc:
                    # Network timeouts can be ambiguous; don't retry and risk duplicate delivery.
                    logger.info("Broadcast delivery failed (%s)", type(exc).__name__)
                    errors += 1
                    break
                except Exception as exc:
                    logger.error("Unexpected broadcast delivery failure (%s)", type(exc).__name__)
                    errors += 1
                    break
            await asyncio.sleep(0.05)
        await show_screen(update, context, tr(language, "broadcast_done", total=len(recipient_ids), sent=sent,
                                              errors=errors), InlineKeyboardMarkup(
            [[InlineKeyboardButton(tr(language, "back"), callback_data="admin")]]))
    finally:
        context.bot_data.pop("broadcast_owner", None)
        context.user_data.pop("admin_state", None)
        context.user_data.pop("broadcast_text", None)


async def admin_new_category(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    allowed, language = await require_admin(update, context)
    if not allowed:
        return
    await query.answer()
    category = query.data.split(":", 1)[1]
    if category not in CATEGORIES:
        return
    context.user_data["admin_draft"] = {"category": category}
    context.user_data["admin_state"] = "product_title"
    await show_screen(update, context, tr(language, "ask_product_name"), InlineKeyboardMarkup(
        [[InlineKeyboardButton(tr(language, "admin_cancel"), callback_data="admin:cancel")]]))


async def list_product_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    allowed, language = await require_admin(update, context)
    if not allowed:
        return
    await query.answer()
    product_id = UUID(query.data.split(":", 1)[1])
    await _show_product_details(update, context, product_id, language)


async def edit_product_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    allowed, language = await require_admin(update, context)
    if not allowed:
        return
    await query.answer()
    _, field, product_id = query.data.split(":", 2)
    if field == "category":
        context.user_data["admin_product_id"] = product_id
        category_rows = [list(row) for row in _category_keyboard(language, "admincategory").inline_keyboard]
        category_rows.append([InlineKeyboardButton(tr(language, "admin_cancel"), callback_data="admin:cancel")])
        keyboard = InlineKeyboardMarkup(category_rows)
        await show_screen(update, context, tr(language, "choose_new_category"), keyboard)
        return
    state = {"title": "edit_title", "description": "edit_description", "price_stars": "edit_price_stars"}.get(field)
    if not state:
        return
    context.user_data["admin_state"] = state
    context.user_data["admin_product_id"] = product_id
    prompt = {"title": "ask_new_title", "description": "ask_new_description", "price_stars": "ask_new_price"}[field]
    await show_screen(update, context, tr(language, prompt), InlineKeyboardMarkup(
        [[InlineKeyboardButton(tr(language, "admin_cancel"), callback_data="admin:cancel")]]))


async def set_product_category(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    allowed, language = await require_admin(update, context)
    if not allowed:
        return
    await query.answer()
    category = query.data.split(":", 1)[1]
    product_id = context.user_data.get("admin_product_id")
    if product_id and category in CATEGORIES:
        await context.bot_data["db"].update_product_field(UUID(product_id), "category", category)
        context.user_data.pop("admin_product_id", None)
        keyboard = InlineKeyboardMarkup([[InlineKeyboardButton(tr(language, "back"), callback_data="admin:products")]])
        await show_screen(update, context, tr(language, "saved"), keyboard)


async def product_status_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    allowed, language = await require_admin(update, context)
    if not allowed:
        return
    await query.answer()
    _, status, raw_id = query.data.split(":", 2)
    product_id = UUID(raw_id)
    product = await context.bot_data["db"].get_product(product_id)
    if not product:
        keyboard = InlineKeyboardMarkup([[InlineKeyboardButton(tr(language, "back"), callback_data="admin:products")]])
        await show_screen(update, context, tr(language, "product_missing"), keyboard)
        return
    if status == "published" and not product["delivery_file_id"]:
        await show_screen(update, context, tr(language, "ask_delivery"), InlineKeyboardMarkup(
            [[InlineKeyboardButton(tr(language, "admin_cancel"), callback_data="admin:cancel")]]))
        return
    if status == "published" and not product["storage_key"]:
        await show_screen(update, context, tr(language, "backup_required"), InlineKeyboardMarkup(
            [[InlineKeyboardButton(tr(language, "admin_cancel"), callback_data="admin:cancel")]]))
        return
    await context.bot_data["db"].update_product_status(product_id, status)
    if status == "archived":
        keyboard = InlineKeyboardMarkup([[InlineKeyboardButton(tr(language, "back"), callback_data="admin:products")]])
        await show_screen(update, context, tr(language, "archived"), keyboard)
        return
    await _show_product_details(update, context, product_id, language)


async def file_upload_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    allowed, language = await require_admin(update, context)
    if not allowed:
        return
    await query.answer()
    _, kind, product_id = query.data.split(":", 2)
    context.user_data["admin_state"] = "product_preview" if kind == "preview" else "product_file"
    context.user_data["admin_product_id"] = product_id
    await show_screen(update, context, tr(language, "ask_new_delivery" if kind == "delivery" else "ask_delivery"),
                      InlineKeyboardMarkup([[InlineKeyboardButton(tr(language, "admin_cancel"),
                                                                   callback_data="admin:cancel")]]))


def _get_uploaded_file(message):
    if message.document:
        return message.document, "document"
    if message.video:
        return message.video, "video"
    if message.photo:
        return message.photo[-1], "photo"
    if message.audio:
        return message.audio, "audio"
    if message.animation:
        return message.animation, "animation"
    return None, None


async def _save_backup(context: ContextTypes.DEFAULT_TYPE, telegram_file, file_type: str) -> str | None:
    settings = context.bot_data["settings"]
    if telegram_file.file_size and telegram_file.file_size > MAX_BACKUP_BYTES:
        raise ValueError("Telegram Bot API download limit exceeded")
    suffix = Path(getattr(telegram_file, "file_name", "") or "").suffix[:10]
    if not suffix:
        suffix = {"photo": ".jpg", "video": ".mp4", "audio": ".mp3", "animation": ".mp4"}.get(file_type, ".bin")
    path = settings.media_dir / f"{uuid4().hex}{suffix}"
    try:
        settings.media_dir.mkdir(parents=True, exist_ok=True)
        tg_file = await context.bot.get_file(telegram_file.file_id)
        await tg_file.download_to_drive(custom_path=path)
        if path.stat().st_size > MAX_BACKUP_BYTES:
            raise ValueError("Telegram Bot API download limit exceeded")
        object_key = f"products/{uuid4().hex}{suffix}"
        content_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        await context.bot_data["storage"].upload_file(path, object_key, content_type)
        return object_key
    except (TelegramError, OSError, StorageError) as exc:
        logger.error("Could not create a Supabase Storage backup (%s)", type(exc).__name__)
        return None
    finally:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            logger.warning("Could not remove temporary product file")


async def process_admin_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    state = context.user_data.get("admin_state")
    if not state:
        return
    allowed, language = await require_admin(update, context)
    if not allowed:
        context.user_data.pop("admin_state", None)
        return
    db = context.bot_data["db"]
    message = update.effective_message
    if state in {"product_file", "product_preview", "product_delivery"}:
        telegram_file, file_type = _get_uploaded_file(message)
        if not telegram_file:
            await message.reply_text(tr(language, "invalid_input"))
            return
        if state == "product_delivery":
            draft = context.user_data["admin_draft"]
            try:
                storage_key = await _save_backup(context, telegram_file, file_type)
            except ValueError:
                await message.reply_text(tr(language, "file_too_large"))
                return
            if not storage_key:
                await message.reply_text(tr(language, "backup_failed"))
                return
            await db.create_product(draft["category"], draft["title"], draft["description"], draft["price"],
                                    telegram_file.file_id, file_type, storage_key)
            context.user_data.pop("admin_state", None)
            context.user_data.pop("admin_draft", None)
            await message.reply_text(tr(language, "product_created"))
            return
        preview = state == "product_preview"
        if preview and file_type not in {"photo", "video"}:
            await message.reply_text(tr(language, "invalid_input"))
            return
        try:
            storage_key = await _save_backup(context, telegram_file, file_type)
        except ValueError:
            await message.reply_text(tr(language, "file_too_large"))
            return
        if not storage_key:
            await message.reply_text(tr(language, "backup_failed"))
            return
        await db.update_product_file(UUID(context.user_data["admin_product_id"]), preview=preview,
                                     file_id=telegram_file.file_id, file_type=file_type, storage_key=storage_key)
        context.user_data.pop("admin_state", None)
        context.user_data.pop("admin_product_id", None)
        await message.reply_text(tr(language, "saved"))
        return
    text = (message.text or "").strip()
    if not text:
        await message.reply_text(tr(language, "invalid_input"))
        return
    if state == "broadcast_text":
        if context.bot_data.get("broadcast_owner") != update.effective_user.id:
            context.user_data.pop("admin_state", None)
            return
        if len(text) > 3800:
            await message.reply_text(tr(language, "broadcast_too_long"))
            return
        context.user_data["broadcast_text"] = text
        context.user_data["admin_state"] = "broadcast_preview"
        keyboard = InlineKeyboardMarkup([[
            InlineKeyboardButton(tr(language, "broadcast_confirm"), callback_data="broadcast:confirm"),
            InlineKeyboardButton(tr(language, "admin_cancel"), callback_data="broadcast:cancel"),
        ]])
        await message.reply_text(tr(language, "broadcast_preview", text=text), reply_markup=keyboard)
    elif state == "discount_original_price":
        if not text.isdigit() or not 1 <= int(text) <= 100000:
            await message.reply_text(tr(language, "invalid_input"))
            return
        context.user_data["discount_original_price"] = int(text)
        context.user_data["admin_state"] = "discount_sale_price"
        await message.reply_text(tr(language, "discount_ask_sale"))
    elif state == "discount_sale_price":
        original = context.user_data.get("discount_original_price")
        if not text.isdigit() or not 1 <= int(text) <= 100000 or not original or int(text) >= original:
            await message.reply_text(tr(language, "discount_invalid"))
            return
        context.user_data["discount_sale_price"] = int(text)
        context.user_data["admin_state"] = "discount_reason"
        await message.reply_text(tr(language, "discount_ask_reason"))
    elif state == "discount_reason":
        if len(text) > 500:
            await message.reply_text(tr(language, "discount_invalid"))
            return
        await db.set_product_discount(UUID(context.user_data["discount_product_id"]),
                                      context.user_data["discount_original_price"],
                                      context.user_data["discount_sale_price"], text)
        for key in ("admin_state", "discount_product_id", "discount_original_price", "discount_sale_price"):
            context.user_data.pop(key, None)
        await message.reply_text(tr(language, "discount_saved"))
    elif state == "search_user":
        context.user_data.pop("admin_state", None)
        users = await db.search_user(text)
        if not users:
            await message.reply_text(tr(language, "user_not_found"))
            return
        rows = []
        for user in users:
            history = await db.user_history(user["telegram_id"])
            rows.append([InlineKeyboardButton(f"{user['telegram_id']} @{user['username'] or '—'} · {len(history)}",
                                              callback_data=f"adminhistory:{user['telegram_id']}")])
        await message.reply_text(tr(language, "admin_find"), reply_markup=InlineKeyboardMarkup(rows))
    elif state == "product_title":
        context.user_data["admin_draft"]["title"] = text[:100]
        context.user_data["admin_state"] = "product_description"
        await message.reply_text(tr(language, "ask_product_description"))
    elif state == "product_description":
        context.user_data["admin_draft"]["description"] = text[:1000]
        context.user_data["admin_state"] = "product_price"
        await message.reply_text(tr(language, "ask_product_price"))
    elif state == "product_price":
        if not text.isdigit() or not 1 <= int(text) <= 100000:
            await message.reply_text(tr(language, "invalid_input"))
            return
        context.user_data["admin_draft"]["price"] = int(text)
        context.user_data["admin_state"] = "product_delivery"
        await message.reply_text(tr(language, "ask_delivery"))
    elif state in {"edit_title", "edit_description", "edit_price_stars"}:
        field = {"edit_title": "title", "edit_description": "description", "edit_price_stars": "price_stars"}[state]
        if field == "price_stars" and (not text.isdigit() or not 1 <= int(text) <= 100000):
            await message.reply_text(tr(language, "invalid_input"))
            return
        if field == "title":
            text = text[:100]
        elif field == "description":
            text = text[:1000]
        else:
            text = int(text)
        if field == "price_stars":
            product = await db.get_product(UUID(context.user_data["admin_product_id"]))
            if product and product["discount_price_stars"] and text <= product["discount_price_stars"]:
                await message.reply_text(tr(language, "discount_base_too_low"))
                return
        await db.update_product_field(UUID(context.user_data["admin_product_id"]), field, text)
        context.user_data.pop("admin_state", None)
        context.user_data.pop("admin_product_id", None)
        await message.reply_text(tr(language, "saved"))


async def user_history_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    allowed, language = await require_admin(update, context)
    if not allowed:
        return
    await query.answer()
    user_id = int(query.data.split(":", 1)[1])
    users = await context.bot_data["db"].search_user(str(user_id))
    if not users:
        await show_screen(update, context, tr(language, "user_not_found"), InlineKeyboardMarkup(
            [[InlineKeyboardButton(tr(language, "back"), callback_data="admin:find")]]))
        return
    user = users[0]
    purchases = await context.bot_data["db"].user_history(user_id)
    text = tr(language, "user_history", user=f"{user_id} @{user['username'] or '—'}",
              language=user["language"], count=len(purchases))
    for purchase in purchases[:10]:
        snapshot = purchase["product_snapshot"]
        text += f"\n{snapshot.get('title','Product')} · {purchase['amount_stars']} ⭐ · {purchase['language']} · {purchase['paid_at']:%Y-%m-%d}"
    await show_screen(update, context, text[:4000], InlineKeyboardMarkup(
        [[InlineKeyboardButton(tr(language, "back"), callback_data="admin:find")]]))


async def send_stats(update: Update, context: ContextTypes.DEFAULT_TYPE, language: str) -> None:
    data = await context.bot_data["db"].admin_stats()
    text = tr(language, "stats", users=data["users"]["total"], ru=data["users"]["ru"], en=data["users"]["en"],
              sales=data["sales"]["count"], buyers=data["sales"]["buyers"], stars=data["sales"]["stars"],
              payments=data["payments"], order_clicks=data["order_clicks"])
    text += tr(language, "stats_products")
    for product in data["products"][:20]:
        text += f"\n• {product['title']}: {product['views_total']} / {product['unique_views']} · {product['sales']} · {product['stars']} ⭐"
    text += tr(language, "stats_recent")
    for item in data["recent"]:
        snapshot = item["product_snapshot"]
        text += f"\n• {snapshot.get('title','Product')} · {item['amount_stars']} ⭐ · {item['language']} · {item['username'] or item['telegram_id']}"
    keyboard = InlineKeyboardMarkup([[InlineKeyboardButton(tr(language, "back"), callback_data="admin")]])
    if update.callback_query:
        await show_screen(update, context, text[:4000], keyboard)
    else:
        await update.effective_message.reply_text(text[:4000], reply_markup=keyboard)
