"""Panel de ADMINISTRACIÓN: indicadores, productos (alta/baja/modificación/eliminación),
usuarios, categorías, pedidos, pagos y arquitectura (conexiones y recursos de AWS)."""
from __future__ import annotations

import time

import requests
from flask import Blueprint, current_app, flash, g, redirect, render_template, request, url_for

from core.catalogo.esquema import definiciones
from core.categorias import ArbolCategorias
from core.models import ESTATUS_PEDIDO, ROLES, Categoria
from core.relacional.esquema import meta_ops, meta_usuarios

from ..seguridad import requiere_rol
from . import _productos
from .tienda import _filtro

bp = Blueprint("admin", __name__, url_prefix="/admin")
ADMIN = "ADMIN"


@bp.route("/")
@requiere_rol(ADMIN)
def panel():
    total = current_app.extensions["mkt_contador"].valor()
    est = g.gw.estadisticas(total)      # → sp_resumen_administrativo
    return render_template("admin/panel.html", est=est)


# ------------------------------------------------------------------ productos
@bp.route("/productos")
@requiere_rol(ADMIN)
def productos():
    filtro = _filtro()
    pagina = g.gw.listar_productos_admin(filtro, cursor=request.args.get("cursor") or None, limite=30)
    arbol = ArbolCategorias(g.gw.listar_categorias())
    return render_template("gestion/lista.html", pagina=pagina, title="Productos", admin=True, filtro=filtro,
                           categorias=[(c, len(arbol.ruta(c.category_id)) - 1) for c in arbol.ordenadas_por_ruta()],
                           arbol=arbol)


@bp.route("/productos/nuevo", methods=["GET", "POST"])
@requiere_rol(ADMIN)
def producto_nuevo():
    return _productos.formulario(None, "admin.producto_editar", "admin.productos")


@bp.route("/productos/<product_id>/editar", methods=["GET", "POST"])
@requiere_rol(ADMIN)
def producto_editar(product_id: str):
    return _productos.formulario(product_id, "admin.producto_editar", "admin.productos")


@bp.route("/productos/<product_id>/estatus", methods=["POST"])
@requiere_rol(ADMIN)
def producto_estatus(product_id: str):
    _productos.cambiar_estatus(product_id)
    return redirect(request.referrer or url_for("admin.productos"))


@bp.route("/productos/<product_id>/eliminar", methods=["POST"])
@requiere_rol(ADMIN)
def producto_eliminar(product_id: str):
    _productos.eliminar(product_id)
    return redirect(url_for("admin.productos"))


@bp.route("/variantes/<variant_id>/precio", methods=["POST"])
@requiere_rol(ADMIN)
def variante_precio(variant_id: str):
    product_id = _productos.cambiar_precio(variant_id)
    return redirect(url_for("admin.producto_editar", product_id=product_id))


# ------------------------------------------------------------------ usuarios
@bp.route("/usuarios")
@requiere_rol(ADMIN)
def usuarios():
    pagina = g.gw.listar_usuarios(role=request.args.get("role") or None, status=request.args.get("status") or None,
                                  q=request.args.get("q") or None, cursor=request.args.get("cursor") or None,
                                  limite=30)
    return render_template("admin/usuarios.html", pagina=pagina, roles=ROLES)


@bp.route("/usuarios/<int:user_id>", methods=["POST"])
@requiere_rol(ADMIN)
def usuario_actualizar(user_id: int):
    u = g.gw.actualizar_usuario(user_id, role=request.form.get("role") or None,
                                status=request.form.get("status") or None)
    flash(f"Usuario {u.email} actualizado: {u.role} · {u.status}. "
          "El cambio aplica en su siguiente clic (su sesión se revalida en cada petición).", "success")
    return redirect(request.referrer or url_for("admin.usuarios"))


# ------------------------------------------------------------------ categorías
@bp.route("/categorias", methods=["GET", "POST"])
@requiere_rol(ADMIN)
def categorias():
    if request.method == "POST":
        f = request.form
        crear = not f.get("category_id")
        g.gw.guardar_categoria(Categoria(category_id=f.get("category_id", ""), name=f.get("name", ""),
                                         slug=f.get("slug", ""), parent_category_id=f.get("parent_category_id") or None,
                                         status=f.get("status", "ACTIVE")), crear=crear)
        flash("Categoría creada." if crear else "Categoría actualizada.", "success")
        return redirect(url_for("admin.categorias"))
    arbol = ArbolCategorias(g.gw.listar_categorias())
    return render_template("admin/categorias.html", arbol=arbol,
                           categorias=[(c, len(arbol.ruta(c.category_id)) - 1) for c in arbol.ordenadas_por_ruta()])


# ------------------------------------------------------------------ pedidos y pagos
@bp.route("/pedidos")
@requiere_rol(ADMIN)
def pedidos():
    pagina = g.gw.listar_pedidos_admin(status=request.args.get("status") or None,
                                       cursor=request.args.get("cursor") or None, limite=30)
    return render_template("admin/pedidos.html", pagina=pagina, lista_estatus=ESTATUS_PEDIDO)


@bp.route("/pagos")
@requiere_rol(ADMIN)
def pagos():
    pagina = g.gw.listar_pagos(cursor=request.args.get("cursor") or None, limite=30)
    return render_template("admin/pagos.html", pagina=pagina)


# ------------------------------------------------------------------ arquitectura
@bp.route("/arquitectura")
@requiere_rol(ADMIN)
def arquitectura():
    cfg = current_app.config["MKT_CONFIG"]
    backend = g.backend
    conexiones = g.gw.estado_conexiones()
    api = None
    if cfg.api_gateway_url:
        t0 = time.perf_counter()
        try:
            r = requests.get(f"{cfg.api_gateway_url}/products", params={"limite": 1}, timeout=6)
            api = {"ok": r.ok, "detalle": f"HTTP {r.status_code}", "ms": round((time.perf_counter() - t0) * 1000)}
        except Exception as exc:  # noqa: BLE001
            api = {"ok": False, "detalle": str(exc)[:160], "ms": None}
    lambdas = []
    if cfg.modo == "directo":
        try:
            import boto3
            cliente = boto3.client("lambda", region_name=cfg.aws_region)
            for f in cliente.list_functions(MaxItems=50).get("Functions", []):
                if f["FunctionName"].startswith("mkt"):
                    lambdas.append({"name": f["FunctionName"], "runtime": f.get("Runtime"),
                                    "memoria": f.get("MemorySize"), "role": f.get("Role", "").split("/")[-1]})
        except Exception as exc:  # noqa: BLE001
            lambdas.append({"error": str(exc)[:200]})
    tablas_sql = []
    for base, meta in ((backend.sql.usuarios_db.url.database or "mkt_users", meta_usuarios),
                       (backend.sql.ops_db.url.database or "mkt_operations", meta_ops)):
        for t in meta.sorted_tables:
            fks = [f"{fk.parent.name} → {fk.column.table.name}.{fk.column.name}" for fk in t.foreign_keys]
            tablas_sql.append({"base": base if cfg.modo == "directo" else base.split("/")[-1], "tabla": t.name,
                               "pk": ", ".join(c.name for c in t.primary_key.columns), "fks": fks})
    return render_template("admin/arquitectura.html", conexiones=conexiones, api=api, lambdas=lambdas,
                           tablas_dynamo=definiciones(cfg.dynamo_prefijo), tablas_sql=tablas_sql,
                           sps=backend.sql.procedimientos_instalados(), usa_sp=backend.sql.usa_sp,
                           lambda_precios=cfg.lambda_precios)
