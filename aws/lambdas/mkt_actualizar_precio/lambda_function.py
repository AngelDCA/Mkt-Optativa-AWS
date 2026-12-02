"""AWS Lambda «mkt-actualizar-precio» — actualiza el precio de UNA variante (equivalente serverless
de un stored procedure: DynamoDB no tiene SP).

  1. valida el precio (0.01 … 10,000,000, dos decimales)
  2. UpdateItem condicional en variantes_producto (la variante debe existir)
  3. recalcula productos.precio_desde = mínimo de las variantes ACTIVAS (el «desde $…» del catálogo)

Se puede invocar de dos formas:
  * Desde la app Flask con boto3  → evento {"id_variante": "…", "precio": "499.90"}
  * Desde API Gateway (PUT /variantes/{id}/precio, cuerpo {"precio": 499.90})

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
    t_var, t_prod = db.Table(f"{prefijo}variantes_producto"), db.Table(f"{prefijo}productos")
    if "body" in event:  # llamada desde API Gateway
        cuerpo = json.loads(event.get("body") or "{}")
        id_variante = (event.get("pathParameters") or {}).get("id") or cuerpo.get("id_variante")
        precio_txt = cuerpo.get("precio")
    else:                # invocación directa (boto3 desde Flask)
        id_variante, precio_txt = event.get("id_variante"), event.get("precio")

    try:
        precio = Decimal(str(precio_txt)).quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError, TypeError):
        return resp(400, {"mensaje": "Precio no válido."})
    if not id_variante or not Decimal("0.01") <= precio <= Decimal("10000000"):
        return resp(400, {"mensaje": "El precio debe estar entre $0.01 y $10,000,000."})

    try:
        r = t_var.update_item(Key={"id_variante": id_variante}, UpdateExpression="SET precio = :p",
                              ConditionExpression="attribute_exists(id_producto)",
                              ExpressionAttributeValues={":p": precio}, ReturnValues="ALL_NEW")
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
            return resp(404, {"mensaje": "La variante no existe."})
        raise
    id_producto = r["Attributes"]["id_producto"]

    variantes = t_var.query(IndexName="gsi_producto",
                            KeyConditionExpression=Key("id_producto").eq(id_producto)).get("Items", [])
    activos = [v["precio"] for v in variantes if v.get("estatus", "ACTIVO") == "ACTIVO"]
    if activos:
        t_prod.update_item(Key={"id_producto": id_producto}, UpdateExpression="SET precio_desde = :p",
                           ExpressionAttributeValues={":p": min(activos)})
    print(f"Precio actualizado: variante={id_variante} producto={id_producto} precio={precio}")
    return resp(200, {"mensaje": "Precio actualizado", "id_variante": id_variante, "id_producto": id_producto,
                      "precio": str(precio), "precio_desde": str(min(activos)) if activos else None})
