"""Pruebas de la aplicación web (modo demo, sin AWS)."""
import re

from .conftest import entrar


def _un_producto(cliente):
    html = cliente.get("/tienda").get_data(as_text=True)
    return re.search(r"/producto/([0-9a-f]{32})", html).group(1)


def test_tienda_publica_y_detalle(cliente):
    r = cliente.get("/tienda")
    assert r.status_code == 200 and "Catálogo total" in r.get_data(as_text=True)
    pid = _un_producto(cliente)
    html = cliente.get(f"/producto/{pid}").get_data(as_text=True)
    assert "Especificaciones" in html and "Garantía" in html


def test_compra_completa_con_procedimientos(app, cliente):
    app.config["MKT_CONFIG"].info_tecnica = "todos"
    entrar(cliente, "comprador@demo.com", "Compra1234")
    pid = _un_producto(cliente)
    html = cliente.get(f"/producto/{pid}").get_data(as_text=True)
    vid = re.search(r'name="variant_id" id="v\d+" value="([0-9a-f]+)"', html).group(1)
    assert cliente.post("/carrito/agregar", data={"variant_id": vid, "quantity": 1}).status_code == 302
    r = cliente.post("/carrito/checkout", data={"calle": "Av. Universidad 1000", "colonia": "Centro",
                                                "ciudad": "Morelos", "cp": "62760", "payment_method": "CARD"})
    url_pedido = r.location
    html = cliente.get(url_pedido).get_data(as_text=True)
    assert "Gracias por tu compra" in html
    for sp in ("sp_create_order", "sp_register_payment", "sp_change_order_status"):
        assert sp in html


def test_info_tecnica_solo_para_admin(app, cliente):
    cfg = app.config["MKT_CONFIG"]
    entrar(cliente, "comprador@demo.com", "Compra1234")
    pid = _un_producto(cliente)
    cfg.info_tecnica = "admin"
    html = cliente.get(f"/producto/{pid}").get_data(as_text=True)
    assert "sp_add_to_cart" not in html and "DynamoDB" not in cliente.get("/tienda").get_data(as_text=True)
    cfg.info_tecnica = "todos"
    assert "sp_add_to_cart" in cliente.get(f"/producto/{pid}").get_data(as_text=True)
    cliente.post("/logout")
    entrar(cliente, "admin@demo.com", "Admin1234")
    cfg.info_tecnica = "admin"
    assert "sp_admin_summary" in cliente.get("/admin/").get_data(as_text=True)


def test_logout_borra_todo_y_cambio_de_cuenta(cliente):
    entrar(cliente, "vendedor1@demo.com", "Vende1234")
    assert cliente.get("/vendedor/productos").status_code == 200
    r = cliente.post("/logout")
    assert "cookies" in r.headers["Clear-Site-Data"]
    assert cliente.get("/vendedor/productos").status_code == 302          # ya no hay sesión
    entrar(cliente, "comprador@demo.com", "Compra1234")
    assert cliente.get("/vendedor/productos").status_code == 403          # no se heredó el rol anterior
    assert "no-store" in cliente.get("/carrito/").headers["Cache-Control"]


def test_admin_alta_baja_modificacion_eliminacion(cliente):
    entrar(cliente, "admin@demo.com", "Admin1234")
    html = cliente.get("/admin/productos/nuevo").get_data(as_text=True)
    vend = re.search(r'name="seller_id" required><option value="(\d+)"', html).group(1)
    r = cliente.post("/admin/productos/nuevo", data={
        "title": "Producto de prueba", "category_id": "cat_libros", "status": "ACTIVE", "seller_id": vend,
        "specifications": "Páginas: 100", "v_id": [""], "v_sku": ["TST-0001"], "v_precio": ["100"],
        "v_stock": ["3"], "v_atributos": ["Formato=Digital"], "v_estatus": ["ACTIVE"]})
    pid = r.location.split("/")[-2]
    html = cliente.get(r.location).get_data(as_text=True)
    vid = re.search(r"/admin/variantes/([0-9a-f]+)/precio", html).group(1)
    cliente.post(f"/admin/variantes/{vid}/precio", data={"price": "88.50"})
    assert "$88.50" in cliente.get(f"/producto/{pid}").get_data(as_text=True)
    cliente.post(f"/admin/productos/{pid}/estatus", data={"status": "INACTIVE"})
    cliente.post("/logout")
    assert cliente.get(f"/producto/{pid}").status_code == 404             # dado de baja: oculto al público
    entrar(cliente, "admin@demo.com", "Admin1234")
    cliente.post(f"/admin/productos/{pid}/eliminar")
    assert cliente.get(f"/producto/{pid}").status_code == 404


def test_paginas_admin(cliente):
    entrar(cliente, "admin@demo.com", "Admin1234")
    for url in ("/admin/", "/admin/usuarios", "/admin/categorias", "/admin/pedidos", "/admin/pagos",
                "/admin/arquitectura", "/admin/productos"):
        assert cliente.get(url).status_code == 200, url
    assert "sp_admin_summary" in cliente.get("/admin/").get_data(as_text=True)


def test_comprador_no_entra_a_admin(cliente):
    entrar(cliente, "comprador@demo.com", "Compra1234")
    assert cliente.get("/admin/").status_code == 403
