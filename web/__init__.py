"""Aplicación Flask del Marketplace.

    create_app()  → arma la app: configuración, conexiones (una sola vez), seguridad de sesión,
                    blueprints y manejo de errores.

Capas:
    web/      Flask: rutas, plantillas Jinja2, sesiones y formularios   (presentación)
    core/     reglas de negocio y acceso a datos (DynamoDB + 2 MySQL)   (dominio, reutilizado del
              proyecto de escritorio original sin cambios de fondo)
"""
from __future__ import annotations

import logging
import secrets
import time
from datetime import timedelta

from flask import Flask, flash, g, redirect, render_template, request, session, url_for
from flask_wtf.csrf import CSRFError, CSRFProtect

from core import trazas
from core.config import Config, cargar_config
from core.errors import (ErrorAutenticacion, ErrorConexion, ErrorMarketplace, ErrorNoEncontrado,
                         ErrorPermiso)
from core.gateways.fabrica import Backend, crear_backend

from . import filtros

log = logging.getLogger(__name__)
csrf = CSRFProtect()


class ContadorProductos:
    """Total exacto de productos (Scan COUNT en DynamoDB), en caché 10 minutos."""

    def __init__(self, backend: Backend, ttl: float = 600):
        self.backend, self.ttl = backend, ttl
        self._valor: int | None = None
        self._t = 0.0

    def valor(self) -> int:
        if self._valor is None or time.monotonic() - self._t > self.ttl:
            try:
                self._valor = self.backend.catalogo.contar_productos()
            except ErrorMarketplace:
                self._valor = self._valor or 0
            self._t = time.monotonic()
        return self._valor

    def ajustar(self, delta: int) -> None:
        if self._valor is not None:
            self._valor += delta


def create_app(cfg: Config | None = None, backend: Backend | None = None) -> Flask:
    cfg = cfg or cargar_config()
    app = Flask(__name__)

    secret = cfg.secret_key
    if not secret:
        secret = secrets.token_hex(32)
        log.warning("FLASK_SECRET_KEY no está definido: se generó uno temporal (las sesiones se pierden "
                    "al reiniciar). Defínelo en el .env para producción.")
    app.config.update(
        SECRET_KEY=secret,
        SESSION_COOKIE_NAME="mkt_sesion",
        SESSION_COOKIE_HTTPONLY=True,          # JavaScript no puede leer la cookie
        SESSION_COOKIE_SAMESITE="Lax",         # no se envía en peticiones POST de otros sitios
        SESSION_COOKIE_SECURE=cfg.cookie_segura,
        PERMANENT_SESSION_LIFETIME=timedelta(hours=2),
        WTF_CSRF_TIME_LIMIT=None,
        MAX_CONTENT_LENGTH=2 * 1024 * 1024,
        MKT_CONFIG=cfg,
    )
    csrf.init_app(app)

    t0 = time.time()
    app.extensions["mkt_backend"] = backend or crear_backend(cfg)
    app.extensions["mkt_contador"] = ContadorProductos(app.extensions["mkt_backend"])
    log.info("Backend «%s» listo en %.1f s", cfg.modo, time.time() - t0)

    filtros.registrar(app)
    _registrar_sesion(app)
    _registrar_errores(app)

    from .vistas import admin, auth, carrito, imagenes, pedidos, tienda, vendedor
    for bp in (auth.bp, tienda.bp, imagenes.bp, carrito.bp, pedidos.bp, vendedor.bp, admin.bp):
        app.register_blueprint(bp)
    return app


