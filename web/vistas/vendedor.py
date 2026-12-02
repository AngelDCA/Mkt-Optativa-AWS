"""Panel del VENDEDOR: sus productos (alta, modificación, baja) y sus ventas."""
from __future__ import annotations

from flask import Blueprint, g, redirect, render_template, request, url_for

from ..seguridad import requiere_rol
from . import _productos

bp = Blueprint("vendedor", __name__, url_prefix="/vendedor")


@bp.route("/productos")
@requiere_rol("SELLER")
def productos():
    pagina = g.gw.listar_mis_productos(cursor=request.args.get("cursor") or None, limite=30)
    return render_template("gestion/lista.html", pagina=pagina, title="Mis productos", admin=False)


@bp.route("/productos/nuevo", methods=["GET", "POST"])
@requiere_rol("SELLER")
def nuevo():
    return _productos.formulario(None, "vendedor.editar", "vendedor.productos")


@bp.route("/productos/<product_id>/editar", methods=["GET", "POST"])
@requiere_rol("SELLER")
def editar(product_id: str):
    return _productos.formulario(product_id, "vendedor.editar", "vendedor.productos")


@bp.route("/productos/<product_id>/estatus", methods=["POST"])
@requiere_rol("SELLER")
def status(product_id: str):
    _productos.cambiar_estatus(product_id)
    return redirect(request.referrer or url_for("vendedor.productos"))


@bp.route("/productos/<product_id>/eliminar", methods=["POST"])
@requiere_rol("SELLER")
def eliminar(product_id: str):
    _productos.eliminar(product_id)
    return redirect(url_for("vendedor.productos"))


@bp.route("/variantes/<variant_id>/precio", methods=["POST"])
@requiere_rol("SELLER")
def price(variant_id: str):
    product_id = _productos.cambiar_precio(variant_id)
    return redirect(url_for("vendedor.editar", product_id=product_id))


@bp.route("/ventas")
@requiere_rol("SELLER")
def ventas():
    pagina = g.gw.listar_mis_ventas(cursor=request.args.get("cursor") or None, limite=30)
    return render_template("vendedor/ventas.html", pagina=pagina)
