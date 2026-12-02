"""Definición de las 4 tablas de DynamoDB (única fuente de verdad: la usan el script de
creación, las pruebas con moto y la documentación). Nombres en inglés.

Diseño de claves
----------------
categories        PK category_id
products          PK product_id
                  GSI gsi_category (category_id, created_at)    → productos por categoría
                  GSI gsi_seller   (seller_id,   created_at)    → "mis productos"
                  GSI gsi_search   (search_bucket, title_lower) → búsqueda por prefijo
product_variants  PK variant_id
                  GSI gsi_product  (product_id)                 → variantes de un producto
                  (ítems "SKU#<sku>" = candados de unicidad; no tienen product_id, por lo que
                   el índice —que es disperso— no los incluye)
reviews           PK product_id, SK user_id  → una reseña por usuario y producto
                  LSI lsi_date     (product_id, review_date)    → más recientes primero

Atributos desnormalizados en `products` (DynamoDB no tiene JOIN ni agregaciones):
  min_price, rating_sum, review_count, title_lower, search_bucket
"""
from __future__ import annotations

import time
from typing import Any

T_CATEGORIAS = "categories"
T_PRODUCTOS = "products"
T_VARIANTES = "product_variants"
T_RESENAS = "reviews"

# Atributos que forman la clave de cada índice (sirven para reconstruir cursores)
CLAVES_CURSOR = {
    "tabla_productos": ("product_id",),
    "gsi_category": ("product_id", "category_id", "created_at"),
    "gsi_seller": ("product_id", "seller_id", "created_at"),
    "gsi_search": ("product_id", "search_bucket", "title_lower"),
    "lsi_date": ("product_id", "user_id", "review_date"),
}


def _gsi(name: str, hash_attr: str, range_attr: str | None = None) -> dict[str, Any]:
    ks = [{"AttributeName": hash_attr, "KeyType": "HASH"}]
    if range_attr:
        ks.append({"AttributeName": range_attr, "KeyType": "RANGE"})
    return {"IndexName": name, "KeySchema": ks, "Projection": {"ProjectionType": "ALL"}}


def definiciones(prefijo: str = "") -> list[dict[str, Any]]:
    a = lambda n, t: {"AttributeName": n, "AttributeType": t}  # noqa: E731
    return [
        dict(TableName=f"{prefijo}{T_CATEGORIAS}", BillingMode="PAY_PER_REQUEST",
             KeySchema=[{"AttributeName": "category_id", "KeyType": "HASH"}],
             AttributeDefinitions=[a("category_id", "S")]),
        dict(TableName=f"{prefijo}{T_PRODUCTOS}", BillingMode="PAY_PER_REQUEST",
             KeySchema=[{"AttributeName": "product_id", "KeyType": "HASH"}],
             AttributeDefinitions=[a("product_id", "S"), a("category_id", "S"), a("seller_id", "N"),
                                   a("created_at", "S"), a("search_bucket", "S"), a("title_lower", "S")],
             GlobalSecondaryIndexes=[_gsi("gsi_category", "category_id", "created_at"),
                                     _gsi("gsi_seller", "seller_id", "created_at"),
                                     _gsi("gsi_search", "search_bucket", "title_lower")]),
        dict(TableName=f"{prefijo}{T_VARIANTES}", BillingMode="PAY_PER_REQUEST",
             KeySchema=[{"AttributeName": "variant_id", "KeyType": "HASH"}],
             AttributeDefinitions=[a("variant_id", "S"), a("product_id", "S")],
             GlobalSecondaryIndexes=[_gsi("gsi_product", "product_id")]),
        dict(TableName=f"{prefijo}{T_RESENAS}", BillingMode="PAY_PER_REQUEST",
             KeySchema=[{"AttributeName": "product_id", "KeyType": "HASH"},
                        {"AttributeName": "user_id", "KeyType": "RANGE"}],
             AttributeDefinitions=[a("product_id", "S"), a("user_id", "N"), a("review_date", "S")],
             LocalSecondaryIndexes=[{"IndexName": "lsi_date",
                                     "KeySchema": [{"AttributeName": "product_id", "KeyType": "HASH"},
                                                   {"AttributeName": "review_date", "KeyType": "RANGE"}],
                                     "Projection": {"ProjectionType": "ALL"}}]),
    ]


def crear_tablas(cliente, prefijo: str = "", esperar: bool = True) -> list[str]:
    """Crea las tablas que no existan. `cliente` es un boto3 client de DynamoDB."""
    existentes: set[str] = set()
    for pagina in cliente.get_paginator("list_tables").paginate():
        existentes.update(pagina["TableNames"])
    creadas = []
    for d in definiciones(prefijo):
        if d["TableName"] in existentes:
            continue
        cliente.create_table(**d)
        creadas.append(d["TableName"])
    if esperar:
        for name in creadas:
            cliente.get_waiter("table_exists").wait(TableName=name)
            _esperar_indices(cliente, name)
    return creadas


def _esperar_indices(cliente, name: str, timeout: float = 120) -> None:
    limite = time.time() + timeout
    while time.time() < limite:
        t = cliente.describe_table(TableName=name)["Table"]
        if all(g.get("IndexStatus", "ACTIVE") == "ACTIVE" for g in t.get("GlobalSecondaryIndexes", [])):
            return
        time.sleep(1)
