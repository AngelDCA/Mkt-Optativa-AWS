"""AWS Lambda «mkt-update-price» — actualiza el precio de UNA variante (equivalente serverless
de un stored procedure: DynamoDB no tiene SP).

  1. valida el precio (0.01 … 10,000,000, dos decimales)
  2. UpdateItem condicional en product_variants (la variante debe existir)
  3. recalcula products.min_price = mínimo de las variantes ACTIVAS (el «desde $…» del catálogo)

Se puede invocar de dos formas:
  * Desde la app Flask con boto3  → evento {"variant_id": "…", "price": "499.90"}
  * Desde API Gateway (PUT /variants/{id}/price, cuerpo {"price": 499.90})

Runtime: Python 3.12 · Rol: LabRole · Variables de entorno: TABLA_PREFIJO (opcional)
"""
import json
import os
from decimal import Decimal, InvalidOperation

import boto3
from boto3.dynamodb.conditions import Key
from botocore.exceptions import ClientError

db = boto3.resource("dynamodb")


def resp(codigo, cuerpo):
    return {"statusCode": codigo, "headers": {"Content-Type": "application/json", "Access-Control-Allow-Origin": "*"},
            "body": json.dumps(cuerpo, ensure_ascii=False, default=str)}


def lambda_handler(event, context):
    prefijo = event.get("prefijo_tablas") or os.environ.get("TABLA_PREFIJO", "")
    t_var, t_prod = db.Table(f"{prefijo}product_variants"), db.Table(f"{prefijo}products")
    if "body" in event:  # llamada desde API Gateway
        cuerpo = json.loads(event.get("body") or "{}")
        variant_id = (event.get("pathParameters") or {}).get("id") or cuerpo.get("variant_id")
        precio_txt = cuerpo.get("price")
    else:                # invocación directa (boto3 desde Flask)
        variant_id, precio_txt = event.get("variant_id"), event.get("price")

    try:
        price = Decimal(str(precio_txt)).quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError, TypeError):
        return resp(400, {"message": "Precio no válido."})
    if not variant_id or not Decimal("0.01") <= price <= Decimal("10000000"):
        return resp(400, {"message": "El precio debe estar entre $0.01 y $10,000,000."})

    try:
        r = t_var.update_item(Key={"variant_id": variant_id}, UpdateExpression="SET price = :p",
                              ConditionExpression="attribute_exists(product_id)",
                              ExpressionAttributeValues={":p": price}, ReturnValues="ALL_NEW")
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
            return resp(404, {"message": "La variante no existe."})
        raise
    product_id = r["Attributes"]["product_id"]

    variantes = t_var.query(IndexName="gsi_product",
                            KeyConditionExpression=Key("product_id").eq(product_id)).get("Items", [])
    activos = [v["price"] for v in variantes if v.get("status", "ACTIVE") == "ACTIVE"]
    if activos:
        t_prod.update_item(Key={"product_id": product_id}, UpdateExpression="SET min_price = :p",
                           ExpressionAttributeValues={":p": min(activos)})
    print(f"Precio actualizado: variante={variant_id} producto={product_id} price={price}")
    return resp(200, {"message": "Precio actualizado", "variant_id": variant_id, "product_id": product_id,
                      "price": str(price), "min_price": str(min(activos)) if activos else None})
