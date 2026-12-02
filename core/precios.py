"""Actualización de precios de variantes.

Los precios viven en DynamoDB (tabla product_variants), donde NO existen stored procedures.
Su equivalente serverless es la función AWS Lambda «mkt-update-price»
(aws/lambdas/mkt_update_price/lambda_function.py), que:
  1. valida el precio,
  2. actualiza la variante con un UpdateItem condicional,
  3. recalcula products.min_price (el «desde $…» de las tarjetas del catálogo).

Si la variable MKT_LAMBDA_PRECIOS tiene el nombre de la función, la app la invoca con boto3
(lambda:InvokeFunction, permitido por LabRole en AWS Academy). Si está vacía, ejecuta la misma
lógica localmente (modo demo o desarrollo sin Lambda).
"""
from __future__ import annotations

import json
from decimal import Decimal

from . import trazas
from .catalogo.base import CatalogoBase
from .errors import ErrorConexion, ErrorNoEncontrado, ErrorValidacion
from .models import Variante
from .util import dinero


class ServicioPrecios:
    def __init__(self, catalogo: CatalogoBase, nombre_lambda: str = "", region: str = "us-east-1",
                 prefijo_tablas: str = ""):
        self.catalogo = catalogo
        self.nombre_lambda = nombre_lambda
        self.region = region
        self.prefijo_tablas = prefijo_tablas
        self._cliente = None

    @property
    def usa_lambda(self) -> bool:
        return bool(self.nombre_lambda)

    def _lambda(self):
        if self._cliente is None:
            import boto3
            self._cliente = boto3.client("lambda", region_name=self.region)
        return self._cliente

    def actualizar(self, variant_id: str, price: Decimal) -> Variante:
        price = dinero(price)
        if not self.usa_lambda:
            trazas.anotar(trazas.Proceso("PY", "actualizar_precio (local)", "DynamoDB · product_variants",
                                         "Actualiza el precio y recalcula products.min_price.", simulado=True))
            return self.catalogo.actualizar_variante(variant_id, price=price)

        trazas.anotar(trazas.Proceso("LAMBDA", self.nombre_lambda, "DynamoDB · product_variants",
                                     "Función Lambda que actualiza el precio y recalcula min_price."))
        try:
            resp = self._lambda().invoke(
                FunctionName=self.nombre_lambda, InvocationType="RequestResponse",
                Payload=json.dumps({"variant_id": variant_id, "price": str(price),
                                    "prefijo_tablas": self.prefijo_tablas}).encode())
            cuerpo = json.loads(resp["Payload"].read() or b"{}")
        except Exception as exc:  # noqa: BLE001
            raise ErrorConexion(f"No se pudo invocar la Lambda «{self.nombre_lambda}»: {exc}") from exc
        if resp.get("FunctionError"):
            raise ErrorConexion(f"La Lambda «{self.nombre_lambda}» falló: {cuerpo.get('errorMessage', cuerpo)}")
        estado = int(cuerpo.get("statusCode", 200))
        datos = json.loads(cuerpo["body"]) if isinstance(cuerpo.get("body"), str) else cuerpo
        if estado == 404:
            raise ErrorNoEncontrado(datos.get("message", "La variante no existe."))
        if estado == 400:
            raise ErrorValidacion(datos.get("message", "Precio no válido."))
        if estado >= 300:
            raise ErrorConexion(datos.get("message", f"La Lambda respondió {estado}."))
        variantes = self.catalogo.obtener_variantes([variant_id])
        if variant_id not in variantes:
            raise ErrorNoEncontrado("La variante no existe.")
        return variantes[variant_id]
