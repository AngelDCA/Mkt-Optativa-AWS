"""AWS Lambda «mkt-products-api» — CRUD REST de productos sobre DynamoDB, detrás de API Gateway.

Rutas (API Gateway HTTP API, integración Lambda proxy) — todo en inglés:
    GET    /products                  ?limit=20&cursor=…&category=cat_laptops&q=lap
    GET    /products/{id}             producto + sus variantes ("variants")
    POST   /products                  crea producto (+ variants)
    PUT    /products/{id}             modifica title, brand, description, category_id o status
    DELETE /products/{id}             elimina producto, variantes, candados de SKU y reseñas

Runtime: Python 3.12 · Rol: LabRole (AWS Academy) · Variables de entorno: TABLA_PREFIJO (opcional)
Mantiene EXACTAMENTE el mismo formato de ítems que la aplicación Flask (core/catalogo/dynamo.py).
"""
import base64
import json
import os
import re
import unicodedata
import uuid
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation

import boto3
from boto3.dynamodb.conditions import Attr, Key
from botocore.exceptions import ClientError

PREFIJO = os.environ.get("TABLA_PREFIJO", "")
db = boto3.resource("dynamodb")
T_PRODUCTOS = db.Table(f"{PREFIJO}products")
T_VARIANTES = db.Table(f"{PREFIJO}product_variants")
T_RESENAS = db.Table(f"{PREFIJO}reviews")
CORS = {"Access-Control-Allow-Origin": "*", "Access-Control-Allow-Headers": "Content-Type",
        "Access-Control-Allow-Methods": "GET,POST,PUT,DELETE,OPTIONS", "Content-Type": "application/json"}


class DecimalEncoder(json.JSONEncoder):
    """DynamoDB devuelve números como Decimal: JSON no los conoce."""
    def default(self, o):
        if isinstance(o, Decimal):
            return int(o) if o == o.to_integral_value() else float(o)
        return super().default(o)


def resp(codigo, cuerpo):
    return {"statusCode": codigo, "headers": CORS, "body": json.dumps(cuerpo, cls=DecimalEncoder, ensure_ascii=False)}


def normalizar(t):
    t = "".join(c for c in unicodedata.normalize("NFKD", t or "") if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", t.lower()).strip()


def bucket(t):
    c = t[:1]
    return c if c and c.isascii() and c.isalnum() else "#"


def ahora_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _precio(v):
    try:
        p = Decimal(str(v)).quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError):
        raise ValueError("precio no válido")
    if not Decimal("0.01") <= p <= Decimal("10000000"):
        raise ValueError("el precio debe estar entre 0.01 y 10,000,000")
    return p


def _variantes(product_id):
    items, start = [], None
    while True:
        kw = {"IndexName": "gsi_product", "KeyConditionExpression": Key("product_id").eq(product_id)}
        if start:
            kw["ExclusiveStartKey"] = start
        r = T_VARIANTES.query(**kw)
        items += r.get("Items", [])
        start = r.get("LastEvaluatedKey")
        if not start:
            return items


# ------------------------------------------------------------------ operaciones
def listar(qs):
    limite = max(1, min(int(qs.get("limit", 20)), 100))
    kw = {"Limit": limite}
    if qs.get("cursor"):
        kw["ExclusiveStartKey"] = json.loads(base64.urlsafe_b64decode(qs["cursor"] + "==="))
    q = normalizar(qs.get("q"))
    if qs.get("category"):
        kw.update(IndexName="gsi_category", KeyConditionExpression=Key("category_id").eq(qs["category"]),
                  ScanIndexForward=False)
        r = T_PRODUCTOS.query(**kw)
    elif q:
        kw.update(IndexName="gsi_search",
                  KeyConditionExpression=Key("search_bucket").eq(bucket(q)) & Key("title_lower").begins_with(q))
        r = T_PRODUCTOS.query(**kw)
    else:
        r = T_PRODUCTOS.scan(**kw)
    lek = r.get("LastEvaluatedKey")
    siguiente = base64.urlsafe_b64encode(json.dumps(lek, cls=DecimalEncoder).encode()).decode().rstrip("=") if lek else None
    return resp(200, {"items": r.get("Items", []), "next": siguiente})


def obtener(product_id):
    item = T_PRODUCTOS.get_item(Key={"product_id": product_id}).get("Item")
    if not item:
        return resp(404, {"message": "Producto no encontrado"})
    item["variants"] = sorted(_variantes(product_id), key=lambda v: v["sku"])
    return resp(200, item)


