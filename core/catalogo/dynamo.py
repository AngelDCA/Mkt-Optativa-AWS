"""Catálogo sobre DynamoDB (boto3).

Reglas de oro que sigue este módulo:
  * NUNCA se hace Scan completo: todo es Query por índice o Scan con `Limit` paginado.
  * Los cursores son el LastEvaluatedKey codificado (el cliente no ve la estructura).
  * Operaciones multi-ítem (stock de varias variantes, reseña + promedio, SKU único)
    usan TransactWriteItems → todo o nada.
  * Un cliente boto3 *resource* por hilo (los resources no son thread-safe y la UI
    ejecuta las consultas en un pool de hilos).
"""
from __future__ import annotations

import functools
import logging
import threading
import time
from collections import defaultdict
from decimal import Decimal
from typing import Any, Callable, Iterable

import boto3
from boto3.dynamodb.conditions import Attr, Key
from botocore.config import Config as BotoConfig
from botocore.exceptions import BotoCoreError, ClientError

from ..errors import (ErrorConexion, ErrorConflicto, ErrorMarketplace, ErrorNoEncontrado, ErrorStock)
from ..models import (Categoria, EstadoConexion, Pagina, Producto, ProductoResumen, Resena, Variante)
from ..util import (a_iso, search_bucket, codificar_cursor, de_iso, decodificar_cursor, normalizar, utcnow)
from .base import CatalogoBase
from .esquema import CLAVES_CURSOR, T_CATEGORIAS, T_PRODUCTOS, T_RESENAS, T_VARIANTES

log = logging.getLogger(__name__)

MAX_EVALUADOS = 3000          # tope de ítems leídos por petición cuando el filtro descarta mucho
MAX_TRANSACCION = 100         # límite de DynamoDB por TransactWriteItems


# =============================================================================== conversiones
def _entero(v: Any, defecto: int = 0) -> int:
    return int(v) if v is not None else defecto


def _decimal(v: Any) -> Decimal | None:
    return None if v is None else Decimal(str(v))


def _limpiar(item: dict[str, Any]) -> dict[str, Any]:
    """Python → DynamoDB: descarta None y cadenas vacías, floats → Decimal."""
    salida: dict[str, Any] = {}
    for k, v in item.items():
        if v is None or v == "":
            continue
        salida[k] = Decimal(str(v)) if isinstance(v, float) else v
    return salida


def _combinar(*condiciones):
    resultado = None
    for c in condiciones:
        if c is not None:
            resultado = c if resultado is None else resultado & c
    return resultado


def _resumen(i: dict[str, Any]) -> ProductoResumen:
    n = _entero(i.get("review_count"))
    suma = float(i.get("rating_sum", 0))
    return ProductoResumen(
        product_id=i["product_id"], title=i["title"], category_id=i["category_id"],
        seller_id=_entero(i["seller_id"]), brand=i.get("brand", ""), status=i.get("status", "ACTIVE"),
        created_at=de_iso(i.get("created_at")), min_price=_decimal(i.get("min_price")),
        average_rating=round(suma / n, 2) if n else None, review_count=n,
        image_url=i.get("image_url", ""))


def _variante(i: dict[str, Any]) -> Variante:
    return Variante(
        variant_id=i["variant_id"], product_id=i["product_id"], sku=i["sku"],
        price=Decimal(str(i["price"])), stock_quantity=_entero(i.get("stock_quantity")),
        attributes={str(k): str(v) for k, v in (i.get("attributes") or {}).items()},
        status=i.get("status", "ACTIVE"))


def _resena(i: dict[str, Any]) -> Resena:
    return Resena(
        review_id=i.get("review_id", ""), product_id=i["product_id"], user_id=_entero(i["user_id"]),
        rating=_entero(i["rating"]), comment=i.get("comment", ""),
        user_name=i.get("user_name", ""), review_date=de_iso(i.get("review_date")))


def _item_producto(p: Producto) -> dict[str, Any]:
    tl = normalizar(p.title)
    return _limpiar({
        "product_id": p.product_id, "seller_id": int(p.seller_id), "category_id": p.category_id,
        "title": p.title, "title_lower": tl, "search_bucket": search_bucket(tl),
        "description": p.description, "brand": p.brand, "status": p.status,
        "created_at": a_iso(p.created_at or utcnow()), "min_price": p.min_price,
        "image_url": p.image_url, "specifications": dict(p.specifications) or None,
        "rating_sum": 0, "review_count": 0})


