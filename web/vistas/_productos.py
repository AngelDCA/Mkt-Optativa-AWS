"""Formulario de producto compartido por VENDEDOR (sus productos) y ADMIN (todos).

Alta, modificación, baja lógica (INACTIVO), eliminación definitiva y cambio rápido de precio.
"""
from __future__ import annotations

from decimal import Decimal, InvalidOperation

from flask import current_app, flash, g, redirect, render_template, request, url_for

from core.categorias import ArbolCategorias
from core.errors import ErrorMarketplace, ErrorValidacion
from core.models import DatosProducto, DatosVariante, Producto


def _pares(texto: str, sep_pares: str, sep_kv: str) -> dict[str, str]:
    """«Talla=M; Color=Azul» → {"Talla": "M", "Color": "Azul"}"""
    salida: dict[str, str] = {}
    for trozo in (texto or "").replace("\r", "").split(sep_pares):
        if not trozo.strip():
            continue
        if sep_kv not in trozo:
            raise ErrorValidacion(f"«{trozo.strip()}» debe tener el formato Nombre{sep_kv}Valor.")
        k, v = trozo.split(sep_kv, 1)
        salida[k.strip()] = v.strip()
    return salida


def leer_formulario() -> DatosProducto:
    f = request.form
    variantes = []
    filas = zip(f.getlist("v_id"), f.getlist("v_sku"), f.getlist("v_precio"), f.getlist("v_stock"),
                f.getlist("v_atributos"), f.getlist("v_estatus"))
    for id_v, sku, price, stock, attributes, status in filas:
        if not id_v and not sku.strip() and not price.strip():
            continue  # fila vacía
        try:
            precio_d = Decimal(price.replace(",", "").replace("$", "").strip())
            stock_i = int(stock or 0)
        except (InvalidOperation, ValueError) as exc:
            raise ErrorValidacion(f"Revisa el precio y las existencias de la variante «{sku}».") from exc
        variantes.append(DatosVariante(sku=sku, price=precio_d, stock_quantity=stock_i,
                                       attributes=_pares(attributes, ";", "="), status=status or "ACTIVE",
                                       variant_id=id_v or None))
    seller_id = f.get("seller_id")
    return DatosProducto(
        title=f.get("title", ""), category_id=f.get("category_id", ""), description=f.get("description", ""),
        brand=f.get("brand", ""), status=f.get("status", "ACTIVE"), variantes=variantes,
        image_url=f.get("image_url", ""), specifications=_pares(f.get("specifications", ""), "\n", ":"),
        seller_id=int(seller_id) if seller_id else None)


def _vacio() -> Producto:
    return Producto(product_id="", title="", category_id="", seller_id=0)


def _desde_form(datos: DatosProducto, base: Producto | None) -> Producto:
    """Para volver a pintar el formulario con lo que el usuario escribió si hubo un error."""
    from core.models import Variante
    p = base or _vacio()
    p.title, p.category_id, p.description, p.brand = datos.title, datos.category_id, datos.description, datos.brand
    p.status, p.image_url, p.specifications = datos.status, datos.image_url, datos.specifications
    p.variantes = [Variante(v.variant_id or "", p.product_id, v.sku, v.price, v.stock_quantity, v.attributes,
                            v.status) for v in datos.variantes]
    return p


def formulario(product_id: str | None, plantilla_volver: str, endpoint_lista: str):
    """GET: muestra el formulario. POST: guarda (alta o modificación)."""
    es_admin = g.usuario.role == "ADMIN"
    producto = g.gw.obtener_producto(product_id) if product_id else None
    if producto and not es_admin and producto.seller_id != g.usuario.user_id:
        from core.errors import ErrorPermiso
        raise ErrorPermiso("Este producto no es tuyo.")
    vendedor_sel = None
    if request.method == "POST":
        datos = leer_formulario()
        vendedor_sel = datos.seller_id
        try:
            guardado = g.gw.guardar_producto(datos, product_id)
        except ErrorMarketplace as exc:
            flash(str(exc), "danger")
            producto = _desde_form(datos, producto)
        else:
            if not product_id:
                current_app.extensions["mkt_contador"].ajustar(+1)
            flash("Producto dado de alta." if not product_id else "Cambios guardados.", "success")
            return redirect(url_for(plantilla_volver, product_id=guardado.product_id))
    arbol = ArbolCategorias(g.gw.listar_categorias())
    vendedores = g.gw.listar_vendedores() if es_admin and not product_id else []
    return render_template("gestion/formulario.html", p=producto or _vacio(), nuevo=not product_id,
                           categorias=[(c, len(arbol.ruta(c.category_id)) - 1) for c in arbol.ordenadas_por_ruta()
                                       if c.status == "ACTIVE"],
                           vendedores=vendedores, vendedor_sel=vendedor_sel, endpoint_lista=endpoint_lista,
                           endpoint_editar=plantilla_volver)


def cambiar_estatus(product_id: str):
    nuevo = request.form.get("status", "")
    g.gw.cambiar_estatus_producto(product_id, nuevo)
    flash("Producto reactivado: vuelve a verse en la tienda." if nuevo == "ACTIVE"
          else "Producto dado de baja: ya no se muestra en la tienda (se puede reactivar).", "success")


def eliminar(product_id: str):
    g.gw.eliminar_producto(product_id)
    current_app.extensions["mkt_contador"].ajustar(-1)
    flash("Producto eliminado definitivamente (con sus variantes y reseñas).", "success")


def cambiar_precio(variant_id: str) -> str:
    p = g.gw.actualizar_precio(variant_id, request.form.get("price", "").replace(",", "").replace("$", ""))
    flash("Precio actualizado.", "success")
    return p.product_id
