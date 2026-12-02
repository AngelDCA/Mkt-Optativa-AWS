"""AlmacenSql que delega las operaciones críticas a STORED PROCEDURES de MySQL.

    ┌──────────────────────────────┬────────────────────────────┬──────────────────┐
    │ Operación de la aplicación   │ Stored procedure           │ Base             │
    ├──────────────────────────────┼────────────────────────────┼──────────────────┤
    │ Agregar al carrito           │ sp_add_to_cart      │ mkt_operations  │
    │ Checkout (crear pedido)      │ sp_create_order            │ mkt_operations  │
    │ Cambiar estatus de pedido    │ sp_change_order_status  │ mkt_operations  │
    │ Registrar cobro              │ sp_register_payment          │ mkt_users     │
    │ Reembolsar (cancelación)     │ sp_refund_payments        │ mkt_users     │
    │ Indicadores del panel admin  │ sp_admin_summary  │ mkt_users     │
    └──────────────────────────────┴────────────────────────────┴──────────────────┘

Los SP están en sql/01_mkt_users.sql y sql/02_mkt_operations.sql.
En modo demo (SQLite no tiene stored procedures) se ejecuta la lógica equivalente de AlmacenSql
y la bitácora lo marca como «simulado».
"""
from __future__ import annotations

import json
from decimal import Decimal
from typing import Any, Iterable

from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import DBAPIError

from .. import trazas
from ..errors import ErrorConflicto, ErrorValidacion
from ..models import Pago, Pedido
from ..util import dinero
from .almacen import MAX_LINEAS_CARRITO, AlmacenSql

DESCRIPCIONES = {
    "sp_add_to_cart": "Agrega la variante al carrito o suma la cantidad (máx. 50 productos distintos).",
    "sp_create_order": "Convierte el carrito y crea el pedido con sus líneas en una sola transacción.",
    "sp_change_order_status": "Cambia el estatus validando la máquina de estados del pedido.",
    "sp_register_payment": "Registra el resultado del cobro en la tabla payments.",
    "sp_refund_payments": "Marca como REEMBOLSADO cada pago aprobado del pedido.",
    "sp_admin_summary": "Calcula usuarios por rol, pagos por estatus e ingresos aprobados.",
}

# Mensajes de SIGNAL SQLSTATE '45000' → errores de dominio
_SIGNALS = {
    "CART_FULL": lambda: ErrorConflicto(f"El carrito admite máximo {MAX_LINEAS_CARRITO} productos distintos."),
    "CART_ALREADY_PROCESSED": lambda: ErrorConflicto("Este carrito ya fue procesado."),
    "INVALID_TRANSITION": lambda: ErrorConflicto("Ese cambio de estatus no está permitido."),
    "INVALID_QUANTITY": lambda: ErrorValidacion("La cantidad debe ser mayor que cero."),
    "INVALID_PAYMENT_METHOD": lambda: ErrorValidacion("Método de pago no válido."),
    "ORDER_WITHOUT_ITEMS": lambda: ErrorValidacion("Tu carrito está vacío."),
}


