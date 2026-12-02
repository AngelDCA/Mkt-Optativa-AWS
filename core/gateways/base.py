"""Contrato único entre la interfaz y los datos.

La UI SOLO conoce esta clase. Hay tres implementaciones intercambiables:

  GatewayDirecto  → DynamoDB + 2 MySQL directamente (desarrollo / herramienta interna)
  (la versión web crea un GatewayDirecto por petición: ver gateways/fabrica.py)
  GatewayDirecto con almacenes en memoria → modo demo

La capa web (Flask) solo conoce esta clase.
"""
from __future__ import annotations

from abc import ABC, abstractmethod

from ..models import (Carrito, Categoria, DatosProducto, DatosRegistro, Elegibilidad, EstadoConexion,
                      Estadisticas, FiltroProductos, LineaVenta, Pago, Pagina, Pedido, Producto,
                      ProductoResumen, Resena, Sesion, Usuario)


class Gateway(ABC):
    modo: str = ""

    # ----------------------------------------------------------------- sesión
    @property
    @abstractmethod
    def sesion(self) -> Sesion | None: ...

    @abstractmethod
    def login(self, email: str, password: str) -> Sesion: ...

    @abstractmethod
    def registrar(self, datos: DatosRegistro) -> Sesion: ...

    @abstractmethod
    def logout(self) -> None: ...

    # ----------------------------------------------------------------- catálogo (DynamoDB)
    @abstractmethod
    def listar_categorias(self) -> list[Categoria]: ...

    @abstractmethod
    def listar_productos(self, filtro: FiltroProductos | None = None, cursor: str | None = None,
                         limite: int = 24) -> Pagina[ProductoResumen]: ...

    @abstractmethod
    def obtener_producto(self, product_id: str) -> Producto: ...

    @abstractmethod
    def listar_resenas(self, product_id: str, cursor: str | None = None, limite: int = 10) -> Pagina[Resena]: ...

    @abstractmethod
    def elegibilidad_resena(self, product_id: str) -> Elegibilidad: ...

    @abstractmethod
    def crear_resena(self, product_id: str, rating: int, comment: str) -> Resena: ...

    # ----------------------------------------------------------------- carrito y pedidos (MySQL B + DynamoDB)
    @abstractmethod
    def obtener_carrito(self) -> Carrito: ...

    @abstractmethod
    def agregar_al_carrito(self, variant_id: str, quantity: int) -> Carrito: ...

    @abstractmethod
    def cambiar_cantidad(self, cart_item_id: int, quantity: int) -> Carrito: ...

    @abstractmethod
    def quitar_del_carrito(self, cart_item_id: int) -> Carrito: ...

    @abstractmethod
    def checkout(self, shipping_address: str, payment_method: str) -> Pedido: ...

    @abstractmethod
    def listar_mis_pedidos(self, cursor: str | None = None, limite: int = 20) -> Pagina[Pedido]: ...

    @abstractmethod
    def obtener_pedido(self, order_id: int) -> Pedido: ...

    @abstractmethod
    def cambiar_estatus_pedido(self, order_id: int, nuevo_estatus: str) -> Pedido: ...

    # ----------------------------------------------------------------- vendedor
    @abstractmethod
    def listar_mis_productos(self, cursor: str | None = None, limite: int = 30) -> Pagina[ProductoResumen]: ...

    @abstractmethod
    def guardar_producto(self, datos: DatosProducto, product_id: str | None = None) -> Producto: ...

    @abstractmethod
    def listar_mis_ventas(self, cursor: str | None = None, limite: int = 30) -> Pagina[LineaVenta]: ...

    # ----------------------------------------------------------------- administración
    @abstractmethod
    def listar_usuarios(self, role: str | None = None, status: str | None = None, q: str | None = None,
                        cursor: str | None = None, limite: int = 30) -> Pagina[Usuario]: ...

    @abstractmethod
    def actualizar_usuario(self, user_id: int, role: str | None = None, status: str | None = None) -> Usuario: ...

    @abstractmethod
    def guardar_categoria(self, categoria: Categoria, *, crear: bool) -> Categoria: ...

    @abstractmethod
    def listar_pedidos_admin(self, status: str | None = None, cursor: str | None = None,
                             limite: int = 30) -> Pagina[Pedido]: ...

    @abstractmethod
    def listar_pagos(self, cursor: str | None = None, limite: int = 30) -> Pagina[Pago]: ...

    @abstractmethod
    def estadisticas(self) -> Estadisticas: ...

    # ----------------------------------------------------------------- diagnóstico
    @abstractmethod
    def estado_conexiones(self) -> list[EstadoConexion]: ...
