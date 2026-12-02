"""Carrito y proceso de compra (checkout con pago ficticio)."""
from __future__ import annotations

from flask import Blueprint, flash, g, redirect, render_template, request, url_for

from core.models import METODOS_PAGO

from ..seguridad import requiere_rol

bp = Blueprint("carrito", __name__, url_prefix="/carrito")

COMPRAN = ("BUYER", "SELLER")


def _entero(name: str, defecto: int = 1) -> int:
    try:
        return int(request.form.get(name, defecto))
    except (TypeError, ValueError):
        return defecto


@bp.route("/")
@requiere_rol(*COMPRAN)
def ver():
    return render_template("carrito/ver.html", carrito=g.gw.obtener_carrito())


@bp.route("/agregar", methods=["POST"])
@requiere_rol(*COMPRAN)
def agregar():
    variant_id = request.form.get("variant_id", "")
    if not variant_id:
        flash("Elige una presentación (talla, color…) antes de agregar al carrito.", "warning")
        return redirect(request.referrer or url_for("tienda.inicio"))
    g.gw.agregar_al_carrito(variant_id, _entero("quantity"))
    if request.form.get("comprar_ahora"):
        return redirect(url_for("carrito.checkout"))
    flash("Producto agregado a tu carrito.", "success")
    return redirect(url_for("carrito.ver"))


@bp.route("/linea/<int:id_detalle>/quantity", methods=["POST"])
@requiere_rol(*COMPRAN)
def quantity(id_detalle: int):
    g.gw.cambiar_cantidad(id_detalle, _entero("quantity"))
    return redirect(url_for("carrito.ver"))


@bp.route("/linea/<int:id_detalle>/quitar", methods=["POST"])
@requiere_rol(*COMPRAN)
def quitar(id_detalle: int):
    g.gw.quitar_del_carrito(id_detalle)
    flash("Producto quitado del carrito.", "info")
    return redirect(url_for("carrito.ver"))


@bp.route("/checkout", methods=["GET", "POST"])
@requiere_rol(*COMPRAN)
def checkout():
    carrito = g.gw.obtener_carrito()
    if not carrito.lineas:
        flash("Tu carrito está vacío.", "info")
        return redirect(url_for("tienda.inicio"))
    datos = {"direccion": "", "payment_method": "CARD"}
    if request.method == "POST":
        datos = request.form.to_dict()
        direccion = ", ".join(x.strip() for x in (
            datos.get("calle", ""), datos.get("colonia", ""), datos.get("ciudad", ""),
            f"C.P. {datos.get('cp', '').strip()}" if datos.get("cp", "").strip() else "") if x.strip())
        pedido = g.gw.checkout(direccion, datos.get("payment_method", ""))
        return redirect(url_for("pedidos.detalle", order_id=pedido.order_id, nuevo=1))
    return render_template("carrito/checkout.html", carrito=carrito, metodos=METODOS_PAGO, datos=datos)
