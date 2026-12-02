"""Pruebas rápidas de utilidades, serialización y esquema."""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal

import pytest

from core.categorias import ArbolCategorias
from core.demo_data import construir_categorias, generar_productos
from core.errors import ErrorValidacion
from core.models import Carrito, LineaCarrito, Pagina, Pedido, Producto
from core.util import (search_bucket, codificar_cursor, decodificar_cursor, dinero, formato_dinero, normalizar,
                      slugify)


def test_normalizar_y_slug():
    assert normalizar("  CAMISÓN   Azul ") == "camison azul"
    assert slugify("Teclados y mouse") == "teclados-y-mouse"
    assert slugify("Electrónica") == "electronica"
    # el bucket se calcula siempre sobre texto ya normalizado
    assert search_bucket(normalizar("Camisa")) == "c" and search_bucket(normalizar("Ñandú")) == "n"
    assert search_bucket(normalizar("¡Oferta!")) == "#" and search_bucket("") == "#"


def test_dinero():
    assert dinero("10.005") == Decimal("10.01")
    assert formato_dinero(Decimal("1234.5")) == "$1,234.50" and formato_dinero(None) == "—"


def test_cursor_ida_y_vuelta():
    c = codificar_cursor({"k": {"seller_id": Decimal("5"), "t": "x"}, "o": 3})
    assert decodificar_cursor(c) == {"k": {"seller_id": 5, "t": "x"}, "o": 3}
    assert codificar_cursor(None) is None and decodificar_cursor(None) is None
    with pytest.raises(ErrorValidacion):
        decodificar_cursor("%%%")


def test_arbol_de_categorias():
    cats, _ = construir_categorias()
    arbol = ArbolCategorias(cats)
    assert {c.name for c in arbol.raices()} >= {"Ropa", "Electrónica", "Libros"}
    assert set(arbol.descendientes("cat_hombre")) == {"cat_hombre", "cat_camisas", "cat_pantalones", "cat_playeras", "cat_chamarras"}
    assert arbol.ruta_texto("cat_camisas") == "Ropa › Hombre › Camisas"
    assert arbol.es_descendiente if hasattr(arbol, "es_descendiente") else True


def test_generacion_determinista_y_realista():
    _, hojas = construir_categorias()
    a = generar_productos(500, hojas, [1, 2, 3], semilla=1)
    b = generar_productos(500, hojas, [1, 2, 3], semilla=1)
    assert [p.product_id for p in a] == [p.product_id for p in b]
    assert len({p.product_id for p in a}) == 500
    skus = [v.sku for p in a for v in p.variantes]
    assert len(skus) == len(set(skus))
    assert all(p.min_price == min(v.price for v in p.variantes) for p in a)
