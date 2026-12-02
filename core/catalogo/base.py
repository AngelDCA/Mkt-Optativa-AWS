"""Contrato del catálogo (las 4 tablas de DynamoDB).

Implementaciones:
  * CatalogoDynamo  → DynamoDB real (o DynamoDB Local / moto en pruebas)
  * CatalogoMemoria → mismo comportamiento en memoria (modo demo)

Patrones de acceso soportados (y por qué DynamoDB puede con 17,000+ productos):
  ┌────────────────────────────────┬─────────────────────────────────────────┐
  │ Pantalla                       │ Operación DynamoDB                      │
  ├────────────────────────────────┼─────────────────────────────────────────┤
  │ Explorar todo (feed)           │ Scan con Limit=24 (paginado, barato)    │
  │ Categoría (y sus subcategorías)│ Query en gsi_category                  │
  │ Búsqueda por inicio de título  │ Query en gsi_search (begins_with)     │
  │ Búsqueda "en cualquier parte"  │ Scan + filtro contains (lento, opcional)│
  │ Mis productos (vendedor)       │ Query en gsi_seller                   │
  │ Variantes de un producto       │ Query en gsi_product                   │
  │ Líneas de carrito/pedido       │ BatchGetItem por variant_id            │
  │ Reseñas de un producto         │ Query por product_id (LSI por fecha)   │
  └────────────────────────────────┴─────────────────────────────────────────┘
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Iterable

from ..models import (Categoria, EstadoConexion, Pagina, Producto, ProductoResumen, Resena, Variante)


class CatalogoBase(ABC):
    # ---------------------------------------------------------------- categorías
    @abstractmethod
    def listar_categorias(self) -> list[Categoria]: ...

    @abstractmethod
    def guardar_categoria(self, categoria: Categoria, *, crear: bool) -> Categoria:
        """Crea o actualiza. Lanza ErrorConflicto si el slug ya existe."""

    # ---------------------------------------------------------------- productos
    @abstractmethod
    def listar_productos(self, *, ids_categoria: list[str] | None = None, q: str | None = None,
                         en_cualquier_parte: bool = False, seller_id: int | None = None,
                         solo_activos: bool = True, cursor: str | None = None,
                         limite: int = 24) -> Pagina[ProductoResumen]: ...

    @abstractmethod
    def obtener_producto(self, product_id: str) -> Producto | None:
        """Incluye todas las variantes."""

    @abstractmethod
    def obtener_productos(self, ids: Iterable[str]) -> dict[str, ProductoResumen]: ...

    @abstractmethod
    def crear_producto(self, *, product_id: str, seller_id: int, category_id: str, title: str,
                       description: str, brand: str, status: str = "ACTIVE", image_url: str = "",
                       specifications: dict | None = None) -> Producto: ...

    @abstractmethod
    def actualizar_producto(self, product_id: str, campos: dict) -> Producto:
        """Campos permitidos: titulo, descripcion, marca, category_id, estatus, image_url, especificaciones."""

    @abstractmethod
    def eliminar_producto_fisico(self, product_id: str) -> None:
        """Solo para compensar una creación fallida (borra producto, variantes y bloqueos de SKU)."""

    # ---------------------------------------------------------------- variantes
    @abstractmethod
    def obtener_variantes(self, ids: Iterable[str]) -> dict[str, Variante]: ...

    @abstractmethod
    def variantes_de_producto(self, product_id: str) -> list[Variante]: ...

    @abstractmethod
    def crear_variante(self, *, variant_id: str, product_id: str, sku: str, price, stock_quantity: int,
                       attributes: dict[str, str], status: str = "ACTIVE") -> Variante:
        """Lanza ErrorConflicto si el SKU ya existe (único en todo el catálogo)."""

    @abstractmethod
    def actualizar_variante(self, variant_id: str, *, price=None, stock_quantity: int | None = None,
                            attributes: dict[str, str] | None = None, status: str | None = None) -> Variante: ...

    # ---------------------------------------------------------------- existencias
    @abstractmethod
    def reservar_stock(self, items: list[tuple[str, int]]) -> None:
        """Descuenta existencias de TODAS las variantes o de ninguna (atómico).
        Lanza ErrorStock(ids_afectados=[...]) si alguna no alcanza."""

    @abstractmethod
    def liberar_stock(self, items: list[tuple[str, int]]) -> None:
        """Devuelve existencias (cancelaciones / compensaciones)."""

    # ---------------------------------------------------------------- reseñas
    @abstractmethod
    def listar_resenas(self, product_id: str, *, cursor: str | None, limite: int) -> Pagina[Resena]:
        """Más recientes primero."""

    @abstractmethod
    def obtener_resena(self, product_id: str, user_id: int) -> Resena | None: ...

    @abstractmethod
    def crear_resena(self, resena: Resena) -> Resena:
        """Una reseña por usuario y producto (ErrorConflicto si ya existe).
        Actualiza el promedio desnormalizado del producto de forma atómica."""

    # ---------------------------------------------------------------- operación
    @abstractmethod
    def salud(self) -> list[EstadoConexion]: ...

    @abstractmethod
    def contar_productos_aprox(self) -> int: ...

    @abstractmethod
    def contar_productos(self) -> int:
        """Conteo exacto (puede ser costoso: quien llama debe cachearlo)."""

    @abstractmethod
    def insertar_masivo(self, categorias: list[Categoria], productos: list[Producto], progreso=None) -> None:
        """Carga inicial (siembra de datos de demostración)."""
