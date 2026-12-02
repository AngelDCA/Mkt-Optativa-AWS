"""Imágenes de producto generadas al vuelo (SVG).

Con 17,000 productos de ejemplo no hay fotos reales. En vez de dejar huecos, cada producto
tiene una ilustración única y estable (mismo id → misma imagen): color derivado del id,
icono según la categoría y el título. No consulta ninguna base de datos (todo viene en la URL),
así que la tienda carga 24 imágenes sin costo extra en DynamoDB.

Para usar fotos reales, sube la imagen a S3 y pon su URL en el campo «URL de imagen» del producto.
"""
from __future__ import annotations

import hashlib
from html import escape

from flask import Blueprint, Response, request

bp = Blueprint("imagenes", __name__)

ICONOS = {
    "cat_camisas": "👔", "cat_pantalones": "👖", "cat_playeras": "👕", "cat_chamarras": "🧥",
    "cat_vestidos": "👗", "cat_blusas": "👚", "cat_jeans": "👖", "cat_faldas": "👗",
    "cat_tenis": "👟", "cat_botas": "🥾", "cat_sandalias": "🩴", "cat_zapatos-de-vestir": "👞",
    "cat_celulares": "📱", "cat_laptops": "💻", "cat_monitores": "🖥️", "cat_teclados-y-mouse": "⌨️",
    "cat_audifonos": "🎧", "cat_bocinas": "🔊", "cat_tv-y-video": "📺",
    "cat_sartenes-y-ollas": "🍳", "cat_electrodomesticos": "🔌", "cat_sillas": "🪑", "cat_mesas": "🪵",
    "cat_decoracion": "💡", "cat_jardin": "🪴", "cat_fitness": "🏋️", "cat_ciclismo": "🚴",
    "cat_camping": "⛺", "cat_juguetes": "🎲", "cat_libros": "📚",
}
VISTAS = ("", "Vista lateral", "Detalle")


@bp.route("/img/p/<product_id>.svg")
def producto(product_id: str):
    title = (request.args.get("t") or "Producto")[:60]
    cat = request.args.get("c", "")
    vista = max(0, min(int(request.args.get("v", 0) or 0), 2))
    h = int(hashlib.md5(product_id.encode()).hexdigest()[:8], 16)
    tono = (h % 360 + vista * 40) % 360
    tono2 = (tono + 50) % 360
    icono = ICONOS.get(cat, "🛍️")
    palabras = title.split()
    linea1 = " ".join(palabras[:2])
    linea2 = " ".join(palabras[2:5])
    escala = (1.0, 1.35, 1.8)[vista]
    giro = (0, -12, 8)[vista]
    svg = f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 400 400" width="400" height="400">
<defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1">
<stop offset="0" stop-color="hsl({tono},70%,92%)"/><stop offset="1" stop-color="hsl({tono2},65%,80%)"/>
</linearGradient></defs>
<rect width="400" height="400" fill="url(#g)"/>
<circle cx="{300 - vista * 60}" cy="{90 + vista * 30}" r="{70 + vista * 10}" fill="hsl({tono2},70%,70%)" opacity=".35"/>
<circle cx="80" cy="330" r="60" fill="hsl({tono},60%,65%)" opacity=".25"/>
<g transform="translate(200 175) rotate({giro}) scale({escala})">
<text x="0" y="0" font-size="110" text-anchor="middle" dominant-baseline="central">{icono}</text></g>
<text x="200" y="318" font-family="Segoe UI, Helvetica, Arial, sans-serif" font-size="24" font-weight="700"
 text-anchor="middle" fill="hsl({tono},45%,22%)">{escape(linea1)}</text>
<text x="200" y="348" font-family="Segoe UI, Helvetica, Arial, sans-serif" font-size="18"
 text-anchor="middle" fill="hsl({tono},35%,30%)">{escape(linea2)}</text>
<text x="388" y="388" font-family="Segoe UI, Arial, sans-serif" font-size="13" text-anchor="end"
 fill="hsl({tono},30%,35%)">{VISTAS[vista]}</text>
</svg>"""
    resp = Response(svg, mimetype="image/svg+xml")
    resp.headers["Cache-Control"] = "public, max-age=86400"
    return resp
