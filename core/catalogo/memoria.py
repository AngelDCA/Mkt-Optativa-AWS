"""Catálogo en memoria (modo demo). Replica la semántica de CatalogoDynamo."""
from __future__ import annotations

import bisect
import threading
from collections import defaultdict
from decimal import Decimal
from typing import Iterable

from ..errors import ErrorConflicto, ErrorNoEncontrado, ErrorStock
from ..models import (Categoria, EstadoConexion, Pagina, Producto, ProductoResumen, Resena, Variante)
from ..util import a_iso, codificar_cursor, decodificar_cursor, normalizar, utcnow
from .base import CatalogoBase


class CatalogoMemoria(CatalogoBase):
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._categorias: dict[str, Categoria] = {}
        self._prod: dict[str, dict] = {}                  # id_producto → registro
        self._var: dict[str, Variante] = {}
        self._var_de_prod: dict[str, list[str]] = defaultdict(list)
        self._skus: set[str] = set()
        self._resenas: dict[tuple[str, int], Resena] = {}
        self._resenas_de_prod: dict[str, list[tuple[str, int]]] = defaultdict(list)
        # índices ordenados (equivalen a los GSI de DynamoDB)
        self._por_cat: dict[str, list[tuple[str, str]]] = defaultdict(list)   # (fecha_iso, id)
        self._por_vend: dict[int, list[tuple[str, str]]] = defaultdict(list)
        self._titulos: list[tuple[str, str]] = []                              # (titulo_lower, id)
        self._orden: list[str] = []                                            # feed (inserción)

    # ------------------------------------------------------------------ conversión
    def _resumen(self, r: dict) -> ProductoResumen:
        n = r["review_count"]
        return ProductoResumen(
            product_id=r["product_id"], title=r["title"], category_id=r["category_id"],
            seller_id=r["seller_id"], brand=r["brand"], status=r["status"],
            created_at=r["created_at"], min_price=r["min_price"],
            average_rating=round(r["rating_sum"] / n, 2) if n else None, review_count=n,
            image_url=r.get("image_url", ""))

    def _recalcular_precio(self, product_id: str) -> None:
        precios = [self._var[v].price for v in self._var_de_prod[product_id]
                   if self._var[v].status == "ACTIVE"]
        self._prod[product_id]["min_price"] = min(precios) if precios else None

    # ------------------------------------------------------------------ categorías
    def listar_categorias(self) -> list[Categoria]:
        with self._lock:
            return list(self._categorias.values())

    def guardar_categoria(self, categoria: Categoria, *, crear: bool) -> Categoria:
        with self._lock:
            for c in self._categorias.values():
                if c.slug == categoria.slug and c.category_id != categoria.category_id:
                    raise ErrorConflicto(f"Ya existe una categoría con el slug «{categoria.slug}».")
            if crear and categoria.category_id in self._categorias:
                raise ErrorConflicto("La categoría ya existe.")
            if not crear and categoria.category_id not in self._categorias:
                raise ErrorNoEncontrado("La categoría no existe.")
            self._categorias[categoria.category_id] = categoria
            return categoria

    # ------------------------------------------------------------------ productos
    def _indexar(self, r: dict) -> None:
        clave = (a_iso(r["created_at"]), r["product_id"])
        bisect.insort(self._por_cat[r["category_id"]], clave)
        bisect.insort(self._por_vend[r["seller_id"]], clave)
        bisect.insort(self._titulos, (r["title_lower"], r["product_id"]))

    def _desindexar(self, r: dict) -> None:
        clave = (a_iso(r["created_at"]), r["product_id"])
        for lista, k in ((self._por_cat[r["category_id"]], clave), (self._por_vend[r["seller_id"]], clave),
                         (self._titulos, (r["title_lower"], r["product_id"]))):
            i = bisect.bisect_left(lista, k)
            if i < len(lista) and lista[i] == k:
                del lista[i]

    def listar_productos(self, *, ids_categoria=None, q=None, en_cualquier_parte=False, seller_id=None,
                         solo_activos=True, cursor=None, limite=24) -> Pagina[ProductoResumen]:
        q = normalizar(q) or None
        desplazamiento = int((decodificar_cursor(cursor) or {}).get("o", 0))
        with self._lock:
            if seller_id is not None:
                ids = [i for _, i in reversed(self._por_vend.get(seller_id, []))]
            elif ids_categoria:
                ids = [i for c in ids_categoria for _, i in reversed(self._por_cat.get(c, []))]
                if q:
                    ids = [i for i in ids if q in self._prod[i]["title_lower"]]
            elif q and not en_cualquier_parte:
                inicio = bisect.bisect_left(self._titulos, (q, ""))
                ids = []
                for tl, i in self._titulos[inicio:]:
                    if not tl.startswith(q):
                        break
                    ids.append(i)
            elif q:
                ids = [i for i in self._orden if q in self._prod[i]["title_lower"]]
            else:
                ids = self._orden
            if solo_activos:
                ids = [i for i in ids if self._prod[i]["status"] == "ACTIVE"]
            pagina = ids[desplazamiento:desplazamiento + limite]
            hay_mas = len(ids) > desplazamiento + limite
            return Pagina([self._resumen(self._prod[i]) for i in pagina],
                          codificar_cursor({"o": desplazamiento + limite}) if hay_mas else None)

    def obtener_producto(self, product_id: str) -> Producto | None:
        with self._lock:
            r = self._prod.get(product_id)
            if not r:
                return None
            base = self._resumen(r)
            return Producto(**{**base.__dict__}, description=r["description"],
                            specifications=dict(r.get("specifications") or {}),
                            variantes=self.variantes_de_producto(product_id))

    def obtener_productos(self, ids: Iterable[str]) -> dict[str, ProductoResumen]:
        with self._lock:
            return {i: self._resumen(self._prod[i]) for i in set(ids) if i in self._prod}

    def crear_producto(self, *, product_id, seller_id, category_id, title, description, brand,
                       status="ACTIVE", image_url="", specifications=None) -> Producto:
        with self._lock:
            if product_id in self._prod:
                raise ErrorConflicto("El producto ya existe.")
            r = dict(product_id=product_id, seller_id=int(seller_id), category_id=category_id,
                     title=title, title_lower=normalizar(title), description=description, brand=brand,
                     status=status, created_at=utcnow(), min_price=None, rating_sum=0,
                     review_count=0, image_url=image_url or "", specifications=dict(specifications or {}))
            self._prod[product_id] = r
            self._orden.append(product_id)
            self._indexar(r)
            return self.obtener_producto(product_id)  # type: ignore[return-value]

    def actualizar_producto(self, product_id: str, campos: dict) -> Producto:
        permitidos = {"title", "description", "brand", "category_id", "status", "image_url", "specifications"}
        with self._lock:
            r = self._prod.get(product_id)
            if not r:
                raise ErrorNoEncontrado("El producto no existe.")
            self._desindexar(r)
            for k, v in campos.items():
                if k in permitidos:
                    r[k] = v
            r["title_lower"] = normalizar(r["title"])
            self._indexar(r)
            return self.obtener_producto(product_id)  # type: ignore[return-value]

    def eliminar_producto_fisico(self, product_id: str) -> None:
        with self._lock:
            r = self._prod.pop(product_id, None)
            if r:
                self._desindexar(r)
                self._orden.remove(product_id)
            for v in self._var_de_prod.pop(product_id, []):
                var = self._var.pop(v, None)
                if var:
                    self._skus.discard(var.sku)
            for clave in self._resenas_de_prod.pop(product_id, []):
                self._resenas.pop(clave, None)

    # ------------------------------------------------------------------ variantes
    def obtener_variantes(self, ids: Iterable[str]) -> dict[str, Variante]:
        with self._lock:
            return {i: self._copiar(self._var[i]) for i in set(ids) if i in self._var}

    @staticmethod
    def _copiar(v: Variante) -> Variante:
        return Variante(**{**v.__dict__, "attributes": dict(v.attributes)})

    def variantes_de_producto(self, product_id: str) -> list[Variante]:
        with self._lock:
            return sorted((self._copiar(self._var[i]) for i in self._var_de_prod.get(product_id, [])),
                          key=lambda v: v.sku)

    def crear_variante(self, *, variant_id, product_id, sku, price, stock_quantity, attributes,
                       status="ACTIVE") -> Variante:
        with self._lock:
            if product_id not in self._prod:
                raise ErrorNoEncontrado("El producto no existe.")
            if sku in self._skus:
                raise ErrorConflicto(f"El SKU «{sku}» ya existe.")
            v = Variante(variant_id, product_id, sku, Decimal(str(price)), int(stock_quantity),
                         dict(attributes), status)
            self._var[variant_id] = v
            self._var_de_prod[product_id].append(variant_id)
            self._skus.add(sku)
            self._recalcular_precio(product_id)
            return self._copiar(v)

    def actualizar_variante(self, variant_id, *, price=None, stock_quantity=None, attributes=None,
                            status=None) -> Variante:
        with self._lock:
            v = self._var.get(variant_id)
            if not v:
                raise ErrorNoEncontrado("La variante no existe.")
            if price is not None:
                v.price = Decimal(str(price))
            if stock_quantity is not None:
                v.stock_quantity = int(stock_quantity)
            if attributes is not None:
                v.attributes = dict(attributes)
            if status is not None:
                v.status = status
            self._recalcular_precio(v.product_id)
            return self._copiar(v)

    # ------------------------------------------------------------------ existencias
    def reservar_stock(self, items: list[tuple[str, int]]) -> None:
        agregado: dict[str, int] = defaultdict(int)
        for vid, q in items:
            agregado[vid] += q
        with self._lock:
            fallan = [vid for vid, q in agregado.items()
                      if vid not in self._var or self._var[vid].status != "ACTIVE"
                      or self._var[vid].stock_quantity < q]
            if fallan:
                raise ErrorStock("Sin existencias suficientes.", ids_afectados=fallan)
            for vid, q in agregado.items():
                self._var[vid].stock_quantity -= q

    def liberar_stock(self, items: list[tuple[str, int]]) -> None:
        with self._lock:
            for vid, q in items:
                if vid in self._var:
                    self._var[vid].stock_quantity += q

    # ------------------------------------------------------------------ reseñas
    def listar_resenas(self, product_id, *, cursor, limite) -> Pagina[Resena]:
        desplazamiento = int((decodificar_cursor(cursor) or {}).get("o", 0))
        with self._lock:
            claves = sorted(self._resenas_de_prod.get(product_id, []),
                            key=lambda k: self._resenas[k].review_date, reverse=True)
            pag = [self._resenas[k] for k in claves[desplazamiento:desplazamiento + limite]]
            hay_mas = len(claves) > desplazamiento + limite
            return Pagina(pag, codificar_cursor({"o": desplazamiento + limite}) if hay_mas else None)

    def obtener_resena(self, product_id: str, user_id: int) -> Resena | None:
        with self._lock:
            return self._resenas.get((product_id, int(user_id)))

    def crear_resena(self, resena: Resena) -> Resena:
        clave = (resena.product_id, int(resena.user_id))
        with self._lock:
            if resena.product_id not in self._prod:
                raise ErrorNoEncontrado("El producto no existe.")
            if clave in self._resenas:
                raise ErrorConflicto("Ya reseñaste este producto.")
            if resena.review_date is None:
                resena.review_date = utcnow()
            self._resenas[clave] = resena
            self._resenas_de_prod[resena.product_id].append(clave)
            r = self._prod[resena.product_id]
            r["review_count"] += 1
            r["rating_sum"] += resena.rating
            return resena

    # ------------------------------------------------------------------ operación
    def salud(self) -> list[EstadoConexion]:
        return [EstadoConexion("Catálogo en memoria (demo)", "NoSQL", True,
                               f"{len(self._prod):,} productos · {len(self._var):,} variantes",
                               0.0, "products, categories, product_variants, reviews")]

    def contar_productos_aprox(self) -> int:
        return len(self._prod)

    def contar_productos(self) -> int:
        return len(self._prod)

    def insertar_masivo(self, categorias: list[Categoria], productos: list[Producto], progreso=None) -> None:
        with self._lock:
            for c in categorias:
                self._categorias[c.category_id] = c
            for p in productos:
                r = dict(product_id=p.product_id, seller_id=int(p.seller_id), category_id=p.category_id,
                         title=p.title, title_lower=normalizar(p.title), description=p.description,
                         brand=p.brand, status=p.status, created_at=p.created_at or utcnow(),
                         min_price=p.min_price, rating_sum=0, review_count=0,
                         image_url=p.image_url, specifications=dict(p.specifications))
                self._prod[p.product_id] = r
                self._orden.append(p.product_id)
                for v in p.variantes:
                    self._var[v.variant_id] = self._copiar(v)
                    self._var_de_prod[p.product_id].append(v.variant_id)
                    self._skus.add(v.sku)
            # índices ordenados: se construyen una sola vez (mucho más rápido que insort uno a uno)
            self._por_cat.clear(), self._por_vend.clear()
            for r in self._prod.values():
                clave = (a_iso(r["created_at"]), r["product_id"])
                self._por_cat[r["category_id"]].append(clave)
                self._por_vend[r["seller_id"]].append(clave)
            for lista in list(self._por_cat.values()) + list(self._por_vend.values()):
                lista.sort()
            self._titulos = sorted((r["title_lower"], r["product_id"]) for r in self._prod.values())
