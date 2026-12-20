from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import asyncpg


class Database:
    def __init__(self, database_url: str) -> None:
        self.database_url = database_url
        self.pool: asyncpg.Pool | None = None

    async def connect(self) -> None:
        async def initialize_connection(connection: asyncpg.Connection) -> None:
            await connection.set_type_codec("json", schema="pg_catalog", encoder=json.dumps, decoder=json.loads)
            await connection.set_type_codec("jsonb", schema="pg_catalog", encoder=json.dumps, decoder=json.loads)

        self.pool = await asyncpg.create_pool(self.database_url, min_size=1, max_size=8,
                                              command_timeout=30, init=initialize_connection)

    async def close(self) -> None:
        if self.pool:
            await self.pool.close()

    def _pool(self) -> asyncpg.Pool:
        if self.pool is None:
            raise RuntimeError("Database pool is not initialized")
        return self.pool

    async def initialize(self, schema_path: Path) -> None:
        schema = schema_path.read_text(encoding="utf-8")
        async with self._pool().acquire() as connection:
            await connection.execute(schema)

    async def add_admins(self, admin_ids: frozenset[int], owner_id: int) -> None:
        if not admin_ids:
            return
        async with self._pool().acquire() as connection:
            await connection.executemany(
                "INSERT INTO admins (telegram_id, is_owner) VALUES ($1, $2) "
                "ON CONFLICT (telegram_id) DO UPDATE SET is_owner=admins.is_owner OR EXCLUDED.is_owner",
                [(admin_id, admin_id == owner_id) for admin_id in admin_ids],
            )

    async def is_admin(self, telegram_id: int) -> bool:
        return await self._pool().fetchval(
            "SELECT EXISTS(SELECT 1 FROM admins WHERE telegram_id=$1 AND is_active=TRUE)", telegram_id
        )

    async def upsert_user(self, user: Any, language: str | None = None) -> str:
        existing = await self._pool().fetchval("SELECT language FROM users WHERE telegram_id=$1", user.id)
        chosen = language or existing or ("en" if (getattr(user, "language_code", "") or "").startswith("en") else "ru")
        await self._pool().execute(
            """INSERT INTO users (telegram_id, username, first_name, language, last_seen_at)
               VALUES ($1, $2, $3, $4, NOW())
               ON CONFLICT (telegram_id) DO UPDATE SET username=EXCLUDED.username,
                 first_name=EXCLUDED.first_name, language=COALESCE($4, users.language), last_seen_at=NOW()""",
            user.id,
            user.username,
            user.first_name,
            chosen,
        )
        return chosen

    async def mark_user_started(self, telegram_id: int) -> None:
        await self._pool().execute(
            "UPDATE users SET started_at=COALESCE(started_at,NOW()) WHERE telegram_id=$1", telegram_id
        )

    async def set_language(self, telegram_id: int, language: str) -> None:
        await self._pool().execute(
            "UPDATE users SET language=$2,language_selected=TRUE WHERE telegram_id=$1", telegram_id, language
        )

    async def get_user_language(self, telegram_id: int) -> str:
        return await self._pool().fetchval("SELECT language FROM users WHERE telegram_id=$1", telegram_id) or "ru"

    async def language_selected(self, telegram_id: int) -> bool:
        return bool(await self._pool().fetchval("SELECT language_selected FROM users WHERE telegram_id=$1", telegram_id))

    async def get_setting(self, key: str) -> str | None:
        return await self._pool().fetchval("SELECT value FROM settings WHERE key=$1", key)

    async def set_setting(self, key: str, value: str) -> None:
        await self._pool().execute(
            "INSERT INTO settings(key,value) VALUES($1,$2) ON CONFLICT(key) DO UPDATE SET value=EXCLUDED.value, updated_at=NOW()",
            key,
            value,
        )

    async def list_products(self, category: str | None = None, *, include_hidden: bool = False) -> list[asyncpg.Record]:
        where = "status IN ('published','hidden')" if include_hidden else "status='published' AND storage_key IS NOT NULL"
        if category:
            return await self._pool().fetch(
                f"SELECT * FROM products WHERE {where} AND category=$1 ORDER BY created_at, id", category
            )
        return await self._pool().fetch(f"SELECT * FROM products WHERE {where} ORDER BY created_at, id")

    async def get_product(self, product_id: UUID) -> asyncpg.Record | None:
        return await self._pool().fetchrow("SELECT * FROM products WHERE id=$1", product_id)

    async def record_product_view(self, product_id: UUID, user_id: int) -> None:
        async with self._pool().acquire() as connection:
            async with connection.transaction():
                inserted = await connection.fetchval(
                    """INSERT INTO product_views(product_id,user_id,view_count,last_view_at)
                       VALUES($1,$2,1,NOW()) ON CONFLICT(product_id,user_id) DO NOTHING RETURNING TRUE""",
                    product_id,
                    user_id,
                )
                if inserted:
                    await connection.execute("UPDATE products SET views_total=views_total+1 WHERE id=$1", product_id)
                    return
                bumped = await connection.fetchval(
                    """UPDATE product_views SET view_count=view_count+1,last_view_at=NOW()
                       WHERE product_id=$1 AND user_id=$2 AND last_view_at < NOW()-INTERVAL '2 minutes'
                       RETURNING TRUE""",
                    product_id,
                    user_id,
                )
                if bumped:
                    await connection.execute("UPDATE products SET views_total=views_total+1 WHERE id=$1", product_id)

    async def create_product(
        self, category: str, title: str, description: str, price: int, delivery_file_id: str,
        delivery_type: str, storage_key: str, storage_path: str | None = None,
    ) -> UUID:
        product_id = uuid4()
        await self._pool().execute(
            """INSERT INTO products(id,category,title,description,price_stars,delivery_file_id,
               delivery_type,storage_key,storage_path,status) VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9,'draft')""",
            product_id, category, title, description, price, delivery_file_id, delivery_type, storage_key, storage_path,
        )
        return product_id

    async def update_product_field(self, product_id: UUID, field: str, value: Any) -> None:
        allowed = {"category", "title", "description", "price_stars", "status", "preview_file_id", "preview_type"}
        if field not in allowed:
            raise ValueError("Unsupported product field")
        await self._pool().execute(f"UPDATE products SET {field}=$2, updated_at=NOW() WHERE id=$1", product_id, value)

    async def set_product_discount(self, product_id: UUID, original_price: int,
                                   discount_price: int, reason: str) -> None:
        if not (1 <= original_price <= 100000 and 1 <= discount_price < original_price):
            raise ValueError("Invalid discount prices")
        if not reason.strip() or len(reason) > 500:
            raise ValueError("Invalid discount reason")
        await self._pool().execute(
            "UPDATE products SET price_stars=$2,discount_price_stars=$3,discount_reason=$4,updated_at=NOW() WHERE id=$1",
            product_id, original_price, discount_price, reason.strip(),
        )

    async def remove_product_discount(self, product_id: UUID) -> None:
        await self._pool().execute(
            "UPDATE products SET discount_price_stars=NULL,discount_reason=NULL,updated_at=NOW() WHERE id=$1",
            product_id,
        )

    async def list_user_ids(self) -> list[asyncpg.Record]:
        return await self._pool().fetch(
            "SELECT telegram_id FROM users WHERE started_at IS NOT NULL ORDER BY telegram_id"
        )

    async def update_product_file(self, product_id: UUID, *, preview: bool, file_id: str, file_type: str,
                                  storage_key: str, storage_path: str | None = None) -> None:
        if preview:
            await self._pool().execute(
                "UPDATE products SET preview_file_id=$2,preview_type=$3,preview_storage_key=$4,updated_at=NOW() WHERE id=$1",
                product_id, file_id, file_type, storage_key,
            )
        else:
            await self._pool().execute(
                "UPDATE products SET delivery_file_id=$2,delivery_type=$3,storage_key=$4,storage_path=$5,updated_at=NOW() WHERE id=$1",
                product_id, file_id, file_type, storage_key, storage_path,
            )

    async def update_product_status(self, product_id: UUID, status: str) -> None:
        if status not in {"draft", "published", "hidden", "archived"}:
            raise ValueError("Invalid product status")
        await self.update_product_field(product_id, "status", status)

    async def create_payment_intent(self, product: asyncpg.Record, user_id: int, language: str) -> UUID:
        payment_id = uuid4()
        snapshot = {
            "id": str(product["id"]), "title": product["title"], "description": product["description"],
            "delivery_file_id": product["delivery_file_id"], "delivery_type": product["delivery_type"],
            "storage_key": product["storage_key"], "storage_path": product["storage_path"],
        }
        await self._pool().execute(
            """INSERT INTO payment_transactions(id,user_id,product_id,amount_stars,currency,language,
               payload,product_snapshot,status) VALUES($1,$2,$3,$4,'XTR',$5,$6,$7::jsonb,'pending')""",
            payment_id, user_id, product["id"],
            product["discount_price_stars"] or product["price_stars"], language,
            f"ks:{payment_id}", snapshot,
        )
        return payment_id

    async def fail_payment_intent(self, payment_id: UUID) -> None:
        await self._pool().execute(
            "UPDATE payment_transactions SET status='failed',updated_at=NOW() WHERE id=$1 AND status='pending'", payment_id
        )

    async def validate_precheckout(self, payload: str, user_id: int, amount: int, currency: str) -> bool:
        try:
            payment_id = UUID(payload.removeprefix("ks:"))
        except ValueError:
            return False
        return bool(await self._pool().fetchval(
            """SELECT EXISTS(SELECT 1 FROM payment_transactions t JOIN products p ON p.id=t.product_id
               WHERE t.id=$1 AND t.user_id=$2 AND t.status='pending' AND t.amount_stars=$3 AND t.currency=$4
               AND p.status='published' AND COALESCE(p.discount_price_stars,p.price_stars)=$3 AND p.delivery_file_id IS NOT NULL
               AND p.storage_key IS NOT NULL)""",
            payment_id, user_id, amount, currency,
        ))

    async def complete_payment(
        self, payload: str, user_id: int, charge_id: str, provider_charge_id: str, amount: int, currency: str,
    ) -> tuple[UUID | None, dict[str, Any] | None, bool]:
        """Atomically persist charge and purchase; return (purchase id, snapshot, newly created)."""
        try:
            payment_id = UUID(payload.removeprefix("ks:"))
        except ValueError:
            return None, None, False
        async with self._pool().acquire() as connection:
            async with connection.transaction():
                existing = await connection.fetchrow(
                    "SELECT id,user_id,product_snapshot FROM payment_transactions WHERE telegram_charge_id=$1 FOR UPDATE", charge_id
                )
                if existing:
                    if existing["user_id"] != user_id:
                        return None, None, False
                    purchase_id = await connection.fetchval("SELECT id FROM purchases WHERE payment_id=$1", existing["id"])
                    snapshot = existing["product_snapshot"]
                    if isinstance(snapshot, str):
                        snapshot = json.loads(snapshot)
                    return purchase_id, snapshot, False
                txn = await connection.fetchrow(
                    "SELECT * FROM payment_transactions WHERE id=$1 AND user_id=$2 FOR UPDATE", payment_id, user_id
                )
                if (not txn or txn["amount_stars"] != amount or txn["currency"] != currency or currency != "XTR"
                        or txn["status"] not in ("pending", "paid")):
                    return None, None, False
                if txn["status"] == "paid":
                    purchase_id = await connection.fetchval("SELECT id FROM purchases WHERE payment_id=$1", payment_id)
                    snap = txn["product_snapshot"]
                    return purchase_id, snap if isinstance(snap, dict) else json.loads(snap), False
                purchase_id = uuid4()
                snapshot = txn["product_snapshot"]
                if isinstance(snapshot, str):
                    snapshot = json.loads(snapshot)
                await connection.execute(
                    """UPDATE payment_transactions SET status='paid',telegram_charge_id=$2,
                       provider_charge_id=$3,updated_at=NOW() WHERE id=$1""",
                    payment_id, charge_id, provider_charge_id,
                )
                await connection.execute(
                    """INSERT INTO purchases(id,payment_id,user_id,product_id,amount_stars,currency,language,
                       product_snapshot,paid_at) VALUES($1,$2,$3,$4,$5,'XTR',$6,$7::jsonb,NOW())""",
                    purchase_id, payment_id, user_id, txn["product_id"], amount, txn["language"], snapshot,
                )
                return purchase_id, snapshot, True

    async def mark_delivery(self, purchase_id: UUID, delivered: bool, error: str | None = None) -> None:
        await self._pool().execute(
            """UPDATE purchases SET delivery_status=$2,delivery_error=$3,
               delivered_at=CASE WHEN $2='delivered' THEN NOW() ELSE delivered_at END WHERE id=$1""",
            purchase_id, "delivered" if delivered else "failed", (error or "")[:500] or None,
        )

    async def list_purchases(self, user_id: int) -> list[asyncpg.Record]:
        return await self._pool().fetch(
            "SELECT id,product_snapshot,amount_stars,paid_at,delivery_status FROM purchases WHERE user_id=$1 ORDER BY paid_at DESC LIMIT 30", user_id
        )

    async def get_purchase(self, purchase_id: UUID, user_id: int | None = None) -> asyncpg.Record | None:
        if user_id is None:
            return await self._pool().fetchrow("SELECT * FROM purchases WHERE id=$1", purchase_id)
        return await self._pool().fetchrow("SELECT * FROM purchases WHERE id=$1 AND user_id=$2", purchase_id, user_id)

    async def list_all_products(self) -> list[asyncpg.Record]:
        return await self._pool().fetch("SELECT * FROM products WHERE status<>'archived' ORDER BY created_at DESC")

    async def admin_stats(self) -> dict[str, Any]:
        async with self._pool().acquire() as connection:
            users = await connection.fetchrow(
                "SELECT COUNT(*) AS total, COUNT(*) FILTER(WHERE language='ru') AS ru, COUNT(*) FILTER(WHERE language='en') AS en FROM users"
            )
            sales = await connection.fetchrow(
                """SELECT COUNT(*) AS count,
                   COALESCE(SUM(CASE WHEN t.status='paid' THEN p.amount_stars ELSE 0 END),0) AS stars,
                   COUNT(DISTINCT p.user_id) AS buyers
                   FROM purchases p JOIN payment_transactions t ON t.id=p.payment_id"""
            )
            pending = await connection.fetchval("SELECT COUNT(*) FROM payment_transactions WHERE status IN ('paid','refunded')")
            order_clicks = await connection.fetchval("SELECT COUNT(*) FROM order_requests")
            recent = await connection.fetch(
                "SELECT u.telegram_id,u.username,p.product_snapshot,p.amount_stars,p.language,p.paid_at "
                "FROM purchases p JOIN users u ON u.telegram_id=p.user_id ORDER BY p.paid_at DESC LIMIT 10"
            )
            products = await connection.fetch(
                """SELECT id,title,views_total,
                   (SELECT COUNT(*) FROM product_views v WHERE v.product_id=products.id) AS unique_views,
                   (SELECT COUNT(*) FROM purchases pu WHERE pu.product_id=products.id) AS sales,
                   (SELECT COALESCE(SUM(pu.amount_stars),0) FROM purchases pu
                    JOIN payment_transactions tx ON tx.id=pu.payment_id
                    WHERE pu.product_id=products.id AND tx.status='paid') AS stars """
                "FROM products WHERE status<>'archived' ORDER BY views_total DESC"
            )
            return {"users": dict(users), "sales": dict(sales), "payments": pending,
                    "order_clicks": order_clicks, "recent": recent, "products": products}

    async def search_user(self, query: str) -> list[asyncpg.Record]:
        if query.lstrip("@").isdigit():
            return await self._pool().fetch("SELECT * FROM users WHERE telegram_id=$1 LIMIT 10", int(query.lstrip("@")))
        return await self._pool().fetch(
            "SELECT * FROM users WHERE lower(username)=lower($1) ORDER BY last_seen_at DESC LIMIT 10", query.lstrip("@")
        )

    async def user_history(self, telegram_id: int) -> list[asyncpg.Record]:
        return await self._pool().fetch(
            "SELECT id,product_snapshot,amount_stars,language,paid_at,delivery_status FROM purchases WHERE user_id=$1 ORDER BY paid_at DESC LIMIT 30", telegram_id
        )

    async def track_order_intent(self, user_id: int, kind: str, language: str) -> None:
        await self._pool().execute(
            "INSERT INTO order_requests(user_id,kind,language,status) VALUES($1,$2,$3,'intent')", user_id, kind, language
        )

    async def record_refund(self, charge_id: str) -> None:
        await self._pool().execute(
            "UPDATE payment_transactions SET status='refunded',updated_at=NOW() WHERE telegram_charge_id=$1", charge_id
        )

    async def payment_owner(self, charge_id: str) -> int | None:
        return await self._pool().fetchval(
            "SELECT user_id FROM payment_transactions WHERE telegram_charge_id=$1 AND status='paid'", charge_id
        )