def _item_variante(v: Variante) -> dict[str, Any]:
    return _limpiar({
        "variant_id": v.variant_id, "product_id": v.product_id, "sku": v.sku, "price": v.price,
        "stock_quantity": int(v.stock_quantity), "attributes": dict(v.attributes), "status": v.status})


# =============================================================================== traducción de errores
def _desde_client_error(exc: ClientError) -> ErrorMarketplace:
    codigo = exc.response.get("Error", {}).get("Code", "")
    mensaje = exc.response.get("Error", {}).get("Message", str(exc))
    if codigo == "ResourceNotFoundException":
        return ErrorConexion("Falta una tabla o índice de DynamoDB. Ejecuta scripts/crear_tablas_dynamodb.py "
                             f"(detalle: {mensaje})")
    if codigo in {"AccessDeniedException", "UnrecognizedClientException", "InvalidSignatureException",
                  "ExpiredTokenException", "ExpiredToken", "InvalidClientTokenId", "UnauthorizedOperation"}:
        return ErrorConexion(f"AWS rechazó las credenciales o permisos ({codigo}). Revisa tu perfil/rol de IAM.")
    if codigo in {"ProvisionedThroughputExceededException", "ThrottlingException", "RequestLimitExceeded"}:
        return ErrorConexion("DynamoDB está limitando las peticiones. Intenta de nuevo en unos segundos.")
    return ErrorConexion(f"Error de DynamoDB ({codigo}): {mensaje}")


def _traducir(fn: Callable) -> Callable:
    @functools.wraps(fn)
    def envoltura(self, *args, **kwargs):
        try:
            return fn(self, *args, **kwargs)
        except ErrorMarketplace:
            raise
        except ClientError as exc:
            raise _desde_client_error(exc) from exc
        except BotoCoreError as exc:
            raise ErrorConexion(f"No se pudo conectar con DynamoDB: {exc}") from exc

    return envoltura