def crear(cuerpo):
    for campo in ("title", "category_id", "seller_id"):
        if not cuerpo.get(campo):
            return resp(400, {"message": f"Falta el campo «{campo}»"})
    product_id = cuerpo.get("product_id") or uuid.uuid4().hex
    tl = normalizar(cuerpo["title"])
    variantes = cuerpo.get("variants") or []
    try:
        precios = [_precio(v["price"]) for v in variantes]
    except (ValueError, KeyError) as exc:
        return resp(400, {"message": f"Variante inválida: {exc}"})
    item = {"product_id": product_id, "title": cuerpo["title"].strip(), "title_lower": tl,
            "search_bucket": bucket(tl), "category_id": cuerpo["category_id"],
            "seller_id": int(cuerpo["seller_id"]), "brand": cuerpo.get("brand", ""),
            "description": cuerpo.get("description", ""), "status": cuerpo.get("status", "ACTIVE"),
            "created_at": ahora_iso(), "rating_sum": 0, "review_count": 0}
    if precios:
        item["min_price"] = min(precios)
    item = {k: v for k, v in item.items() if v != ""}
    try:
        T_PRODUCTOS.put_item(Item=item, ConditionExpression="attribute_not_exists(product_id)")
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
            return resp(409, {"message": "El producto ya existe"})
        raise
    cliente = db.meta.client
    for v, price in zip(variantes, precios):
        id_v, sku = uuid.uuid4().hex, str(v["sku"]).strip().upper()
        try:
            cliente.transact_write_items(TransactItems=[
                {"Put": {"TableName": T_VARIANTES.name, "ConditionExpression": "attribute_not_exists(variant_id)",
                         "Item": {"variant_id": id_v, "product_id": product_id, "sku": sku, "price": price,
                                  "stock_quantity": int(v.get("stock_quantity", 0)),
                                  "attributes": v.get("attributes", {}), "status": "ACTIVE"}}},
                {"Put": {"TableName": T_VARIANTES.name, "ConditionExpression": "attribute_not_exists(variant_id)",
                         "Item": {"variant_id": f"SKU#{sku}", "variant_ref": id_v}}}])
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "TransactionCanceledException":
                eliminar(product_id)
                return resp(409, {"message": f"El SKU {sku} ya existe"})
            raise
    item["message"] = "Producto agregado"
    return resp(201, item)


def modificar(product_id, cuerpo):
    permitidos = {"title", "brand", "description", "category_id", "status"}
    valores = {k: v for k, v in cuerpo.items() if k in permitidos}
    if not valores:
        return resp(400, {"message": f"Nada que modificar. Campos permitidos: {sorted(permitidos)}"})
    if "status" in valores and valores["status"] not in ("ACTIVE", "INACTIVE"):
        return resp(400, {"message": "status debe ser ACTIVE o INACTIVE"})
    if "title" in valores:
        tl = normalizar(valores["title"])
        valores["title_lower"], valores["search_bucket"] = tl, bucket(tl)
    valores["updated_at"] = ahora_iso()
    nombres = {f"#k{i}": k for i, k in enumerate(valores)}
    vals = {f":v{i}": v for i, v in enumerate(valores.values())}
    try:
        r = T_PRODUCTOS.update_item(
            Key={"product_id": product_id}, ConditionExpression="attribute_exists(product_id)",
            UpdateExpression="SET " + ", ".join(f"#k{i} = :v{i}" for i in range(len(valores))),
            ExpressionAttributeNames=nombres, ExpressionAttributeValues=vals, ReturnValues="ALL_NEW")
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
            return resp(404, {"message": "Producto no encontrado"})
        raise
    return resp(200, {"message": "Producto modificado", "product": r["Attributes"]})


def eliminar(product_id):
    r = T_PRODUCTOS.delete_item(Key={"product_id": product_id}, ReturnValues="ALL_OLD")
    if "Attributes" not in r:
        return resp(404, {"message": "Producto no encontrado"})
    with T_VARIANTES.batch_writer() as lote:
        for v in _variantes(product_id):
            lote.delete_item(Key={"variant_id": v["variant_id"]})
            lote.delete_item(Key={"variant_id": f"SKU#{v['sku']}"})
    resenas = T_RESENAS.query(KeyConditionExpression=Key("product_id").eq(product_id)).get("Items", [])
    with T_RESENAS.batch_writer() as lote:
        for x in resenas:
            lote.delete_item(Key={"product_id": x["product_id"], "user_id": x["user_id"]})
    return resp(200, {"message": "Producto eliminado", "product": r["Attributes"]})


# ------------------------------------------------------------------ enrutador
def lambda_handler(event, context):
    metodo = event.get("requestContext", {}).get("http", {}).get("method") or event.get("httpMethod", "GET")
    if metodo == "OPTIONS":
        return resp(204, {})
    params = event.get("pathParameters") or {}
    qs = event.get("queryStringParameters") or {}
    product_id = params.get("id") or params.get("product_id")
    try:
        cuerpo = event.get("body") or "{}"
        if event.get("isBase64Encoded"):
            cuerpo = base64.b64decode(cuerpo).decode()
        cuerpo = json.loads(cuerpo) if isinstance(cuerpo, str) else cuerpo
    except json.JSONDecodeError:
        return resp(400, {"message": "El cuerpo no es JSON válido"})
    try:
        if metodo == "GET":
            return obtener(product_id) if product_id else listar(qs)
        if metodo == "POST":
            return crear(cuerpo)
        if metodo == "PUT" and product_id:
            return modificar(product_id, cuerpo)
        if metodo == "DELETE" and product_id:
            return eliminar(product_id)
        return resp(405, {"message": f"Método {metodo} no soportado en esta ruta"})
    except ClientError as exc:
        print("Error de DynamoDB:", exc)
        return resp(500, {"message": exc.response["Error"]["Message"]})
