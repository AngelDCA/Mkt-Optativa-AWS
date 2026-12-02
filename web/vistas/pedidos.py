"""Pedidos del comprador, cambios de estatus y reseñas."""
from __future__ import annotations

from flask import Blueprint, flash, g, redirect, render_template, request, url_for

from core.models import TRANSICIONES_PEDIDO

from ..seguridad import requiere_login, requiere_rol

bp = Blueprint("pedidos", __name__)


@bp.route("/pedidos")
@requiere_rol("BUYER", "SELLER")
def mis_pedidos():
    pagina = g.gw.listar_mis_pedidos(cursor=request.args.get("cursor") or None, limite=15)
    return render_template("pedidos/lista.html", pagina=pagina)


@bp.route("/pedidos/<int:order_id>")
@requiere_login
def detalle(order_id: int):
    p = g.gw.obtener_pedido(order_id)
    u = g.usuario
    acciones = []
    for destino in TRANSICIONES_PEDIDO.get(p.status, ()):
        par = (p.status, destino)
        if u.role == "ADMIN" or (p.buyer_id == u.user_id and par in {
                ("PENDING", "CANCELLED"), ("PAID", "CANCELLED"), ("SHIPPED", "DELIVERED")}) \
                or (u.role == "SELLER" and par == ("PAID", "SHIPPED") and p.buyer_id != u.user_id):
            acciones.append(destino)
    return render_template("pedidos/detalle.html", p=p, acciones=acciones, nuevo=request.args.get("nuevo"))


@bp.route("/pedidos/<int:order_id>/estatus", methods=["POST"])
@requiere_login
def cambiar_estatus(order_id: int):
    nuevo = request.form.get("status", "")
    g.gw.cambiar_estatus_pedido(order_id, nuevo)
    textos = {"CANCELLED": "Pedido cancelado. Se reembolsó el pago y se devolvieron las existencias.",
              "DELIVERED": "¡Gracias! Marcaste el pedido como entregado. Ya puedes reseñar sus productos.",
              "SHIPPED": "Pedido marcado como enviado.", "PAID": "Pedido marcado como pagado."}
    flash(textos.get(nuevo, "Estatus actualizado."), "success")
    volver = request.form.get("volver", "")
    if not (volver.startswith("/") and not volver.startswith("//")):
        volver = url_for("pedidos.detalle", order_id=order_id)
    return redirect(volver)


@bp.route("/producto/<product_id>/resena", methods=["POST"])
@requiere_login
def resenar(product_id: str):
    try:
        rating = int(request.form.get("rating", 0))
    except ValueError:
        rating = 0
    g.gw.crear_resena(product_id, rating, request.form.get("comment", ""))
    flash("¡Gracias por tu reseña!", "success")
    return redirect(url_for("tienda.producto", product_id=product_id) + "#resenas")