class AlmacenSqlSP(AlmacenSql):
    def __init__(self, motor_usuarios: Engine, motor_ops: Engine, *, usar_procedimientos: bool = True):
        super().__init__(motor_usuarios, motor_ops)
        self.usa_sp = usar_procedimientos and motor_usuarios.dialect.name == "mysql" \
            and motor_ops.dialect.name == "mysql"

    # ------------------------------------------------------------------ infraestructura
    def _nota(self, name: str, base: str) -> None:
        trazas.anotar(trazas.Proceso("SP", name, base, DESCRIPCIONES.get(name, ""), simulado=not self.usa_sp))

    def _call(self, motor: Engine, name: str, params: dict[str, Any]) -> list[dict]:
        marcadores = ", ".join(f":{k}" for k in params)
        try:
            with motor.begin() as cx:
                res = cx.execute(text(f"CALL {name}({marcadores})"), params)
                filas = [dict(f) for f in res.mappings().all()] if res.returns_rows else []
                res.close()
        except DBAPIError as exc:
            mensaje = str(exc.orig.args[1]) if exc.orig is not None and len(getattr(exc.orig, "args", ())) > 1 else ""
            if mensaje in _SIGNALS:
                raise _SIGNALS[mensaje]() from exc
            raise self._envolver(exc)
        return filas

    @staticmethod
    def _base(motor: Engine) -> str:
        return (motor.url.database or "") if motor.dialect.name == "mysql" else ""

    # ================================================================== mkt_usuarios
    def registrar_pago(self, *, order_id: int, payment_method: str, status: str, amount: Decimal,
                       referencia: str | None) -> Pago:
        self._nota("sp_register_payment", self._base(self.usuarios_db) or "mkt_users")
        if not self.usa_sp:
            return super().registrar_pago(order_id=order_id, payment_method=payment_method, status=status,
                                          amount=amount, referencia=referencia)
        filas = self._call(self.usuarios_db, "sp_register_payment", {
            "p_order_id": order_id, "p_payment_method": payment_method, "p_status": status,
            "p_amount": str(dinero(amount)), "p_reference": referencia})
        return self._pago(filas[0])

    def reembolsar_pagos(self, order_id: int) -> int:
        self._nota("sp_refund_payments", self._base(self.usuarios_db) or "mkt_users")
        if not self.usa_sp:
            return super().reembolsar_pagos(order_id)
        filas = self._call(self.usuarios_db, "sp_refund_payments", {"p_order_id": order_id})
        return int(filas[0]["affected_rows"]) if filas else 0

    def resumen_administrativo(self) -> tuple[dict[str, int], dict[str, int], Decimal]:
        self._nota("sp_admin_summary", self._base(self.usuarios_db) or "mkt_users")
        if not self.usa_sp:
            return super().resumen_administrativo()
        roles, pagos, ingresos = {}, {}, Decimal("0")
        for f in self._call(self.usuarios_db, "sp_admin_summary", {}):
            if f["kind"] == "ROLE":
                roles[f["item_key"]] = int(f["item_value"])
            elif f["kind"] == "PAYMENT":
                pagos[f["item_key"]] = int(f["item_value"])
            else:
                ingresos = dinero(f["item_value"])
        return roles, pagos, ingresos

    # ================================================================== mkt_operaciones
    def agregar_linea(self, cart_id: int, variant_id: str, quantity: int) -> None:
        self._nota("sp_add_to_cart", self._base(self.ops_db) or "mkt_operations")
        if not self.usa_sp:
            return super().agregar_linea(cart_id, variant_id, quantity)
        self._call(self.ops_db, "sp_add_to_cart", {
            "p_cart_id": cart_id, "p_variant_id": variant_id, "p_quantity": int(quantity),
            "p_max_items": MAX_LINEAS_CARRITO})

    def crear_pedido(self, buyer_id: int, direccion: str, lineas: list[dict[str, Any]],
                     cart_id: int) -> Pedido:
        self._nota("sp_create_order", self._base(self.ops_db) or "mkt_operations")
        if not self.usa_sp:
            return super().crear_pedido(buyer_id, direccion, lineas, cart_id)
        lineas_json = json.dumps([{
            "variant_id": l["variant_id"], "seller_id": int(l["seller_id"]),
            "unit_price": str(dinero(l["unit_price"])), "quantity": int(l["quantity"])} for l in lineas])
        filas = self._call(self.ops_db, "sp_create_order", {
            "p_buyer_id": buyer_id, "p_cart_id": cart_id, "p_shipping_address": direccion,
            "p_items": lineas_json})
        return self.pedido_por_id(int(filas[0]["order_id"]), con_lineas=True)  # type: ignore[return-value]

    def cambiar_estatus(self, order_id: int, desde: Iterable[str], hacia: str) -> bool:
        self._nota("sp_change_order_status", self._base(self.ops_db) or "mkt_operations")
        if not self.usa_sp:
            return super().cambiar_estatus(order_id, desde, hacia)
        filas = self._call(self.ops_db, "sp_change_order_status", {
            "p_order_id": order_id, "p_from": ",".join(desde), "p_to": hacia})
        return bool(filas) and int(filas[0]["affected_rows"]) == 1

    # ================================================================== diagnóstico
    def procedimientos_instalados(self) -> list[dict[str, str]]:
        """Lee information_schema.ROUTINES de ambas bases (página «Arquitectura»)."""
        if not self.usa_sp:
            return []
        salida = []
        for motor in (self.usuarios_db, self.ops_db):
            try:
                with motor.connect() as cx:
                    filas = cx.execute(text(
                        "SELECT ROUTINE_SCHEMA AS base, ROUTINE_NAME AS name, CREATED AS creado "
                        "FROM information_schema.ROUTINES WHERE ROUTINE_SCHEMA = DATABASE() "
                        "AND ROUTINE_TYPE = 'PROCEDURE' ORDER BY ROUTINE_NAME")).mappings().all()
                salida += [{"base": f["base"], "name": f["name"], "creado": str(f["creado"])} for f in filas]
            except Exception:  # noqa: BLE001
                pass
        return salida