# ============================================================================ sesión
def _registrar_sesion(app: Flask) -> None:
    @app.before_request
    def cargar_usuario():
        """Reconstruye el usuario en CADA petición desde la cookie firmada.

        * El gateway es nuevo en cada petición → no hay estado compartido entre usuarios.
        * El usuario se vuelve a leer de MySQL → si el admin lo suspende o le cambia el rol,
          el cambio aplica de inmediato (no se queda «la sesión pasada»).
        """
        trazas.iniciar()
        backend: Backend = app.extensions["mkt_backend"]
        g.backend = backend
        g.gw = backend.gateway()
        g.usuario = None
        uid = session.get("uid")
        if uid is None or request.endpoint in ("static", "imagenes.producto"):
            return
        try:
            u = backend.sql.usuario_por_id(int(uid))
        except ErrorConexion:
            raise
        if not u or u.status != "ACTIVE" or session.get("version") != _huella(u):
            if u and u.status == "ACTIVE":
                session["version"] = _huella(u)     # cambió su rol: se respeta el nuevo
            else:
                session.clear()
                flash("Tu sesión terminó (la cuenta ya no está activa). Inicia sesión de nuevo.", "warning")
                return
        g.usuario = u
        g.gw.usar_usuario(u)

    @app.after_request
    def cabeceras(resp):
        # Páginas con datos personales: el navegador NO debe guardarlas en caché. Así, tras cerrar
        # sesión, el botón «Atrás» no muestra el carrito o los pedidos del usuario anterior.
        if request.endpoint not in ("static", "imagenes.producto"):
            resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
            resp.headers["Pragma"] = "no-cache"
            resp.headers["Vary"] = "Cookie"
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("X-Frame-Options", "DENY")
        resp.headers.setdefault("Referrer-Policy", "same-origin")
        # Procesos de servidor (SP / Lambda) que no se mostraron en esta respuesta → a la siguiente
        pendientes = trazas.recoger()
        if pendientes and resp.status_code in (301, 302, 303):
            lista = session.get("procesos", [])
            lista += [p.__dict__ for p in pendientes]
            session["procesos"] = lista[-8:]
        return resp

    @app.context_processor
    def contexto():
        def procesos_de_la_peticion():
            previos = session.pop("procesos", [])
            actuales = [p.__dict__ for p in trazas.recoger()]
            vistos, salida = set(), []
            for p in previos + actuales:
                clave = (p["tipo"], p["name"])
                if clave not in vistos:
                    vistos.add(clave)
                    salida.append(p)
            return salida

        cfg: Config = app.config["MKT_CONFIG"]
        u = g.get("usuario")
        # Información técnica (leyendas de stored procedures / Lambda, nombres de tablas, detalles de errores):
        #   todos → cualquier visitante (útil para la demostración al cliente)
        #   admin → solo administradores (lo realista: un comprador no ve cómo está hecha la app)
        #   nadie → oculta para todos
        ver_tecnico = cfg.info_tecnica == "todos" or (cfg.info_tecnica == "admin" and u is not None and u.role == "ADMIN")
        return {"ver_tecnico": ver_tecnico, "usuario": g.get("usuario"), "modo": cfg.modo, "cfg": cfg,
                "procesos_de_la_peticion": procesos_de_la_peticion,
                "total_productos": app.extensions["mkt_contador"].valor}


def _huella(u) -> str:
    return f"{u.user_id}:{u.role}"


def iniciar_sesion(u) -> None:
    """Limpia TODO lo anterior (otra cuenta, carrito en caché, mensajes) y abre la sesión nueva."""
    session.clear()
    session.permanent = True
    session["uid"] = u.user_id
    session["version"] = _huella(u)
    session["inicio"] = int(time.time())


# ============================================================================ errores
def _registrar_errores(app: Flask) -> None:
    def volver(defecto: str = "tienda.inicio"):
        destino = request.referrer
        if not destino or not destino.startswith(request.host_url):
            destino = url_for(defecto)
        return redirect(destino)

    @app.errorhandler(ErrorAutenticacion)
    def _auth(exc):
        flash(str(exc), "warning")
        return redirect(url_for("auth.login", siguiente=request.full_path.rstrip("?") if request.method == "GET" else None))

    @app.errorhandler(ErrorPermiso)
    def _permiso(exc):
        if request.method == "POST":
            flash(str(exc), "danger")
            return volver()
        return render_template("error.html", title="Sin permiso", mensaje=str(exc), codigo=403), 403

    @app.errorhandler(ErrorNoEncontrado)
    def _no_encontrado(exc):
        if request.method == "POST":
            flash(str(exc), "danger")
            return volver()
        return render_template("error.html", title="No encontrado", mensaje=str(exc), codigo=404), 404

    @app.errorhandler(ErrorConexion)
    def _conexion(exc):
        log.error("Error de conexión: %s", exc)
        return render_template("error.html", title="No se pudo conectar con la base de datos",
                               mensaje=str(exc), codigo=503, conexion=True), 503

    @app.errorhandler(ErrorMarketplace)
    def _negocio(exc):
        flash(str(exc), "danger")
        for d in exc.detalles:
            flash(d, "danger")
        return volver()

    @app.errorhandler(CSRFError)
    def _csrf(exc):
        flash("El formulario expiró o tu sesión cambió. Vuelve a intentarlo.", "warning")
        return volver()

    @app.errorhandler(404)
    def _404(exc):
        return render_template("error.html", title="Página no encontrada",
                               mensaje="La dirección no existe.", codigo=404), 404
