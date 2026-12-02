"""Filtros y funciones globales de Jinja2."""
from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

from flask import Flask, url_for

from core.util import formato_dinero

ZONA = ZoneInfo("America/Mexico_City")

# Los códigos se guardan en inglés en las bases; la interfaz los muestra en español.
ETIQUETAS = {
    "ACTIVE": "Activo", "INACTIVE": "Inactivo", "SUSPENDED": "Suspendido",
    "PENDING": "Pendiente", "PAID": "Pagado", "SHIPPED": "Enviado", "DELIVERED": "Entregado",
    "CANCELLED": "Cancelado", "APPROVED": "Aprobado", "REJECTED": "Rechazado", "REFUNDED": "Reembolsado",
    "CONVERTED": "Convertido", "ABANDONED": "Abandonado",
    "BUYER": "Comprador", "SELLER": "Vendedor", "ADMIN": "Administrador",
    "CARD": "Tarjeta", "TRANSFER": "Transferencia", "PAYPAL": "PayPal", "OXXO": "OXXO",
}

COLOR_ESTATUS = {
    "ACTIVE": "success", "INACTIVE": "secondary", "SUSPENDED": "danger",
    "PENDING": "warning", "PAID": "primary", "SHIPPED": "info", "DELIVERED": "success",
    "CANCELLED": "secondary", "APPROVED": "success", "REJECTED": "danger", "REFUNDED": "secondary",
    "BUYER": "info", "SELLER": "primary", "ADMIN": "dark",
}


def fecha(dt: datetime | None, formato: str = "%d/%m/%Y %H:%M") -> str:
    if not dt:
        return "—"
    return dt.astimezone(ZONA).strftime(formato)


def img_producto(p, vista: int = 0) -> str:
    """URL de la imagen de un producto: la suya (S3, etc.) o una ilustración generada."""
    if vista == 0 and getattr(p, "image_url", ""):
        return p.image_url
    return url_for("imagenes.producto", product_id=p.product_id, t=(p.title or "")[:60],
                   c=p.category_id, v=vista)


def atributos_texto(attributes: dict) -> str:
    return " · ".join(f"{k}: {v}" for k, v in (attributes or {}).items()) or "Única"


def registrar(app: Flask) -> None:
    app.jinja_env.filters["dinero"] = formato_dinero
    app.jinja_env.filters["fecha"] = fecha
    app.jinja_env.filters["attributes"] = atributos_texto
    app.jinja_env.filters["es"] = lambda s: ETIQUETAS.get(s, s)
    app.jinja_env.filters["color"] = lambda s: COLOR_ESTATUS.get(s, "secondary")
    app.jinja_env.filters["miles"] = lambda n: f"{int(n or 0):,}"
    app.jinja_env.globals["img_producto"] = img_producto
