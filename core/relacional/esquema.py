"""Esquema de las dos bases MySQL (nombres en inglés).

  Base A (mkt_users):       users, payments
  Base B (mkt_operations):  carts, cart_items, orders, order_items

Relaciones que NO se pueden expresar como FOREIGN KEY porque cruzan bases de datos
(las valida la capa de acceso):
  * payments.order_id       → orders (base B)
  * carts.user_id           → users (base A)
  * orders.buyer_id         → users (base A)
  * order_items.seller_id   → users (base A)
  * cart_items/order_items.variant_id → product_variants (DynamoDB)
"""
from __future__ import annotations

import warnings

from sqlalchemy import (BigInteger, CheckConstraint, Column, DateTime, ForeignKey, Index,
                        Integer, MetaData, Numeric, String, Table, Text, UniqueConstraint, text)

from ..util import a_naive_utc, utcnow

# SQLite (solo demo/pruebas) no tiene DECIMAL nativo; MySQL sí. El aviso no aplica a producción.
warnings.filterwarnings("ignore", message=".*does \\*not\\* support Decimal.*")

_CONVENCION = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}

ID = BigInteger().with_variant(Integer, "sqlite")  # autoincrement también en SQLite
_MYSQL = {"mysql_engine": "InnoDB", "mysql_charset": "utf8mb4"}


def _ahora():
    return a_naive_utc(utcnow())


# =============================================================================== BASE A
meta_usuarios = MetaData(naming_convention=_CONVENCION)

users = Table(
    "users", meta_usuarios,
    Column("user_id", ID, primary_key=True, autoincrement=True),
    Column("email", String(255), nullable=False),
    Column("password_hash", String(255), nullable=False),
    Column("role", String(20), nullable=False, server_default="BUYER"),
    Column("name", String(100), nullable=False),
    Column("last_name", String(100), nullable=False),
    Column("phone", String(30)),
    Column("status", String(20), nullable=False, server_default="ACTIVE"),
    Column("created_at", DateTime, nullable=False, default=_ahora, server_default=text("CURRENT_TIMESTAMP")),
    UniqueConstraint("email", name="uq_users_email"),
    CheckConstraint("role IN ('BUYER','SELLER','ADMIN')", name="role"),
    CheckConstraint("status IN ('ACTIVE','SUSPENDED')", name="status"),
    Index("ix_users_role_id", "role", "user_id"),
    **_MYSQL,
)

payments = Table(
    "payments", meta_usuarios,
    Column("payment_id", ID, primary_key=True, autoincrement=True),
    Column("order_id", ID, nullable=False),  # → orders (base B): sin FK
    Column("payment_method", String(30), nullable=False),
    Column("status", String(20), nullable=False),
    Column("amount", Numeric(12, 2), nullable=False),
    Column("transaction_reference", String(100)),
    Column("payment_date", DateTime, nullable=False, default=_ahora, server_default=text("CURRENT_TIMESTAMP")),
    CheckConstraint("status IN ('APPROVED','REJECTED','REFUNDED')", name="status"),
    CheckConstraint("amount >= 0", name="amount"),
    Index("ix_payments_order_id", "order_id"),
    **_MYSQL,
)

# =============================================================================== BASE B
meta_ops = MetaData(naming_convention=_CONVENCION)

carts = Table(
    "carts", meta_ops,
    Column("cart_id", ID, primary_key=True, autoincrement=True),
    Column("user_id", ID, nullable=False),  # → users (base A): sin FK
    Column("status", String(20), nullable=False, server_default="ACTIVE"),
    Column("created_at", DateTime, nullable=False, default=_ahora, server_default=text("CURRENT_TIMESTAMP")),
    Column("updated_at", DateTime, nullable=False, default=_ahora, server_default=text("CURRENT_TIMESTAMP")),
    CheckConstraint("status IN ('ACTIVE','CONVERTED','ABANDONED')", name="status"),
    Index("ix_carts_user_status", "user_id", "status"),
    **_MYSQL,
)

cart_items = Table(
    "cart_items", meta_ops,
    Column("cart_item_id", ID, primary_key=True, autoincrement=True),
    Column("cart_id", ID, ForeignKey("carts.cart_id", ondelete="CASCADE"), nullable=False),
    Column("variant_id", String(36), nullable=False),  # → variantes_producto (DynamoDB)
    Column("quantity", Integer, nullable=False),
    UniqueConstraint("cart_id", "variant_id", name="uq_cart_items_variant"),
    CheckConstraint("quantity > 0", name="quantity"),
    **_MYSQL,
)

orders = Table(
    "orders", meta_ops,
    Column("order_id", ID, primary_key=True, autoincrement=True),
    Column("buyer_id", ID, nullable=False),  # → users (base A): sin FK
    Column("status", String(20), nullable=False, server_default="PENDING"),
    Column("total_amount", Numeric(12, 2), nullable=False),
    Column("shipping_address", String(500), nullable=False),
    Column("order_date", DateTime, nullable=False, default=_ahora, server_default=text("CURRENT_TIMESTAMP")),
    CheckConstraint("status IN ('PENDING','PAID','SHIPPED','DELIVERED','CANCELLED')", name="status"),
    CheckConstraint("total_amount >= 0", name="total_amount"),
    Index("ix_orders_buyer_id", "buyer_id", "order_id"),
    Index("ix_orders_status_id", "status", "order_id"),
    **_MYSQL,
)

order_items = Table(
    "order_items", meta_ops,
    Column("order_item_id", ID, primary_key=True, autoincrement=True),
    Column("order_id", ID, ForeignKey("orders.order_id", ondelete="CASCADE"), nullable=False),
    Column("variant_id", String(36), nullable=False),  # → variantes_producto (DynamoDB)
    Column("seller_id", ID, nullable=False),          # → users (base A): sin FK
    Column("unit_price", Numeric(12, 2), nullable=False),  # congelado al comprar
    Column("quantity", Integer, nullable=False),
    Column("subtotal", Numeric(12, 2), nullable=False),
    CheckConstraint("quantity > 0", name="quantity"),
    Index("ix_order_items_order", "order_id"),
    Index("ix_order_items_seller_id", "seller_id", "order_item_id"),
    Index("ix_order_items_variant", "variant_id"),
    **_MYSQL,
)

BASE_USUARIOS = "mkt_users"
BASE_OPERACIONES = "mkt_operations"
