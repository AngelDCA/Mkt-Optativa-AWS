"""Catálogo público: los 17,000+ productos, búsqueda, categorías y detalle."""
from __future__ import annotations

from flask import Blueprint, current_app, g, redirect, render_template, request, url_for

from core.categorias import ArbolCategorias
from core.models import Elegibilidad, FiltroProductos

bp = Blueprint("tienda", __name__)


def _filtro() -> FiltroProductos:
    return FiltroProductos(q=(request.args.get("q") or "").strip() or None,
                           category_id=request.args.get("cat") or None,
                           en_cualquier_parte=request.args.get("modo") == "contiene")


def _arbol() -> ArbolCategorias:
    return ArbolCategorias(g.gw.listar_categorias())


@bp.route("/")
def raiz():
    return redirect(url_for("tienda.inicio"))


@bp.route("/tienda")
def inicio():
    filtro = _filtro()
    tam = current_app.config["MKT_CONFIG"].tamano_pagina
    pagina = g.gw.listar_productos(filtro, cursor=request.args.get("cursor") or None, limite=tam)
    arbol = _arbol()
    return render_template("tienda/inicio.html", pagina=pagina, filtro=filtro, arbol=arbol,
                           categoria=arbol.por_id.get(filtro.category_id or ""),
                           ruta=arbol.ruta(filtro.category_id), pagina_n=int(request.args.get("n", 1)))


@bp.route("/tienda/mas")
def mas():
    """Fragmento HTML con la siguiente página de tarjetas (botón «Cargar más» / scroll infinito)."""
    tam = current_app.config["MKT_CONFIG"].tamano_pagina
    pagina = g.gw.listar_productos(_filtro(), cursor=request.args.get("cursor") or None, limite=tam)
    return render_template("tienda/_tarjetas.html", productos=pagina.items, siguiente=pagina.siguiente)


@bp.route("/producto/<product_id>")
def producto(product_id: str):
    p = g.gw.obtener_producto(product_id)
    resenas = g.gw.listar_resenas(product_id, cursor=request.args.get("cursor_resenas") or None, limite=10)
    eleg = Elegibilidad(False, "Inicia sesión para reseñar.")
    if g.usuario:
        eleg = g.gw.elegibilidad_resena(product_id)
    arbol = _arbol()
    variante_sel = request.args.get("variante")
    disponibles = [v for v in p.variantes if v.status == "ACTIVE" and v.stock_quantity > 0]
    if not variante_sel and disponibles:
        variante_sel = disponibles[0].variant_id
    return render_template("tienda/producto.html", p=p, resenas=resenas, elegibilidad=eleg,
                           ruta=arbol.ruta(p.category_id), variante_sel=variante_sel)