# =============================================================================== catálogo
class CatalogoDynamo(CatalogoBase):
    def __init__(self, region: str = "us-east-1", prefijo: str = "", endpoint: str | None = None):
        self._region = region
        self._endpoint = endpoint
        self._local = threading.local()
        self.t_categorias = f"{prefijo}{T_CATEGORIAS}"
        self.t_productos = f"{prefijo}{T_PRODUCTOS}"
        self.t_variantes = f"{prefijo}{T_VARIANTES}"
        self.t_resenas = f"{prefijo}{T_RESENAS}"

    # ------------------------------------------------------------------ infraestructura
    @property
    def _db(self):
        db = getattr(self._local, "db", None)
        if db is None:
            sesion = boto3.session.Session(region_name=self._region)
            db = sesion.resource(
                "dynamodb", endpoint_url=self._endpoint,
                config=BotoConfig(retries={"max_attempts": 6, "mode": "standard"}, connect_timeout=5,
                                  read_timeout=15, max_pool_connections=20))
            self._local.db = db
        return db

    def _t(self, name: str):
        return self._db.Table(name)

    @property
    def _cliente(self):
        return self._db.meta.client

    def _leer(self, tabla: str, *, indice: str | None = None, clave=None, filtro=None, adelante: bool = True,
              limite: int, inicio: dict | None = None, claves_cursor: tuple[str, ...],
              sobrelectura: int = 0, max_evaluados: int = MAX_EVALUADOS) -> tuple[list[dict], dict | None]:
        """Lee hasta `limite` ítems que pasen el filtro. Devuelve (ítems, última_clave|None).
        `última_clave` != None ⇒ aún puede haber más resultados."""
        t = self._t(tabla)
        items: list[dict] = []
        evaluados = 0
        start = inicio
        while True:
            faltan = limite - len(items)
            params: dict[str, Any] = {"Limit": max(faltan, sobrelectura) if filtro is not None else faltan}
            if indice:
                params["IndexName"] = indice
            if clave is not None:
                params["KeyConditionExpression"] = clave
            if filtro is not None:
                params["FilterExpression"] = filtro
            if not adelante:
                params["ScanIndexForward"] = False
            if start:
                params["ExclusiveStartKey"] = start
            resp = t.query(**params) if clave is not None else t.scan(**params)
            obtenidos = resp.get("Items", [])
            evaluados += resp.get("ScannedCount", len(obtenidos))
            lek = resp.get("LastEvaluatedKey")
            if len(obtenidos) > faltan:           # sobrelectura: nos quedamos solo con lo necesario
                obtenidos = obtenidos[:faltan]
                items += obtenidos
                ultimo = obtenidos[-1]
                return items, {k: ultimo[k] for k in claves_cursor}
            items += obtenidos
            if not lek:
                return items, None
            start = lek
            if len(items) >= limite or evaluados >= max_evaluados:
                return items, lek

    def _batch_get(self, tabla: str, atributo_clave: str, ids: Iterable[str]) -> list[dict]:
        ids = list({i for i in ids})
        resultado: list[dict] = []
        for k in range(0, len(ids), 100):
            pendientes = {tabla: {"Keys": [{atributo_clave: i} for i in ids[k:k + 100]]}}
            intentos = 0
            while pendientes and intentos < 8:
                resp = self._db.batch_get_item(RequestItems=pendientes)
                resultado += resp.get("Responses", {}).get(tabla, [])
                pendientes = resp.get("UnprocessedKeys") or {}
                if pendientes:
                    intentos += 1
                    time.sleep(0.05 * 2 ** intentos)
        return resultado

    # ------------------------------------------------------------------ categorías
    def listar_categorias(self) -> list[Categoria]:
        items, start = [], None
        t = self._t(self.t_categorias)
        while True:
            resp = t.scan(**({"ExclusiveStartKey": start} if start else {}))
            items += resp.get("Items", [])
            start = resp.get("LastEvaluatedKey")
            if not start:
                break
        return [Categoria(category_id=i["category_id"], name=i["name"], slug=i["slug"],
                          parent_category_id=i.get("parent_category_id"), status=i.get("status", "ACTIVE"))
                for i in items]

    def guardar_categoria(self, categoria: Categoria, *, crear: bool) -> Categoria:
        # El slug debe ser único. La tabla es pequeña, así que se verifica leyéndola completa.
        for c in self.listar_categorias():
            if c.slug == categoria.slug and c.category_id != categoria.category_id:
                raise ErrorConflicto(f"Ya existe una categoría con el slug «{categoria.slug}».")
        item = _limpiar({"category_id": categoria.category_id, "parent_category_id": categoria.parent_category_id,
                         "name": categoria.name, "slug": categoria.slug, "status": categoria.status})
        condicion = "attribute_not_exists(category_id)" if crear else "attribute_exists(category_id)"
        try:
            self._t(self.t_categorias).put_item(Item=item, ConditionExpression=condicion)
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                raise (ErrorConflicto("La categoría ya existe.") if crear
                       else ErrorNoEncontrado("La categoría no existe.")) from exc
            raise
        return categoria

    # ------------------------------------------------------------------ productos
    def listar_productos(self, *, ids_categoria=None, q=None, en_cualquier_parte=False, seller_id=None,
                         solo_activos=True, cursor=None, limite=24) -> Pagina[ProductoResumen]:
        cur = decodificar_cursor(cursor) or {}
        q = normalizar(q) or None
        activo = Attr("status").eq("ACTIVE") if solo_activos else None

        def pagina(items, lek) -> Pagina[ProductoResumen]:
            return Pagina([_resumen(i) for i in items], codificar_cursor({"k": lek}) if lek else None)

        if seller_id is not None:
            items, lek = self._leer(self.t_productos, indice="gsi_seller",
                                    clave=Key("seller_id").eq(int(seller_id)), filtro=activo, adelante=False,
                                    limite=limite, inicio=cur.get("k"), claves_cursor=CLAVES_CURSOR["gsi_seller"])
            return pagina(items, lek)

        if ids_categoria:
            filtro = _combinar(activo, Attr("title_lower").contains(q) if q else None)
            pos, clave_actual = int(cur.get("c", 0)), cur.get("k")
            items: list[dict] = []
            while pos < len(ids_categoria) and len(items) < limite:
                lote, lek = self._leer(
                    self.t_productos, indice="gsi_category", clave=Key("category_id").eq(ids_categoria[pos]),
                    filtro=filtro, adelante=False, limite=limite - len(items), inicio=clave_actual,
                    claves_cursor=CLAVES_CURSOR["gsi_category"], sobrelectura=200 if q else 0)
                items += lote
                if lek is None:
                    pos, clave_actual = pos + 1, None   # categoría agotada → siguiente
                else:
                    clave_actual = lek                   # página llena o tope de lectura
                    break
            hay_mas = pos < len(ids_categoria)
            return Pagina([_resumen(i) for i in items],
                          codificar_cursor({"c": pos, "k": clave_actual}) if hay_mas else None)

        if q and not en_cualquier_parte:
            clave = Key("search_bucket").eq(search_bucket(q)) & Key("title_lower").begins_with(q)
            items, lek = self._leer(self.t_productos, indice="gsi_search", clave=clave, filtro=activo,
                                    limite=limite, inicio=cur.get("k"), claves_cursor=CLAVES_CURSOR["gsi_search"])
            return pagina(items, lek)

        filtro = _combinar(activo, Attr("title_lower").contains(q) if q else None)
        items, lek = self._leer(self.t_productos, filtro=filtro, limite=limite, inicio=cur.get("k"),
                                claves_cursor=CLAVES_CURSOR["tabla_productos"],
                                sobrelectura=500 if q else 0)
        return pagina(items, lek)

    def obtener_producto(self, product_id: str) -> Producto | None:
        item = self._t(self.t_productos).get_item(Key={"product_id": product_id}).get("Item")
        if not item:
            return None
        base = _resumen(item)
        return Producto(**{**base.__dict__}, description=item.get("description", ""),
                        specifications={str(k): str(v) for k, v in (item.get("specifications") or {}).items()},
                        variantes=self.variantes_de_producto(product_id))

    def obtener_productos(self, ids: Iterable[str]) -> dict[str, ProductoResumen]:
        return {i["product_id"]: _resumen(i) for i in self._batch_get(self.t_productos, "product_id", ids)}

    def crear_producto(self, *, product_id, seller_id, category_id, title, description, brand,
                       status="ACTIVE", image_url="", specifications=None) -> Producto:
        p = Producto(product_id=product_id, title=title, category_id=category_id,
                     seller_id=int(seller_id), brand=brand, status=status, created_at=utcnow(),
                     description=description, image_url=image_url or "",
                     specifications=dict(specifications or {}))
        try:
            self._t(self.t_productos).put_item(Item=_item_producto(p),
                                               ConditionExpression="attribute_not_exists(product_id)")
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                raise ErrorConflicto("El producto ya existe.") from exc
            raise
        return p

    def actualizar_producto(self, product_id: str, campos: dict) -> Producto:
        permitidos = {"title", "description", "brand", "category_id", "status", "image_url", "specifications"}
        valores = {k: v for k, v in campos.items() if k in permitidos}
        quitar = [k for k, v in valores.items() if v in ("", None, {})]   # DynamoDB no guarda vacíos: REMOVE
        valores = {k: v for k, v in valores.items() if k not in quitar}
        if "title" in valores:
            tl = normalizar(valores["title"])
            valores["title_lower"], valores["search_bucket"] = tl, search_bucket(tl)
        if valores or quitar:
            sets, nombres, vals = [], {}, {}
            for n, (k, v) in enumerate(valores.items()):
                nombres[f"#n{n}"], vals[f":v{n}"] = k, v
                sets.append(f"#n{n} = :v{n}")
            expresion = ("SET " + ", ".join(sets)) if sets else ""
            if quitar:
                for m, k in enumerate(quitar):
                    nombres[f"#r{m}"] = k
                expresion += (" " if expresion else "") + "REMOVE " + ", ".join(f"#r{m}" for m in range(len(quitar)))
            extra = {"ExpressionAttributeValues": vals} if vals else {}
            try:
                self._t(self.t_productos).update_item(
                    Key={"product_id": product_id}, UpdateExpression=expresion,
                    ExpressionAttributeNames=nombres, **extra,
                    ConditionExpression="attribute_exists(product_id)")
            except ClientError as exc:
                if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                    raise ErrorNoEncontrado("El producto no existe.") from exc
                raise
        p = self.obtener_producto(product_id)
        if not p:
            raise ErrorNoEncontrado("El producto no existe.")
        return p

    def eliminar_producto_fisico(self, product_id: str) -> None:
        variantes = self.variantes_de_producto(product_id)
        with self._t(self.t_variantes).batch_writer() as lote:
            for v in variantes:
                lote.delete_item(Key={"variant_id": v.variant_id})
                lote.delete_item(Key={"variant_id": f"SKU#{v.sku}"})
        self._t(self.t_productos).delete_item(Key={"product_id": product_id})
        # reseñas del producto (PK id_producto): se borran para no dejar huérfanas
        t_res, start = self._t(self.t_resenas), None
        while True:
            params: dict[str, Any] = {"KeyConditionExpression": Key("product_id").eq(product_id),
                                      "ProjectionExpression": "product_id, user_id"}
            if start:
                params["ExclusiveStartKey"] = start
            resp = t_res.query(**params)
            with t_res.batch_writer() as lote:
                for r in resp.get("Items", []):
                    lote.delete_item(Key={"product_id": r["product_id"], "user_id": r["user_id"]})
            start = resp.get("LastEvaluatedKey")
            if not start:
                break

    # ------------------------------------------------------------------ variantes
    def obtener_variantes(self, ids: Iterable[str]) -> dict[str, Variante]:
        return {i["variant_id"]: _variante(i) for i in self._batch_get(self.t_variantes, "variant_id", ids)
                if "product_id" in i}

    def variantes_de_producto(self, product_id: str) -> list[Variante]:
        t = self._t(self.t_variantes)
        items, start = [], None
        while True:
            params: dict[str, Any] = {"IndexName": "gsi_product", "KeyConditionExpression": Key("product_id").eq(product_id)}
            if start:
                params["ExclusiveStartKey"] = start
            resp = t.query(**params)
            items += resp.get("Items", [])
            start = resp.get("LastEvaluatedKey")
            if not start:
                break
        return sorted((_variante(i) for i in items), key=lambda v: v.sku)

    def _recalcular_precio_desde(self, product_id: str) -> None:
        precios = [v.price for v in self.variantes_de_producto(product_id) if v.status == "ACTIVE"]
        t = self._t(self.t_productos)
        try:
            if precios:
                t.update_item(Key={"product_id": product_id}, UpdateExpression="SET min_price = :p",
                              ConditionExpression="attribute_exists(product_id)",
                              ExpressionAttributeValues={":p": min(precios)})
            else:
                t.update_item(Key={"product_id": product_id}, UpdateExpression="REMOVE min_price",
                              ConditionExpression="attribute_exists(product_id)")
        except ClientError as exc:
            if exc.response["Error"]["Code"] != "ConditionalCheckFailedException":
                raise

    def crear_variante(self, *, variant_id, product_id, sku, price, stock_quantity, attributes,
                       status="ACTIVE") -> Variante:
        v = Variante(variant_id, product_id, sku, Decimal(str(price)), int(stock_quantity), dict(attributes), status)
        try:
            self._cliente.transact_write_items(TransactItems=[
                {"Put": {"TableName": self.t_variantes, "Item": _item_variante(v),
                         "ConditionExpression": "attribute_not_exists(variant_id)"}},
                # Candado de unicidad del SKU (ver catalogo/esquema.py)
                {"Put": {"TableName": self.t_variantes,
                         "Item": {"variant_id": f"SKU#{sku}", "variant_ref": variant_id},
                         "ConditionExpression": "attribute_not_exists(variant_id)"}},
            ])
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "TransactionCanceledException":
                raise ErrorConflicto(f"El SKU «{sku}» ya existe en el catálogo.") from exc
            raise
        self._recalcular_precio_desde(product_id)
        return v

    def actualizar_variante(self, variant_id, *, price=None, stock_quantity=None, attributes=None,
                            status=None) -> Variante:
        campos = {"price": price, "stock_quantity": stock_quantity, "attributes": attributes, "status": status}
        sets, nombres, vals = [], {}, {}
        for n, (k, v) in enumerate((k, v) for k, v in campos.items() if v is not None):
            nombres[f"#n{n}"] = k
            vals[f":v{n}"] = Decimal(str(v)) if k == "price" else v
            sets.append(f"#n{n} = :v{n}")
        if not sets:
            variantes = self.obtener_variantes([variant_id])
            if variant_id not in variantes:
                raise ErrorNoEncontrado("La variante no existe.")
            return variantes[variant_id]
        try:
            resp = self._t(self.t_variantes).update_item(
                Key={"variant_id": variant_id}, UpdateExpression="SET " + ", ".join(sets),
                ExpressionAttributeNames=nombres, ExpressionAttributeValues=vals,
                ConditionExpression="attribute_exists(product_id)", ReturnValues="ALL_NEW")
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                raise ErrorNoEncontrado("La variante no existe.") from exc
            raise
        v = _variante(resp["Attributes"])
        if price is not None or status is not None:
            self._recalcular_precio_desde(v.product_id)
        return v

    # ------------------------------------------------------------------ existencias
    def reservar_stock(self, items: list[tuple[str, int]]) -> None:
        agregado: dict[str, int] = defaultdict(int)
        for vid, q in items:
            agregado[vid] += int(q)
        ids = list(agregado)
        descontados: list[tuple[str, int]] = []   # grupos ya confirmados (por si un grupo posterior falla)
        for k in range(0, len(ids), MAX_TRANSACCION):
            grupo = ids[k:k + MAX_TRANSACCION]
            acciones = [{"Update": {
                "TableName": self.t_variantes, "Key": {"variant_id": vid},
                "UpdateExpression": "SET stock_quantity = stock_quantity - :q",
                "ConditionExpression": "attribute_exists(product_id) AND #e = :act AND stock_quantity >= :q",
                "ExpressionAttributeNames": {"#e": "status"},
                "ExpressionAttributeValues": {":q": agregado[vid], ":act": "ACTIVE"}}} for vid in grupo]
            try:
                self._cliente.transact_write_items(TransactItems=acciones)
            except Exception as exc:  # noqa: BLE001
                if descontados:
                    self.liberar_stock(descontados)   # todo o nada también entre grupos
                if isinstance(exc, ClientError) and exc.response["Error"]["Code"] == "TransactionCanceledException":
                    razones = exc.response.get("CancellationReasons") or []
                    fallan = [vid for vid, r in zip(grupo, razones) if r.get("Code") == "ConditionalCheckFailed"]
                    raise ErrorStock("Sin existencias suficientes.", ids_afectados=fallan or grupo) from exc
                raise
            descontados += [(vid, agregado[vid]) for vid in grupo]

    def liberar_stock(self, items: list[tuple[str, int]]) -> None:
        agregado: dict[str, int] = defaultdict(int)
        for vid, q in items:
            agregado[vid] += int(q)
        ids = list(agregado)
        for k in range(0, len(ids), MAX_TRANSACCION):
            self._cliente.transact_write_items(TransactItems=[{"Update": {
                "TableName": self.t_variantes, "Key": {"variant_id": vid},
                "UpdateExpression": "ADD stock_quantity :q",
                "ConditionExpression": "attribute_exists(product_id)",
                "ExpressionAttributeValues": {":q": agregado[vid]}}} for vid in ids[k:k + MAX_TRANSACCION]])

    # ------------------------------------------------------------------ reseñas
    def listar_resenas(self, product_id, *, cursor, limite) -> Pagina[Resena]:
        cur = decodificar_cursor(cursor) or {}
        items, lek = self._leer(self.t_resenas, indice="lsi_date", clave=Key("product_id").eq(product_id),
                                adelante=False, limite=limite, inicio=cur.get("k"),
                                claves_cursor=CLAVES_CURSOR["lsi_date"])
        return Pagina([_resena(i) for i in items], codificar_cursor({"k": lek}) if lek else None)

    def obtener_resena(self, product_id: str, user_id: int) -> Resena | None:
        item = self._t(self.t_resenas).get_item(
            Key={"product_id": product_id, "user_id": int(user_id)}).get("Item")
        return _resena(item) if item else None

    def crear_resena(self, resena: Resena) -> Resena:
        if resena.review_date is None:
            resena.review_date = utcnow()
        item = _limpiar({"product_id": resena.product_id, "user_id": int(resena.user_id),
                         "review_id": resena.review_id, "rating": int(resena.rating),
                         "comment": resena.comment, "user_name": resena.user_name,
                         "review_date": a_iso(resena.review_date)})
        try:
            self._cliente.transact_write_items(TransactItems=[
                {"Put": {"TableName": self.t_resenas, "Item": item,
                         "ConditionExpression": "attribute_not_exists(product_id)"}},
                {"Update": {"TableName": self.t_productos, "Key": {"product_id": resena.product_id},
                            "UpdateExpression": "ADD review_count :uno, rating_sum :c",
                            "ConditionExpression": "attribute_exists(product_id)",
                            "ExpressionAttributeValues": {":uno": 1, ":c": int(resena.rating)}}},
            ])
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "TransactionCanceledException":
                razones = exc.response.get("CancellationReasons") or []
                if len(razones) > 1 and razones[1].get("Code") == "ConditionalCheckFailed":
                    raise ErrorNoEncontrado("El producto no existe.") from exc
                raise ErrorConflicto("Ya reseñaste este producto.") from exc
            raise
        return resena

    # ------------------------------------------------------------------ operación
    def salud(self) -> list[EstadoConexion]:
        t0 = time.perf_counter()
        nombres = [self.t_productos, self.t_categorias, self.t_variantes, self.t_resenas]
        faltan, detalles = [], []
        try:
            for n in nombres:
                try:
                    d = self._cliente.describe_table(TableName=n)["Table"]
                    nota = " (incluye candados SKU#)" if n == self.t_variantes else ""
                    detalles.append(f"{n}≈{int(d.get('ItemCount', 0)):,}{nota}")
                except ClientError as exc:
                    if exc.response["Error"]["Code"] == "ResourceNotFoundException":
                        faltan.append(n)
                    else:
                        raise
        except (ClientError, BotoCoreError) as exc:
            return [EstadoConexion("DynamoDB", "NoSQL", False, str(exc)[:200], None,
                                   "categories, products, product_variants, reviews")]
        ms = round((time.perf_counter() - t0) * 1000, 1)
        region = f"{self._region}" + (f" · {self._endpoint}" if self._endpoint else "")
        if faltan:
            return [EstadoConexion("DynamoDB", "NoSQL", False,
                                   f"Faltan tablas: {', '.join(faltan)} → ejecuta scripts/crear_tablas_dynamodb.py",
                                   ms, "categories, products, product_variants, reviews")]
        return [EstadoConexion("DynamoDB", "NoSQL", True, f"{region} · " + ", ".join(detalles), ms,
                               "categories, products, product_variants, reviews")]

    def contar_productos_aprox(self) -> int:
        """ItemCount lo actualiza DynamoDB cada ~6 horas: es solo una aproximación."""
        return int(self._cliente.describe_table(TableName=self.t_productos)["Table"].get("ItemCount", 0))

    def contar_productos(self) -> int:
        """Conteo exacto con Scan Select=COUNT (lee la tabla completa: la app lo guarda en caché)."""
        total, start = 0, None
        t = self._t(self.t_productos)
        while True:
            params: dict[str, Any] = {"Select": "COUNT"}
            if start:
                params["ExclusiveStartKey"] = start
            resp = t.scan(**params)
            total += int(resp.get("Count", 0))
            start = resp.get("LastEvaluatedKey")
            if not start:
                return total

    def insertar_masivo(self, categorias: list[Categoria], productos: list[Producto], progreso=None,
                        hilos: int = 8) -> None:
        """Carga inicial con BatchWriteItem (25 ítems por petición) en varios hilos en paralelo:
        17,000 productos + ~42,000 variantes + ~42,000 candados de SKU ≈ 100,000 escrituras."""
        from concurrent.futures import ThreadPoolExecutor

        with self._t(self.t_categorias).batch_writer() as lote:
            for c in categorias:
                lote.put_item(Item=_limpiar({"category_id": c.category_id, "parent_category_id": c.parent_category_id,
                                             "name": c.name, "slug": c.slug, "status": c.status}))
        total = len(productos)
        hechos = [0]
        candado = threading.Lock()

        def escribir(trozo: list[Producto]) -> None:
            with self._t(self.t_productos).batch_writer() as lp, self._t(self.t_variantes).batch_writer() as lv:
                for n, p in enumerate(trozo, 1):
                    lp.put_item(Item=_item_producto(p))
                    for v in p.variantes:
                        lv.put_item(Item=_item_variante(v))
                        lv.put_item(Item={"variant_id": f"SKU#{v.sku}", "variant_ref": v.variant_id})
                    if n % 100 == 0 or n == len(trozo):
                        with candado:
                            hechos[0] += 100 if n % 100 == 0 else n % 100
                            if progreso:
                                progreso(min(hechos[0], total), total)

        hilos = max(1, min(hilos, 32))
        tam = max(1, -(-total // (hilos * 4)))
        trozos = [productos[k:k + tam] for k in range(0, total, tam)]
        with ThreadPoolExecutor(max_workers=hilos) as ex:
            list(ex.map(escribir, trozos))
        if progreso:
            progreso(total, total)


for _nombre, _fn in list(vars(CatalogoDynamo).items()):
    if callable(_fn) and not _nombre.startswith("_"):
        setattr(CatalogoDynamo, _nombre, _traducir(_fn))
