"""AWS Lambda «mkt-productos-api» — CRUD REST de productos sobre DynamoDB, detrás de API Gateway.

Rutas (API Gateway HTTP API, integración Lambda proxy):
    GET    /productos                 ?limite=20&cursor=…&categoria=cat_laptops&q=lap
    GET    /productos/{id}            producto + sus variantes
    POST   /productos                 crea producto (+ variantes)
    PUT    /productos/{id}            modifica título, marca, descripción, categoría o estatus
    DELETE /productos/{id}            elimina producto, variantes, candados de SKU y reseñas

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
T_PRODUCTOS = db.Table(f"{PREFIJO}productos")
T_VARIANTES = db.Table(f"{PREFIJO}variantes_producto")
T_RESENAS = db.Table(f"{PREFIJO}resenas")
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


def _variantes(id_producto):
    items, start = [], None
    while True:
        kw = {"IndexName": "gsi_producto", "KeyConditionExpression": Key("id_producto").eq(id_producto)}
        if start:
            kw["ExclusiveStartKey"] = start
        r = T_VARIANTES.query(**kw)
        items += r.get("Items", [])
        start = r.get("LastEvaluatedKey")
        if not start:
            return items


# ------------------------------------------------------------------ operaciones
def listar(qs):
    limite = max(1, min(int(qs.get("limite", 20)), 100))
    kw = {"Limit": limite}
    if qs.get("cursor"):
        kw["ExclusiveStartKey"] = json.loads(base64.urlsafe_b64decode(qs["cursor"] + "==="))
    q = normalizar(qs.get("q"))
    if qs.get("categoria"):
        kw.update(IndexName="gsi_categoria", KeyConditionExpression=Key("id_categoria").eq(qs["categoria"]),
                  ScanIndexForward=False)
        r = T_PRODUCTOS.query(**kw)
    elif q:
        kw.update(IndexName="gsi_busqueda",
                  KeyConditionExpression=Key("bucket_busqueda").eq(bucket(q)) & Key("titulo_lower").begins_with(q))
        r = T_PRODUCTOS.query(**kw)
    else:
        r = T_PRODUCTOS.scan(**kw)
    lek = r.get("LastEvaluatedKey")
    siguiente = base64.urlsafe_b64encode(json.dumps(lek, cls=DecimalEncoder).encode()).decode().rstrip("=") if lek else None
    return resp(200, {"items": r.get("Items", []), "siguiente": siguiente})


def obtener(id_producto):
    item = T_PRODUCTOS.get_item(Key={"id_producto": id_producto}).get("Item")
    if not item:
        return resp(404, {"mensaje": "Producto no encontrado"})
    item["variantes"] = sorted(_variantes(id_producto), key=lambda v: v["sku"])
    return resp(200, item)


def crear(cuerpo):
    for campo in ("titulo", "id_categoria", "id_vendedor"):
        if not cuerpo.get(campo):
            return resp(400, {"mensaje": f"Falta el campo «{campo}»"})
    id_producto = cuerpo.get("id_producto") or uuid.uuid4().hex
    tl = normalizar(cuerpo["titulo"])
    variantes = cuerpo.get("variantes") or []
    try:
        precios = [_precio(v["precio"]) for v in variantes]
    except (ValueError, KeyError) as exc:
        return resp(400, {"mensaje": f"Variante inválida: {exc}"})
    item = {"id_producto": id_producto, "titulo": cuerpo["titulo"].strip(), "titulo_lower": tl,
            "bucket_busqueda": bucket(tl), "id_categoria": cuerpo["id_categoria"],
            "id_vendedor": int(cuerpo["id_vendedor"]), "marca": cuerpo.get("marca", ""),
            "descripcion": cuerpo.get("descripcion", ""), "estatus": cuerpo.get("estatus", "ACTIVO"),
            "fecha_creacion": ahora_iso(), "suma_calificacion": 0, "num_resenas": 0}
    if precios:
        item["precio_desde"] = min(precios)
    item = {k: v for k, v in item.items() if v != ""}
    try:
        T_PRODUCTOS.put_item(Item=item, ConditionExpression="attribute_not_exists(id_producto)")
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
            return resp(409, {"mensaje": "El producto ya existe"})
        raise
    cliente = db.meta.client
    for v, precio in zip(variantes, precios):
        id_v, sku = uuid.uuid4().hex, str(v["sku"]).strip().upper()
        try:
            cliente.transact_write_items(TransactItems=[
                {"Put": {"TableName": T_VARIANTES.name, "ConditionExpression": "attribute_not_exists(id_variante)",
                         "Item": {"id_variante": id_v, "id_producto": id_producto, "sku": sku, "precio": precio,
                                  "cantidad_stock": int(v.get("cantidad_stock", 0)),
                                  "atributos": v.get("atributos", {}), "estatus": "ACTIVO"}}},
                {"Put": {"TableName": T_VARIANTES.name, "ConditionExpression": "attribute_not_exists(id_variante)",
                         "Item": {"id_variante": f"SKU#{sku}", "id_variante_ref": id_v}}}])
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "TransactionCanceledException":
                eliminar(id_producto)
                return resp(409, {"mensaje": f"El SKU {sku} ya existe"})
            raise
    item["mensaje"] = "Producto agregado"
    return resp(201, item)


def modificar(id_producto, cuerpo):
    permitidos = {"titulo", "marca", "descripcion", "id_categoria", "estatus"}
    valores = {k: v for k, v in cuerpo.items() if k in permitidos}
    if not valores:
        return resp(400, {"mensaje": f"Nada que modificar. Campos permitidos: {sorted(permitidos)}"})
    if "estatus" in valores and valores["estatus"] not in ("ACTIVO", "INACTIVO"):
        return resp(400, {"mensaje": "estatus debe ser ACTIVO o INACTIVO"})
    if "titulo" in valores:
        tl = normalizar(valores["titulo"])
        valores["titulo_lower"], valores["bucket_busqueda"] = tl, bucket(tl)
    valores["fecha_modificacion"] = ahora_iso()
    nombres = {f"#k{i}": k for i, k in enumerate(valores)}
    vals = {f":v{i}": v for i, v in enumerate(valores.values())}
    try:
        r = T_PRODUCTOS.update_item(
            Key={"id_producto": id_producto}, ConditionExpression="attribute_exists(id_producto)",
            UpdateExpression="SET " + ", ".join(f"#k{i} = :v{i}" for i in range(len(valores))),
            ExpressionAttributeNames=nombres, ExpressionAttributeValues=vals, ReturnValues="ALL_NEW")
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
            return resp(404, {"mensaje": "Producto no encontrado"})
        raise
    return resp(200, {"mensaje": "Producto modificado", "producto": r["Attributes"]})


def eliminar(id_producto):
    r = T_PRODUCTOS.delete_item(Key={"id_producto": id_producto}, ReturnValues="ALL_OLD")
    if "Attributes" not in r:
        return resp(404, {"mensaje": "Producto no encontrado"})
    with T_VARIANTES.batch_writer() as lote:
        for v in _variantes(id_producto):
            lote.delete_item(Key={"id_variante": v["id_variante"]})
            lote.delete_item(Key={"id_variante": f"SKU#{v['sku']}"})
    resenas = T_RESENAS.query(KeyConditionExpression=Key("id_producto").eq(id_producto)).get("Items", [])
    with T_RESENAS.batch_writer() as lote:
        for x in resenas:
            lote.delete_item(Key={"id_producto": x["id_producto"], "id_usuario": x["id_usuario"]})
    return resp(200, {"mensaje": "Producto eliminado", "producto": r["Attributes"]})


# ------------------------------------------------------------------ enrutador
def lambda_handler(event, context):
    metodo = event.get("requestContext", {}).get("http", {}).get("method") or event.get("httpMethod", "GET")
    if metodo == "OPTIONS":
        return resp(204, {})
    params = event.get("pathParameters") or {}
    qs = event.get("queryStringParameters") or {}
    id_producto = params.get("id") or params.get("id_producto")
    try:
        cuerpo = event.get("body") or "{}"
        if event.get("isBase64Encoded"):
            cuerpo = base64.b64decode(cuerpo).decode()
        cuerpo = json.loads(cuerpo) if isinstance(cuerpo, str) else cuerpo
    except json.JSONDecodeError:
        return resp(400, {"mensaje": "El cuerpo no es JSON válido"})
    try:
        if metodo == "GET":
            return obtener(id_producto) if id_producto else listar(qs)
        if metodo == "POST":
            return crear(cuerpo)
        if metodo == "PUT" and id_producto:
            return modificar(id_producto, cuerpo)
        if metodo == "DELETE" and id_producto:
            return eliminar(id_producto)
        return resp(405, {"mensaje": f"Método {metodo} no soportado en esta ruta"})
    except ClientError as exc:
        print("Error de DynamoDB:", exc)
        return resp(500, {"mensaje": exc.response["Error"]["Message"]})
