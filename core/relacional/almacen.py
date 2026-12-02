"""Acceso a las dos bases MySQL (usuarios/pagos y carritos/pedidos).

* Paginación por *keyset* (WHERE id < último ORDER BY id DESC), no OFFSET: costo
  constante aunque haya millones de pedidos.
* Ninguna consulta cruza bases de datos. Si hace falta unir datos (p. ej. nombre
  del comprador en un pedido) lo hace la capa superior con una consulta por lotes.
"""
from __future__ import annotations

import time
from decimal import Decimal
from typing import Any, Iterable

from sqlalchemy import and_, func, insert, or_, select, text, update
from sqlalchemy.engine import Engine, RowMapping
from sqlalchemy.exc import DBAPIError, IntegrityError, OperationalError

from ..errors import ErrorConexion, ErrorConflicto, ErrorNoEncontrado
from ..models import (EstadoConexion, LineaPedido, LineaVenta, Pago, Pagina, Pedido, Usuario)
from ..util import a_naive_utc, a_utc, codificar_cursor, decodificar_cursor, dinero, utcnow
from . import esquema as e

MAX_LINEAS_CARRITO = 50


def _ahora():
    return a_naive_utc(utcnow())


def _escapar_like(texto: str) -> str:
    return texto.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


class AlmacenSql:
    def __init__(self, motor_usuarios: Engine, motor_ops: Engine):
        self.usuarios_db = motor_usuarios
        self.ops_db = motor_ops

    # ------------------------------------------------------------------ utilidades
    @staticmethod
    def _envolver(exc: Exception) -> Exception:
        if isinstance(exc, (OperationalError, DBAPIError)) and not isinstance(exc, IntegrityError):
            return ErrorConexion(f"No se pudo consultar MySQL: {str(exc.orig) if getattr(exc, 'orig', None) else exc}")
        return exc

    def _pagina(self, filas: list[RowMapping], limite: int, convertir, clave: str) -> Pagina:
        hay_mas = len(filas) > limite
        filas = filas[:limite]
        siguiente = codificar_cursor({"id": filas[-1][clave]}) if hay_mas and filas else None
        return Pagina([convertir(f) for f in filas], siguiente)

    @staticmethod
    def _id_cursor(cursor: str | None) -> int | None:
        d = decodificar_cursor(cursor)
        return int(d["id"]) if d and "id" in d else None

    # ================================================================== USUARIOS (base A)
    @staticmethod
    def _usuario(f: RowMapping) -> Usuario:
        return Usuario(
            user_id=int(f["user_id"]), email=f["email"], role=f["role"], name=f["name"],
            last_name=f["last_name"], phone=f["phone"], status=f["status"],
            created_at=a_utc(f["created_at"]))

    def crear_usuario(self, *, email: str, password_hash: str, role: str, name: str,
                      last_name: str, phone: str | None) -> Usuario:
        try:
            with self.usuarios_db.begin() as cx:
                r = cx.execute(insert(e.users).values(
                    email=email, password_hash=password_hash, role=role, name=name,
                    last_name=last_name, phone=phone, status="ACTIVE"))
                user_id = r.inserted_primary_key[0]
        except IntegrityError as exc:
            raise ErrorConflicto("Ya existe una cuenta con ese correo.") from exc
        except Exception as exc:  # noqa: BLE001
            raise self._envolver(exc)
        return self.usuario_por_id(user_id)  # type: ignore[return-value]

    def usuario_con_hash_por_correo(self, email: str) -> tuple[Usuario, str] | None:
        try:
            with self.usuarios_db.connect() as cx:
                f = cx.execute(select(e.users).where(e.users.c.email == email)).mappings().first()
        except Exception as exc:  # noqa: BLE001
            raise self._envolver(exc)
        return (self._usuario(f), f["password_hash"]) if f else None

    def usuario_por_id(self, user_id: int) -> Usuario | None:
        return self.usuarios_por_ids([user_id]).get(user_id)

    def usuarios_por_ids(self, ids: Iterable[int]) -> dict[int, Usuario]:
        ids = list({int(i) for i in ids})
        if not ids:
            return {}
        try:
            with self.usuarios_db.connect() as cx:
                filas = cx.execute(select(e.users).where(e.users.c.user_id.in_(ids))).mappings().all()
        except Exception as exc:  # noqa: BLE001
            raise self._envolver(exc)
        return {int(f["user_id"]): self._usuario(f) for f in filas}

    def listar_usuarios(self, *, role: str | None, status: str | None, q: str | None,
                        cursor: str | None, limite: int) -> Pagina[Usuario]:
        c = e.users.c
        cond = []
        if role:
            cond.append(c.role == role)
        if status:
            cond.append(c.status == status)
        if q:
            patron = _escapar_like(q.strip().lower()) + "%"  # prefijo → puede usar índice
            cond.append(or_(func.lower(c.email).like(patron, escape="\\"),
                            func.lower(c.name).like(patron, escape="\\"),
                            func.lower(c.last_name).like(patron, escape="\\")))
        ultimo = self._id_cursor(cursor)
        if ultimo is not None:
            cond.append(c.user_id < ultimo)
        consulta = select(e.users).where(and_(*cond)).order_by(c.user_id.desc()).limit(limite + 1)
        try:
            with self.usuarios_db.connect() as cx:
                filas = cx.execute(consulta).mappings().all()
        except Exception as exc:  # noqa: BLE001
            raise self._envolver(exc)
        return self._pagina(filas, limite, self._usuario, "user_id")

    def actualizar_usuario(self, user_id: int, *, role: str | None, status: str | None) -> Usuario:
        valores = {k: v for k, v in (("role", role), ("status", status)) if v}
        if valores:
            try:
                with self.usuarios_db.begin() as cx:
                    r = cx.execute(update(e.users).where(e.users.c.user_id == user_id).values(**valores))
                    if r.rowcount == 0:
                        raise ErrorNoEncontrado("El usuario no existe.")
            except ErrorNoEncontrado:
                raise
            except Exception as exc:  # noqa: BLE001
                raise self._envolver(exc)
        u = self.usuario_por_id(user_id)
        if not u:
            raise ErrorNoEncontrado("El usuario no existe.")
        return u

    def contar_usuarios_por_rol(self) -> dict[str, int]:
        c = e.users.c
        try:
            with self.usuarios_db.connect() as cx:
                filas = cx.execute(select(c.role, func.count()).group_by(c.role)).all()
        except Exception as exc:  # noqa: BLE001
            raise self._envolver(exc)
        return {r: int(n) for r, n in filas}

    # ================================================================== PAGOS (base A)
    @staticmethod
    def _pago(f: RowMapping) -> Pago:
        return Pago(
            payment_id=int(f["payment_id"]), order_id=int(f["order_id"]), payment_method=f["payment_method"],
            status=f["status"], amount=dinero(f["amount"]), transaction_reference=f["transaction_reference"],
            payment_date=a_utc(f["payment_date"]))

    def registrar_pago(self, *, order_id: int, payment_method: str, status: str, amount: Decimal,
                       referencia: str | None) -> Pago:
        try:
            with self.usuarios_db.begin() as cx:
                r = cx.execute(insert(e.payments).values(
                    order_id=order_id, payment_method=payment_method, status=status,
                    amount=dinero(amount), transaction_reference=referencia))
                payment_id = r.inserted_primary_key[0]
                f = cx.execute(select(e.payments).where(e.payments.c.payment_id == payment_id)).mappings().one()
        except Exception as exc:  # noqa: BLE001
            raise self._envolver(exc)
        return self._pago(f)

    def pagos_de_pedido(self, order_id: int) -> list[Pago]:
        try:
            with self.usuarios_db.connect() as cx:
                filas = cx.execute(select(e.payments).where(e.payments.c.order_id == order_id)
                                   .order_by(e.payments.c.payment_id)).mappings().all()
        except Exception as exc:  # noqa: BLE001
            raise self._envolver(exc)
        return [self._pago(f) for f in filas]

    def reembolsar_pagos(self, order_id: int) -> int:
        try:
            with self.usuarios_db.begin() as cx:
                r = cx.execute(update(e.payments).where(e.payments.c.order_id == order_id,
                                                      e.payments.c.status == "APPROVED")
                               .values(status="REFUNDED"))
                return r.rowcount
        except Exception as exc:  # noqa: BLE001
            raise self._envolver(exc)

    def listar_pagos(self, *, cursor: str | None, limite: int) -> Pagina[Pago]:
        c = e.payments.c
        ultimo = self._id_cursor(cursor)
        consulta = select(e.payments)
        if ultimo is not None:
            consulta = consulta.where(c.payment_id < ultimo)
        consulta = consulta.order_by(c.payment_id.desc()).limit(limite + 1)
        try:
            with self.usuarios_db.connect() as cx:
                filas = cx.execute(consulta).mappings().all()
        except Exception as exc:  # noqa: BLE001
            raise self._envolver(exc)
        return self._pagina(filas, limite, self._pago, "payment_id")

    def ingresos_aprobados(self) -> Decimal:
        try:
            with self.usuarios_db.connect() as cx:
                total = cx.execute(select(func.coalesce(func.sum(e.payments.c.amount), 0))
                                   .where(e.payments.c.status == "APPROVED")).scalar_one()
        except Exception as exc:  # noqa: BLE001
            raise self._envolver(exc)
        return dinero(total)

    def resumen_administrativo(self) -> tuple[dict[str, int], dict[str, int], Decimal]:
        """(usuarios por rol, pagos por estatus, ingresos aprobados). En MySQL lo hace sp_admin_summary."""
        p = e.payments.c
        try:
            with self.usuarios_db.connect() as cx:
                pagos = {s: int(n) for s, n in cx.execute(select(p.status, func.count()).group_by(p.status)).all()}
        except Exception as exc:  # noqa: BLE001
            raise self._envolver(exc)
        return self.contar_usuarios_por_rol(), pagos, self.ingresos_aprobados()

    # ================================================================== CARRITO (base B)
    def carrito_activo(self, user_id: int, *, crear: bool) -> int | None:
        c = e.carts.c
        try:
            with self.ops_db.begin() as cx:
                cart_id = cx.execute(
                    select(c.cart_id).where(c.user_id == user_id, c.status == "ACTIVE")
                    .order_by(c.cart_id.desc()).limit(1)).scalar()
                if cart_id is None and crear:
                    cart_id = cx.execute(insert(e.carts).values(
                        user_id=user_id, status="ACTIVE")).inserted_primary_key[0]
        except Exception as exc:  # noqa: BLE001
            raise self._envolver(exc)
        return int(cart_id) if cart_id is not None else None

    def lineas_carrito(self, cart_id: int) -> list[dict[str, Any]]:
        d = e.cart_items.c
        try:
            with self.ops_db.connect() as cx:
                filas = cx.execute(select(e.cart_items).where(d.cart_id == cart_id)
                                   .order_by(d.cart_item_id)).mappings().all()
        except Exception as exc:  # noqa: BLE001
            raise self._envolver(exc)
        return [dict(f) for f in filas]

    def agregar_linea(self, cart_id: int, variant_id: str, quantity: int) -> None:
        d = e.cart_items.c
        try:
            with self.ops_db.begin() as cx:
                existente = cx.execute(select(d.cart_item_id, d.quantity).where(
                    d.cart_id == cart_id, d.variant_id == variant_id)).first()
                if existente:
                    cx.execute(update(e.cart_items).where(d.cart_item_id == existente[0])
                               .values(quantity=existente[1] + quantity))
                else:
                    n = cx.execute(select(func.count()).where(d.cart_id == cart_id)).scalar_one()
                    if n >= MAX_LINEAS_CARRITO:
                        raise ErrorConflicto(f"El carrito admite máximo {MAX_LINEAS_CARRITO} productos distintos.")
                    cx.execute(insert(e.cart_items).values(
                        cart_id=cart_id, variant_id=variant_id, quantity=quantity))
                cx.execute(update(e.carts).where(e.carts.c.cart_id == cart_id)
                           .values(updated_at=_ahora()))
        except ErrorConflicto:
            raise
        except Exception as exc:  # noqa: BLE001
            raise self._envolver(exc)

    def cantidad_en_carrito(self, cart_id: int, variant_id: str) -> int:
        d = e.cart_items.c
        try:
            with self.ops_db.connect() as cx:
                return int(cx.execute(select(func.coalesce(func.sum(d.quantity), 0)).where(
                    d.cart_id == cart_id, d.variant_id == variant_id)).scalar_one())
        except Exception as exc:  # noqa: BLE001
            raise self._envolver(exc)

    def fijar_cantidad(self, cart_id: int, id_detalle: int, quantity: int) -> None:
        d = e.cart_items.c
        try:
            with self.ops_db.begin() as cx:
                r = cx.execute(update(e.cart_items).where(
                    d.cart_item_id == id_detalle, d.cart_id == cart_id).values(quantity=quantity))
                if r.rowcount == 0:
                    raise ErrorNoEncontrado("Esa línea ya no está en tu carrito.")
                cx.execute(update(e.carts).where(e.carts.c.cart_id == cart_id)
                           .values(updated_at=_ahora()))
        except ErrorNoEncontrado:
            raise
        except Exception as exc:  # noqa: BLE001
            raise self._envolver(exc)

    def quitar_linea(self, cart_id: int, id_detalle: int) -> None:
        d = e.cart_items.c
        try:
            with self.ops_db.begin() as cx:
                cx.execute(e.cart_items.delete().where(
                    d.cart_item_id == id_detalle, d.cart_id == cart_id))
                cx.execute(update(e.carts).where(e.carts.c.cart_id == cart_id)
                           .values(updated_at=_ahora()))
        except Exception as exc:  # noqa: BLE001
            raise self._envolver(exc)

    # ================================================================== PEDIDOS (base B)
    @staticmethod
    def _pedido(f: RowMapping) -> Pedido:
        return Pedido(
            order_id=int(f["order_id"]), buyer_id=int(f["buyer_id"]), status=f["status"],
            total_amount=dinero(f["total_amount"]), shipping_address=f["shipping_address"],
            order_date=a_utc(f["order_date"]))

    @staticmethod
    def _linea_pedido(f: RowMapping) -> LineaPedido:
        return LineaPedido(
            order_item_id=int(f["order_item_id"]), order_id=int(f["order_id"]),
            variant_id=f["variant_id"], seller_id=int(f["seller_id"]),
            unit_price=dinero(f["unit_price"]), quantity=int(f["quantity"]),
            subtotal=dinero(f["subtotal"]))

    def crear_pedido(self, buyer_id: int, direccion: str, lineas: list[dict[str, Any]],
                     cart_id: int) -> Pedido:
        """Una sola transacción en la base B: convierte el carrito, crea el pedido y sus líneas.
        El UPDATE condicional del carrito evita pedidos duplicados por doble clic."""
        total = sum((dinero(l["unit_price"]) * l["quantity"] for l in lineas), Decimal("0"))
        try:
            with self.ops_db.begin() as cx:
                r = cx.execute(update(e.carts).where(
                    e.carts.c.cart_id == cart_id, e.carts.c.user_id == buyer_id,
                    e.carts.c.status == "ACTIVE").values(status="CONVERTED", updated_at=_ahora()))
                if r.rowcount != 1:
                    raise ErrorConflicto("Este carrito ya fue procesado.")
                order_id = cx.execute(insert(e.orders).values(
                    buyer_id=buyer_id, status="PENDING", total_amount=total,
                    shipping_address=direccion)).inserted_primary_key[0]
                cx.execute(insert(e.order_items), [{
                    "order_id": order_id, "variant_id": l["variant_id"], "seller_id": l["seller_id"],
                    "unit_price": dinero(l["unit_price"]), "quantity": l["quantity"],
                    "subtotal": dinero(l["unit_price"]) * l["quantity"]} for l in lineas])
        except ErrorConflicto:
            raise
        except Exception as exc:  # noqa: BLE001
            raise self._envolver(exc)
        return self.pedido_por_id(order_id, con_lineas=True)  # type: ignore[return-value]

    def pedido_por_id(self, order_id: int, *, con_lineas: bool = True) -> Pedido | None:
        try:
            with self.ops_db.connect() as cx:
                f = cx.execute(select(e.orders).where(e.orders.c.order_id == order_id)).mappings().first()
                if not f:
                    return None
                pedido = self._pedido(f)
                if con_lineas:
                    pedido.lineas = self.lineas_de_pedido(order_id, cx=cx)
        except Exception as exc:  # noqa: BLE001
            raise self._envolver(exc)
        return pedido

    def lineas_de_pedido(self, order_id: int, cx=None) -> list[LineaPedido]:
        consulta = select(e.order_items).where(e.order_items.c.order_id == order_id) \
            .order_by(e.order_items.c.order_item_id)
        if cx is not None:
            return [self._linea_pedido(f) for f in cx.execute(consulta).mappings().all()]
        try:
            with self.ops_db.connect() as cx2:
                return [self._linea_pedido(f) for f in cx2.execute(consulta).mappings().all()]
        except Exception as exc:  # noqa: BLE001
            raise self._envolver(exc)

    def listar_pedidos(self, *, buyer_id: int | None, status: str | None, cursor: str | None,
                       limite: int) -> Pagina[Pedido]:
        c = e.orders.c
        cond = []
        if buyer_id is not None:
            cond.append(c.buyer_id == buyer_id)
        if status:
            cond.append(c.status == status)
        ultimo = self._id_cursor(cursor)
        if ultimo is not None:
            cond.append(c.order_id < ultimo)
        consulta = select(e.orders).where(and_(*cond)).order_by(c.order_id.desc()).limit(limite + 1)
        try:
            with self.ops_db.connect() as cx:
                filas = cx.execute(consulta).mappings().all()
        except Exception as exc:  # noqa: BLE001
            raise self._envolver(exc)
        return self._pagina(filas, limite, self._pedido, "order_id")

    def cambiar_estatus(self, order_id: int, desde: Iterable[str], hacia: str) -> bool:
        """UPDATE condicional: devuelve True solo si ESTA llamada hizo la transición.
        Garantiza que efectos secundarios (devolver stock, reembolsar) ocurran una sola vez."""
        try:
            with self.ops_db.begin() as cx:
                r = cx.execute(update(e.orders).where(
                    e.orders.c.order_id == order_id, e.orders.c.status.in_(list(desde)))
                    .values(status=hacia))
                return r.rowcount == 1
        except Exception as exc:  # noqa: BLE001
            raise self._envolver(exc)

    def vendedores_de_pedido(self, order_id: int) -> set[int]:
        try:
            with self.ops_db.connect() as cx:
                filas = cx.execute(select(e.order_items.c.seller_id).where(
                    e.order_items.c.order_id == order_id).distinct()).all()
        except Exception as exc:  # noqa: BLE001
            raise self._envolver(exc)
        return {int(f[0]) for f in filas}

    def listar_ventas(self, seller_id: int, *, cursor: str | None, limite: int) -> Pagina[LineaVenta]:
        d, p = e.order_items.c, e.orders.c
        cond = [d.seller_id == seller_id]
        ultimo = self._id_cursor(cursor)
        if ultimo is not None:
            cond.append(d.order_item_id < ultimo)
        consulta = (select(e.order_items, p.status.label("order_status"), p.order_date)
                    .join(e.orders, e.orders.c.order_id == d.order_id)
                    .where(and_(*cond)).order_by(d.order_item_id.desc()).limit(limite + 1))
        try:
            with self.ops_db.connect() as cx:
                filas = cx.execute(consulta).mappings().all()
        except Exception as exc:  # noqa: BLE001
            raise self._envolver(exc)

        def conv(f: RowMapping) -> LineaVenta:
            return LineaVenta(
                order_item_id=int(f["order_item_id"]), order_id=int(f["order_id"]),
                variant_id=f["variant_id"], unit_price=dinero(f["unit_price"]),
                quantity=int(f["quantity"]), subtotal=dinero(f["subtotal"]),
                order_status=f["order_status"], order_date=a_utc(f["order_date"]))

        return self._pagina(filas, limite, conv, "order_item_id")

    def comprador_recibio_variantes(self, buyer_id: int, ids_variante: list[str]) -> bool:
        """¿Tiene el usuario algún pedido ENTREGADO que incluya alguna de estas variantes?"""
        if not ids_variante:
            return False
        d, p = e.order_items.c, e.orders.c
        consulta = (select(d.order_item_id).join(e.orders, e.orders.c.order_id == d.order_id)
                    .where(p.buyer_id == buyer_id, p.status == "DELIVERED",
                           d.variant_id.in_(ids_variante)).limit(1))
        try:
            with self.ops_db.connect() as cx:
                return cx.execute(consulta).first() is not None
        except Exception as exc:  # noqa: BLE001
            raise self._envolver(exc)

    def contar_pedidos_por_estatus(self) -> dict[str, int]:
        try:
            with self.ops_db.connect() as cx:
                filas = cx.execute(select(e.orders.c.status, func.count()).group_by(e.orders.c.status)).all()
        except Exception as exc:  # noqa: BLE001
            raise self._envolver(exc)
        return {s: int(n) for s, n in filas}

    # ================================================================== salud
    def salud(self) -> list[EstadoConexion]:
        resultado = []
        for name, motor, contiene in (
            ("MySQL · mkt_users", self.usuarios_db, "users, payments"),
            ("MySQL · mkt_operations", self.ops_db, "carts, cart_items, orders, order_items"),
        ):
            t0 = time.perf_counter()
            try:
                with motor.connect() as cx:
                    cx.execute(text("SELECT 1"))
                ms = (time.perf_counter() - t0) * 1000
                resultado.append(EstadoConexion(name, "SQL", True, motor.url.render_as_string(hide_password=True),
                                                round(ms, 1), contiene))
            except Exception as exc:  # noqa: BLE001
                resultado.append(EstadoConexion(name, "SQL", False, str(getattr(exc, "orig", exc))[:200],
                                                None, contiene))
        return resultado
