"""Inicio de sesión, registro y cierre de sesión."""
from __future__ import annotations

from flask import Blueprint, flash, g, redirect, render_template, request, url_for

from core.demo_data import CUENTAS_DEMO
from core.errors import ErrorMarketplace
from core.models import DatosRegistro

from .. import iniciar_sesion

bp = Blueprint("auth", __name__)


def _destino_seguro(siguiente: str | None) -> str | None:
    # solo rutas internas (evita redirecciones abiertas a otros sitios)
    if siguiente and siguiente.startswith("/") and not siguiente.startswith("//"):
        return siguiente
    return None


def _inicio_por_rol(role: str) -> str:
    return url_for("admin.panel") if role == "ADMIN" else url_for("tienda.inicio")


@bp.route("/login", methods=["GET", "POST"])
def login():
    siguiente = _destino_seguro(request.values.get("siguiente"))
    email = ""
    if request.method == "POST":
        email = request.form.get("email", "")
        try:
            sesion = g.gw.login(email, request.form.get("password", ""))
        except ErrorMarketplace as exc:
            flash(str(exc), "danger")
        else:
            iniciar_sesion(sesion.usuario)          # borra cualquier rastro de la sesión anterior
            flash(f"¡Hola, {sesion.usuario.name}! Entraste como {sesion.usuario.role.lower()}.", "success")
            return redirect(siguiente or _inicio_por_rol(sesion.usuario.role))
    cuentas = CUENTAS_DEMO if g.backend.etiqueta == "demo" or request.args.get("ver_cuentas") else ()
    return render_template("auth/login.html", email=email, siguiente=siguiente, cuentas=cuentas,
                           salida=request.args.get("salida"))


@bp.route("/registro", methods=["GET", "POST"])
def registro():
    datos = {}
    if request.method == "POST":
        datos = request.form.to_dict()
        if datos.get("password") != datos.get("password2"):
            flash("Las contraseñas no coinciden.", "danger")
        else:
            try:
                sesion = g.gw.registrar(DatosRegistro(
                    email=datos.get("email", ""), password=datos.get("password", ""),
                    name=datos.get("name", ""), last_name=datos.get("last_name", ""),
                    phone=datos.get("phone") or None, role=datos.get("role", "BUYER")))
            except ErrorMarketplace as exc:
                flash(str(exc), "danger")
            else:
                iniciar_sesion(sesion.usuario)
                flash("¡Tu cuenta está lista! Bienvenido(a) al Marketplace.", "success")
                return redirect(url_for("tienda.inicio"))
    return render_template("auth/registro.html", datos=datos)


@bp.route("/logout", methods=["POST"])
def logout():
    """Cierra sesión SIN dejar rastro en el navegador:
    1) session.clear() vacía la cookie firmada, 2) se borra la cookie, 3) la cabecera
    Clear-Site-Data pide al navegador eliminar caché, cookies y almacenamiento de este sitio."""
    from flask import current_app, session

    g.gw.logout()
    session.clear()
    resp = redirect(url_for("auth.login", salida=1))
    resp.delete_cookie(current_app.config["SESSION_COOKIE_NAME"])
    resp.headers["Clear-Site-Data"] = '"cache", "cookies", "storage"'
    return resp
