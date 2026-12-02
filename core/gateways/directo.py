"""Gateway «directo»: orquesta las tres bases de datos desde Python.

Este archivo es, en la práctica, el **diseño de referencia del backend**: contiene las
reglas de negocio que cruzan bases de datos (no existen JOIN ni transacciones entre
DynamoDB y los dos MySQL):

  * checkout  → saga: reservar stock (DynamoDB, atómico) → crear pedido (MySQL B, transacción)
                → registrar pago (MySQL A). Si un paso falla, se compensa el anterior.
  * reseñas   → solo quien recibió el producto (MySQL B) puede reseñar (DynamoDB).
  * pedidos   → líneas enriquecidas con título/SKU (DynamoDB) tras leerlas de MySQL B.

En la versión web esta clase vive en el SERVIDOR (Flask): el navegador nunca ve credenciales
de MySQL ni de AWS. La capa web crea una instancia por petición (ver gateways/fabrica.py).
"""
from __future__ import annotations

import logging
import re
import threading
import time
from decimal import Decimal

import bcrypt

from ..catalogo.base import CatalogoBase
from ..categorias import ArbolCategorias
from ..errors import (ErrorAutenticacion, ErrorConflicto, ErrorMarketplace, ErrorNoEncontrado, ErrorPago,
                      ErrorPermiso, ErrorStock, ErrorValidacion)
from ..models import (METODOS_PAGO, ROLES, TRANSICIONES_PEDIDO, Carrito, Categoria, DatosProducto,
                      DatosRegistro, Elegibilidad, EstadoConexion, Estadisticas, FiltroProductos,
                      LineaCarrito, LineaVenta, Pago, Pagina, Pedido, Producto, ProductoResumen,
                      Resena, Sesion, Usuario)
from ..pagos import Pasarela, PasarelaSimulada
from ..precios import ServicioPrecios
from ..relacional.almacen import AlmacenSql
from ..util import dinero, normalizar, nuevo_id, slugify
from .base import Gateway

log = logging.getLogger(__name__)

_RE_CORREO = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]{2,}$")
_RE_SKU = re.compile(r"^[A-Z0-9][A-Z0-9._-]{1,39}$")
_RE_URL = re.compile(r"^https?://[^\s\"'<>]{3,490}$")
_HASH_FALSO = bcrypt.hashpw(b"contrasena-falsa", bcrypt.gensalt(4))  # igualar tiempos si el correo no existe
MAX_PRECIO = Decimal("10000000")


def nombre_publico(u: Usuario) -> str:
    """Nombre que se muestra a otros usuarios: «María G.»"""
    return f"{u.name} {u.last_name[:1]}.".strip()


class GatewayDirecto(Gateway):
    def __init__(self, catalogo: CatalogoBase, sql: AlmacenSql, *, bcrypt_rounds: int = 12,
                 pasarela: Pasarela | None = None, etiqueta: str = "directo",
                 precios: ServicioPrecios | None = None):
        self.catalogo = catalogo
        self.sql = sql
        self.precios = precios or ServicioPrecios(catalogo)
        self.modo = etiqueta
        self._rounds = bcrypt_rounds
        self.pasarela: Pasarela = pasarela or PasarelaSimulada()
        self._usuario: Usuario | None = None
        self._arbol_cache: tuple[float, ArbolCategorias] | None = None
        self._lock = threading.Lock()

    # =================================================================== sesión
    @property
    def sesion(self) -> Sesion | None:
        return Sesion(self._usuario) if self._usuario else None

    def _requerir_sesion(self) -> Usuario:
        if not self._usuario:
            raise ErrorAutenticacion("Inicia sesión para continuar.")
        return self._usuario

    def _requerir_rol(self, *roles: str) -> Usuario:
        u = self._requerir_sesion()
        if u.role not in roles:
            raise ErrorPermiso("Tu rol no tiene permiso para esta acción.")
        return u

    def login(self, email: str, password: str) -> Sesion:
        email = (email or "").strip().lower()
        if not email or not password:
            raise ErrorValidacion("Escribe tu correo y tu contraseña.")
        encontrado = self.sql.usuario_con_hash_por_correo(email)
        pw = password.encode("utf-8")
        if len(pw) > 72:
            pw = b""  # bcrypt no admite más de 72 bytes: nunca coincidirá
        hash_guardado = encontrado[1].encode() if encontrado else _HASH_FALSO
        coincide = bool(pw) and bcrypt.checkpw(pw, hash_guardado)
        if not encontrado or not coincide:
            raise ErrorAutenticacion("Correo o contraseña incorrectos.")
        usuario = encontrado[0]
        if usuario.status != "ACTIVE":
            raise ErrorAutenticacion("Tu cuenta está suspendida. Contacta al administrador.")
        self._usuario = usuario
        return Sesion(usuario)

    def registrar(self, datos: DatosRegistro) -> Sesion:
        email = (datos.email or "").strip().lower()
        if not _RE_CORREO.match(email):
            raise ErrorValidacion("Escribe un correo válido.")
        if datos.role not in ("BUYER", "SELLER"):
            raise ErrorValidacion("Solo puedes registrarte como comprador o vendedor.")
        pw = datos.password or ""
        if len(pw) < 8 or not re.search(r"[A-Za-z]", pw) or not re.search(r"\d", pw):
            raise ErrorValidacion("La contraseña debe tener al menos 8 caracteres, con letras y números.")
        if len(pw.encode("utf-8")) > 72:
            raise ErrorValidacion("La contraseña es demasiado larga (máximo 72 bytes).")
        name, last_name = (datos.name or "").strip(), (datos.last_name or "").strip()
        if not name or not last_name:
            raise ErrorValidacion("Escribe tu nombre y apellido.")
        phone = (datos.phone or "").strip() or None
        if phone and len(phone) > 30:
            raise ErrorValidacion("El teléfono es demasiado largo.")
        hash_pw = bcrypt.hashpw(pw.encode("utf-8"), bcrypt.gensalt(self._rounds)).decode()
        usuario = self.sql.crear_usuario(email=email, password_hash=hash_pw, role=datos.role,
                                         name=name, last_name=last_name, phone=phone)
        self._usuario = usuario
        return Sesion(usuario)

    def logout(self) -> None:
        self._usuario = None

    def usar_usuario(self, usuario: Usuario | None) -> None:
        """La capa web reconstruye la sesión en CADA petición a partir de la cookie firmada:
        así dos usuarios (o dos perfiles en el mismo navegador) nunca comparten estado."""
        self._usuario = usuario

    # =================================================================== categorías
    def _arbol(self, forzar: bool = False) -> ArbolCategorias:
        with self._lock:
            ahora = time.monotonic()
            if forzar or self._arbol_cache is None or ahora - self._arbol_cache[0] > 60:
                self._arbol_cache = (ahora, ArbolCategorias(self.catalogo.listar_categorias()))
            return self._arbol_cache[1]

    def listar_categorias(self) -> list[Categoria]:
        return list(self._arbol().por_id.values())

    def guardar_categoria(self, categoria: Categoria, *, crear: bool) -> Categoria:
        self._requerir_rol("ADMIN")
        name = (categoria.name or "").strip()
        if not 2 <= len(name) <= 80:
            raise ErrorValidacion("El nombre de la categoría debe tener entre 2 y 80 caracteres.")
        slug = slugify(categoria.slug or name)
        if not slug:
            raise ErrorValidacion("El slug no es válido.")
        if categoria.status not in ("ACTIVE", "INACTIVE"):
            raise ErrorValidacion("Estatus no válido.")
        arbol = self._arbol(forzar=True)
        padre = categoria.parent_category_id or None
        if padre and padre not in arbol.por_id:
            raise ErrorValidacion("La categoría padre no existe.")
        id_cat = categoria.category_id or nuevo_id()
        if not crear:
            if id_cat not in arbol.por_id:
                raise ErrorNoEncontrado("La categoría no existe.")
            if padre and padre in arbol.descendientes(id_cat):
                raise ErrorValidacion("Una categoría no puede colgar de sí misma ni de sus subcategorías.")
        resultado = self.catalogo.guardar_categoria(
            Categoria(id_cat, name, slug, padre, categoria.status), crear=crear)
        self._arbol(forzar=True)
        return resultado

    # =================================================================== catálogo
    def listar_productos(self, filtro: FiltroProductos | None = None, cursor: str | None = None,
                         limite: int = 24) -> Pagina[ProductoResumen]:
        f = filtro or FiltroProductos()
        ids_categoria = self._arbol().descendientes(f.category_id) if f.category_id else None
        return self.catalogo.listar_productos(
            ids_categoria=ids_categoria, q=normalizar(f.q) or None, en_cualquier_parte=f.en_cualquier_parte,
            solo_activos=True, cursor=cursor, limite=min(max(limite, 1), 100))

    def obtener_producto(self, product_id: str) -> Producto:
        u = self._usuario   # el catálogo es público: se puede ver sin iniciar sesión
        p = self.catalogo.obtener_producto(product_id)
        if not p:
            raise ErrorNoEncontrado("El producto no existe o ya no está disponible.")
        es_dueno = u is not None and (u.role == "ADMIN" or u.user_id == p.seller_id)
        if not es_dueno:
            if p.status != "ACTIVE":
                raise ErrorNoEncontrado("El producto no existe o ya no está disponible.")
            p.variantes = [v for v in p.variantes if v.status == "ACTIVE"]
        p.category_path = [c.name for c in self._arbol().ruta(p.category_id)]
        vendedor = self.sql.usuario_por_id(p.seller_id)
        p.seller_name = nombre_publico(vendedor) if vendedor else None
        return p

    def listar_resenas(self, product_id: str, cursor: str | None = None, limite: int = 10) -> Pagina[Resena]:
        return self.catalogo.listar_resenas(product_id, cursor=cursor, limite=min(max(limite, 1), 50))

    def elegibilidad_resena(self, product_id: str) -> Elegibilidad:
        u = self._requerir_sesion()
        if u.role == "ADMIN":
            return Elegibilidad(False, "Los administradores no escriben reseñas.")
        p = self.catalogo.obtener_productos([product_id]).get(product_id)
        if not p:
            raise ErrorNoEncontrado("El producto no existe.")
        if p.seller_id == u.user_id:
            return Elegibilidad(False, "No puedes reseñar tu propio producto.")
        if self.catalogo.obtener_resena(product_id, u.user_id):
            return Elegibilidad(False, "Ya reseñaste este producto.")
        ids_variante = [v.variant_id for v in self.catalogo.variantes_de_producto(product_id)]
        if not self.sql.comprador_recibio_variantes(u.user_id, ids_variante):
            return Elegibilidad(False, "Solo puedes reseñar productos de pedidos que ya recibiste (ENTREGADO).")
        return Elegibilidad(True)

    def crear_resena(self, product_id: str, rating: int, comment: str) -> Resena:
        u = self._requerir_sesion()
        if not 1 <= int(rating) <= 5:
            raise ErrorValidacion("La calificación debe ser de 1 a 5 estrellas.")
        comment = (comment or "").strip()
        if len(comment) > 1000:
            raise ErrorValidacion("El comentario no puede pasar de 1,000 caracteres.")
        elegible = self.elegibilidad_resena(product_id)
        if not elegible.puede:
            raise ErrorPermiso(elegible.motivo)
        return self.catalogo.crear_resena(Resena(
            review_id=nuevo_id(), product_id=product_id, user_id=u.user_id,
            rating=int(rating), comment=comment, user_name=nombre_publico(u)))

    # =================================================================== carrito
    def _requerir_comprador(self) -> Usuario:
        return self._requerir_rol("BUYER", "SELLER")

    def _armar_carrito(self, cart_id: int) -> Carrito:
        filas = self.sql.lineas_carrito(cart_id)
        variantes = self.catalogo.obtener_variantes([f["variant_id"] for f in filas])
        productos = self.catalogo.obtener_productos({v.product_id for v in variantes.values()})
        lineas = []
        for f in filas:
            v = variantes.get(f["variant_id"])
            p = productos.get(v.product_id) if v else None
            linea = LineaCarrito(cart_item_id=int(f["cart_item_id"]), variant_id=f["variant_id"],
                                 quantity=int(f["quantity"]))
            if v and p:
                linea.product_id, linea.title, linea.sku = p.product_id, p.title, v.sku
                linea.attributes, linea.unit_price = v.attributes, v.price
                linea.stock_disponible = v.stock_quantity
                linea.disponible = v.status == "ACTIVE" and p.status == "ACTIVE" and v.stock_quantity > 0
            lineas.append(linea)
        return Carrito(cart_id=cart_id, lineas=lineas)

    def obtener_carrito(self) -> Carrito:
        u = self._requerir_comprador()
        return self._armar_carrito(self.sql.carrito_activo(u.user_id, crear=True))  # type: ignore[arg-type]

    def agregar_al_carrito(self, variant_id: str, quantity: int) -> Carrito:
        u = self._requerir_comprador()
        if not 1 <= int(quantity) <= 99:
            raise ErrorValidacion("La cantidad debe estar entre 1 y 99.")
        v = self.catalogo.obtener_variantes([variant_id]).get(variant_id)
        p = self.catalogo.obtener_productos([v.product_id]).get(v.product_id) if v else None
        if not v or not p or v.status != "ACTIVE" or p.status != "ACTIVE":
            raise ErrorNoEncontrado("Esta presentación ya no está disponible.")
        if p.seller_id == u.user_id:
            raise ErrorValidacion("No puedes comprar tus propios productos.")
        cart_id = self.sql.carrito_activo(u.user_id, crear=True)
        ya_tiene = self.sql.cantidad_en_carrito(cart_id, variant_id)  # type: ignore[arg-type]
        if ya_tiene + int(quantity) > v.stock_quantity:
            raise ErrorStock(f"Solo hay {v.stock_quantity} disponibles (ya tienes {ya_tiene} en tu carrito).")
        self.sql.agregar_linea(cart_id, variant_id, int(quantity))  # type: ignore[arg-type]
        return self._armar_carrito(cart_id)  # type: ignore[arg-type]

    def cambiar_cantidad(self, cart_item_id: int, quantity: int) -> Carrito:
        u = self._requerir_comprador()
        cart_id = self.sql.carrito_activo(u.user_id, crear=True)
        if int(quantity) <= 0:
            return self.quitar_del_carrito(cart_item_id)
        if int(quantity) > 99:
            raise ErrorValidacion("La cantidad máxima por producto es 99.")
        fila = next((f for f in self.sql.lineas_carrito(cart_id) if f["cart_item_id"] == cart_item_id), None)  # type: ignore[arg-type]
        if not fila:
            raise ErrorNoEncontrado("Esa línea ya no está en tu carrito.")
        v = self.catalogo.obtener_variantes([fila["variant_id"]]).get(fila["variant_id"])
        if not v or v.status != "ACTIVE":
            raise ErrorNoEncontrado("Esta presentación ya no está disponible.")
        if int(quantity) > v.stock_quantity:
            raise ErrorStock(f"Solo hay {v.stock_quantity} disponibles.")
        self.sql.fijar_cantidad(cart_id, cart_item_id, int(quantity))  # type: ignore[arg-type]
        return self._armar_carrito(cart_id)  # type: ignore[arg-type]

    def quitar_del_carrito(self, cart_item_id: int) -> Carrito:
        u = self._requerir_comprador()
        cart_id = self.sql.carrito_activo(u.user_id, crear=True)
        self.sql.quitar_linea(cart_id, cart_item_id)  # type: ignore[arg-type]
        return self._armar_carrito(cart_id)  # type: ignore[arg-type]

    # =================================================================== checkout (saga)
    def checkout(self, shipping_address: str, payment_method: str) -> Pedido:
        u = self._requerir_comprador()
        direccion = (shipping_address or "").strip()
        if len(direccion) < 10:
            raise ErrorValidacion("Escribe una dirección de envío completa (calle, número, colonia, ciudad, C.P.).")
        if len(direccion) > 500:
            raise ErrorValidacion("La dirección es demasiado larga.")
        if payment_method not in METODOS_PAGO:
            raise ErrorValidacion("Elige un método de pago válido.")

        cart_id = self.sql.carrito_activo(u.user_id, crear=False)
        filas = self.sql.lineas_carrito(cart_id) if cart_id else []
        if not filas:
            raise ErrorValidacion("Tu carrito está vacío.")

        # 1) Validar contra el catálogo (precio y existencias actuales)
        variantes = self.catalogo.obtener_variantes([f["variant_id"] for f in filas])
        productos = self.catalogo.obtener_productos({v.product_id for v in variantes.values()})
        problemas: list[str] = []
        congeladas: list[dict] = []
        for f in filas:
            v = variantes.get(f["variant_id"])
            p = productos.get(v.product_id) if v else None
            if not v or not p or v.status != "ACTIVE" or p.status != "ACTIVE":
                problemas.append(f"Un producto de tu carrito ya no está disponible ({p.title if p else f['variant_id'][:8]}).")
                continue
            if p.seller_id == u.user_id:
                problemas.append(f"«{p.title}» es tuyo: no puedes comprarlo.")
                continue
            if v.stock_quantity < f["quantity"]:
                problemas.append(f"«{p.title}» ({v.sku}): solo quedan {v.stock_quantity}, pediste {f['quantity']}.")
                continue
            congeladas.append({"variant_id": v.variant_id, "seller_id": p.seller_id,
                               "unit_price": v.price, "quantity": int(f["quantity"])})
        if problemas:
            raise ErrorStock("Revisa tu carrito antes de pagar.", detalles=problemas)

        # 2) Reservar existencias (atómico en DynamoDB: todo o nada)
        items = [(c["variant_id"], c["quantity"]) for c in congeladas]
        try:
            self.catalogo.reservar_stock(items)
        except ErrorStock as exc:
            nombres = self._nombres_variantes(exc.ids_afectados)
            raise ErrorStock("Alguien se llevó las últimas piezas mientras comprabas.",
                             detalles=[f"Sin existencias suficientes: {n}" for n in nombres],
                             ids_afectados=exc.ids_afectados) from exc

        # 3) Crear pedido + líneas y convertir el carrito (transacción en MySQL B)
        try:
            pedido = self.sql.crear_pedido(u.user_id, direccion, congeladas, cart_id)  # type: ignore[arg-type]
        except Exception:
            self._liberar_seguro(items, "crear_pedido falló")
            raise

        # 4) Cobrar y registrar el pago (MySQL A)
        try:
            resultado = self.pasarela.cobrar(pedido.order_id, pedido.total_amount, payment_method)
            self.sql.registrar_pago(order_id=pedido.order_id, payment_method=payment_method,
                                    status=resultado.status, amount=pedido.total_amount,
                                    referencia=resultado.referencia)
            if resultado.status != "APPROVED":
                self._cancelar(pedido.order_id, ("PENDING",))
                raise ErrorPago("El pago fue rechazado. No se te cobró nada; tu stock fue liberado.")
            self.sql.cambiar_estatus(pedido.order_id, ("PENDING",), "PAID")
        except ErrorMarketplace:
            raise
        except Exception:
            log.exception("Fallo al registrar el pago del pedido %s: se cancela", pedido.order_id)
            try:
                self._cancelar(pedido.order_id, ("PENDING", "PAID"))
            except Exception:  # noqa: BLE001
                log.exception("¡Compensación incompleta del pedido %s! Requiere revisión manual", pedido.order_id)
            raise
        return self.obtener_pedido(pedido.order_id)

    def _nombres_variantes(self, ids: list[str]) -> list[str]:
        variantes = self.catalogo.obtener_variantes(ids)
        productos = self.catalogo.obtener_productos({v.product_id for v in variantes.values()})
        return [f"{productos[v.product_id].title} ({v.sku})" if v.product_id in productos else v.sku
                for v in variantes.values()] or ids

    def _liberar_seguro(self, items: list[tuple[str, int]], motivo: str) -> None:
        try:
            self.catalogo.liberar_stock(items)
        except Exception:  # noqa: BLE001
            log.exception("STOCK HUÉRFANO (%s): no se pudo devolver %s", motivo, items)

    def _cancelar(self, order_id: int, desde: tuple[str, ...]) -> None:
        """Cancela, reembolsa y devuelve existencias UNA sola vez (UPDATE condicional)."""
        if not self.sql.cambiar_estatus(order_id, desde, "CANCELLED"):
            raise ErrorConflicto("El pedido ya cambió de estado. Actualiza la pantalla.")
        self.sql.reembolsar_pagos(order_id)
        lineas = self.sql.lineas_de_pedido(order_id)
        self._liberar_seguro([(l.variant_id, l.quantity) for l in lineas], f"cancelar pedido {order_id}")

    # =================================================================== pedidos
    def _enriquecer(self, lineas: list) -> None:
        """Añade título/SKU/atributos (DynamoDB) a líneas leídas de MySQL."""
        if not lineas:
            return
        variantes = self.catalogo.obtener_variantes({l.variant_id for l in lineas})
        productos = self.catalogo.obtener_productos({v.product_id for v in variantes.values()})
        for l in lineas:
            v = variantes.get(l.variant_id)
            if not v:
                continue
            l.sku, l.attributes = v.sku, v.attributes
            if hasattr(l, "product_id"):
                l.product_id = v.product_id
            if v.product_id in productos:
                l.title = productos[v.product_id].title

    def _con_nombres_comprador(self, pedidos: list[Pedido]) -> None:
        nombres = self.sql.usuarios_por_ids({p.buyer_id for p in pedidos})
        for p in pedidos:
            u = nombres.get(p.buyer_id)
            p.buyer_name = u.full_name if u else None

    def listar_mis_pedidos(self, cursor: str | None = None, limite: int = 20) -> Pagina[Pedido]:
        u = self._requerir_comprador()
        return self.sql.listar_pedidos(buyer_id=u.user_id, status=None, cursor=cursor,
                                       limite=min(max(limite, 1), 100))

    def listar_pedidos_admin(self, status: str | None = None, cursor: str | None = None,
                             limite: int = 30) -> Pagina[Pedido]:
        self._requerir_rol("ADMIN")
        pagina = self.sql.listar_pedidos(buyer_id=None, status=status or None, cursor=cursor,
                                         limite=min(max(limite, 1), 100))
        self._con_nombres_comprador(pagina.items)
        return pagina

    def obtener_pedido(self, order_id: int) -> Pedido:
        u = self._requerir_sesion()
        p = self.sql.pedido_por_id(order_id)
        if not p:
            raise ErrorNoEncontrado("El pedido no existe.")
        es_admin, es_dueno = u.role == "ADMIN", p.buyer_id == u.user_id
        es_vendedor = u.role == "SELLER" and any(l.seller_id == u.user_id for l in p.lineas)
        if not (es_admin or es_dueno or es_vendedor):
            raise ErrorNoEncontrado("El pedido no existe.")  # no revelamos que existe
        if not (es_admin or es_dueno):
            p.lineas = [l for l in p.lineas if l.seller_id == u.user_id]  # el vendedor solo ve lo suyo
        self._enriquecer(p.lineas)
        if es_admin or es_dueno:
            p.pagos = self.sql.pagos_de_pedido(order_id)
        if not es_dueno:
            self._con_nombres_comprador([p])
        return p

    def cambiar_estatus_pedido(self, order_id: int, nuevo_estatus: str) -> Pedido:
        u = self._requerir_sesion()
        p = self.sql.pedido_por_id(order_id, con_lineas=False)
        if not p:
            raise ErrorNoEncontrado("El pedido no existe.")
        actual = p.status
        if nuevo_estatus not in TRANSICIONES_PEDIDO.get(actual, ()):
            raise ErrorConflicto(f"Un pedido {actual} no puede pasar a {nuevo_estatus}.")
        par = (actual, nuevo_estatus)
        if u.role == "ADMIN":
            permitido = True
        elif p.buyer_id == u.user_id:
            permitido = par in {("PENDING", "CANCELLED"), ("PAID", "CANCELLED"), ("SHIPPED", "DELIVERED")}
        elif u.role == "SELLER" and par == ("PAID", "SHIPPED"):
            vendedores = self.sql.vendedores_de_pedido(order_id)
            if vendedores == {u.user_id}:
                permitido = True
            elif u.user_id in vendedores:
                # el esquema guarda UN estatus por pedido (no por línea): con varios vendedores lo decide el administrador
                raise ErrorPermiso("Este pedido incluye productos de otros vendedores, así que solo el administrador "
                                   "puede marcarlo como enviado.")
            else:
                permitido = False
        else:
            permitido = False
        if not permitido:
            raise ErrorPermiso("No tienes permiso para hacer este cambio de estatus.")

        if nuevo_estatus == "CANCELLED":
            self._cancelar(order_id, (actual,))
        else:
            if not self.sql.cambiar_estatus(order_id, (actual,), nuevo_estatus):
                raise ErrorConflicto("El pedido cambió de estado mientras lo editabas. Actualiza la pantalla.")
            if par == ("PENDING", "PAID"):  # un pedido PAGADO siempre debe tener un pago aprobado
                self.sql.registrar_pago(order_id=order_id, payment_method="TRANSFER", status="APPROVED",
                                        amount=p.total_amount, referencia=f"MANUAL-ADMIN-{u.user_id}")
        return self.obtener_pedido(order_id)

    def listar_pagos(self, cursor: str | None = None, limite: int = 30) -> Pagina[Pago]:
        self._requerir_rol("ADMIN")
        return self.sql.listar_pagos(cursor=cursor, limite=min(max(limite, 1), 100))

    # =================================================================== vendedor
    def listar_mis_productos(self, cursor: str | None = None, limite: int = 30) -> Pagina[ProductoResumen]:
        u = self._requerir_rol("SELLER")
        return self.catalogo.listar_productos(seller_id=u.user_id, solo_activos=False, cursor=cursor,
                                              limite=min(max(limite, 1), 100))

    def listar_mis_ventas(self, cursor: str | None = None, limite: int = 30) -> Pagina[LineaVenta]:
        u = self._requerir_rol("SELLER")
        pagina = self.sql.listar_ventas(u.user_id, cursor=cursor, limite=min(max(limite, 1), 100))
        self._enriquecer(pagina.items)
        return pagina

    def _validar_producto(self, d: DatosProducto, *, nuevo: bool) -> None:
        if not 3 <= len((d.title or "").strip()) <= 150:
            raise ErrorValidacion("El título debe tener entre 3 y 150 caracteres.")
        if len(d.description or "") > 4000:
            raise ErrorValidacion("La descripción no puede pasar de 4,000 caracteres.")
        if len(d.brand or "") > 80:
            raise ErrorValidacion("La marca no puede pasar de 80 caracteres.")
        if d.status not in ("ACTIVE", "INACTIVE"):
            raise ErrorValidacion("Estatus no válido.")
        cat = self._arbol(forzar=True).por_id.get(d.category_id)
        if not cat or cat.status != "ACTIVE":
            raise ErrorValidacion("Elige una categoría válida.")
        if nuevo and not d.variantes:
            raise ErrorValidacion("Agrega al menos una variante (precio y existencias).")
        vistos: set[str] = set()
        for v in d.variantes:
            if v.variant_id is None:
                sku = (v.sku or "").strip().upper()
                if not _RE_SKU.match(sku):
                    raise ErrorValidacion(f"SKU «{v.sku}» no válido: usa letras, números, punto, guion (2-40 caracteres).")
                if sku in vistos:
                    raise ErrorValidacion(f"El SKU «{sku}» está repetido en este producto.")
                vistos.add(sku)
            price = dinero(v.price)
            if not Decimal("0.01") <= price <= MAX_PRECIO:
                raise ErrorValidacion(f"El precio de «{v.sku}» debe estar entre $0.01 y $10,000,000.")
            if not 0 <= int(v.stock_quantity) <= 1_000_000:
                raise ErrorValidacion(f"Las existencias de «{v.sku}» no son válidas.")
            if v.status not in ("ACTIVE", "INACTIVE"):
                raise ErrorValidacion("Estatus de variante no válido.")
            for k, val in v.attributes.items():
                if not k.strip() or not str(val).strip() or len(k) > 40 or len(str(val)) > 80:
                    raise ErrorValidacion(f"Atributos no válidos en «{v.sku}» (ej.: Talla=M, Color=Azul).")
        if d.image_url and not _RE_URL.match(d.image_url.strip()):
            raise ErrorValidacion("La URL de la imagen debe empezar con http:// o https:// (por ejemplo, un objeto de S3).")
        if len(d.specifications) > 20:
            raise ErrorValidacion("La ficha técnica admite máximo 20 especificaciones.")
        for k, val in d.specifications.items():
            if not k.strip() or not str(val).strip() or len(k) > 40 or len(str(val)) > 120:
                raise ErrorValidacion("Especificaciones no válidas (ej.: Garantía=12 meses).")

    def guardar_producto(self, datos: DatosProducto, product_id: str | None = None) -> Producto:
        u = self._requerir_rol("SELLER", "ADMIN")
        self._validar_producto(datos, nuevo=product_id is None)
        campos = {"title": datos.title.strip(), "description": (datos.description or "").strip(),
                  "brand": (datos.brand or "").strip(), "category_id": datos.category_id,
                  "status": datos.status, "image_url": (datos.image_url or "").strip(),
                  "specifications": {k.strip(): str(x).strip() for k, x in datos.specifications.items()}}
        if product_id is None:
            if u.role == "ADMIN":
                # el administrador da de alta a nombre de un vendedor existente
                vendedor = self.sql.usuario_por_id(int(datos.seller_id or 0))
                if not vendedor or vendedor.role != "SELLER":
                    raise ErrorValidacion("Elige el vendedor al que pertenece el producto.")
                seller_id = vendedor.user_id
            else:
                seller_id = u.user_id
            nuevo_prod = nuevo_id()
            self.catalogo.crear_producto(product_id=nuevo_prod, seller_id=seller_id, **campos)
            try:
                for v in datos.variantes:
                    self.catalogo.crear_variante(
                        variant_id=nuevo_id(), product_id=nuevo_prod, sku=v.sku.strip().upper(),
                        price=dinero(v.price), stock_quantity=int(v.stock_quantity),
                        attributes={k.strip(): str(x).strip() for k, x in v.attributes.items()}, status=v.status)
            except Exception:
                self.catalogo.eliminar_producto_fisico(nuevo_prod)  # compensación: no dejar huérfanos
                raise
            return self.obtener_producto(nuevo_prod)

        actual = self.catalogo.obtener_producto(product_id)
        if not actual:
            raise ErrorNoEncontrado("El producto no existe.")
        if u.role != "ADMIN" and actual.seller_id != u.user_id:
            raise ErrorPermiso("Este producto no es tuyo.")
        existentes = {v.variant_id for v in actual.variantes}
        for v in datos.variantes:
            if v.variant_id and v.variant_id not in existentes:
                raise ErrorNoEncontrado("Una de las variantes no pertenece a este producto.")
        self.catalogo.actualizar_producto(product_id, campos)
        for v in datos.variantes:
            attributes = {k.strip(): str(x).strip() for k, x in v.attributes.items()}
            if v.variant_id:
                anterior = next(x for x in actual.variantes if x.variant_id == v.variant_id)
                if dinero(v.price) != dinero(anterior.price):
                    self.precios.actualizar(v.variant_id, dinero(v.price))   # Lambda mkt-actualizar-precio
                self.catalogo.actualizar_variante(v.variant_id, stock_quantity=int(v.stock_quantity),
                                                  attributes=attributes, status=v.status)
            else:
                self.catalogo.crear_variante(variant_id=nuevo_id(), product_id=product_id,
                                             sku=v.sku.strip().upper(), price=dinero(v.price),
                                             stock_quantity=int(v.stock_quantity), attributes=attributes,
                                             status=v.status)
        return self.obtener_producto(product_id)

    def _producto_propio(self, product_id: str) -> Producto:
        u = self._requerir_rol("SELLER", "ADMIN")
        p = self.catalogo.obtener_producto(product_id)
        if not p:
            raise ErrorNoEncontrado("El producto no existe.")
        if u.role != "ADMIN" and p.seller_id != u.user_id:
            raise ErrorPermiso("Este producto no es tuyo.")
        return p

    def actualizar_precio(self, variant_id: str, price) -> Producto:
        """Cambio rápido de precio de UNA variante (se ejecuta en la Lambda mkt-update-price)."""
        v = self.catalogo.obtener_variantes([variant_id]).get(variant_id)
        if not v:
            raise ErrorNoEncontrado("La variante no existe.")
        self._producto_propio(v.product_id)
        try:
            nuevo = dinero(price)
        except Exception as exc:  # noqa: BLE001
            raise ErrorValidacion("Escribe un precio válido.") from exc
        if not Decimal("0.01") <= nuevo <= MAX_PRECIO:
            raise ErrorValidacion("El precio debe estar entre $0.01 y $10,000,000.")
        self.precios.actualizar(variant_id, nuevo)
        return self.obtener_producto(v.product_id)

    def cambiar_estatus_producto(self, product_id: str, status: str) -> Producto:
        """Baja lógica (INACTIVO: deja de verse en la tienda) o reactivación (ACTIVO)."""
        if status not in ("ACTIVE", "INACTIVE"):
            raise ErrorValidacion("Estatus no válido.")
        self._producto_propio(product_id)
        self.catalogo.actualizar_producto(product_id, {"status": status})
        return self.obtener_producto(product_id)

    def eliminar_producto(self, product_id: str) -> None:
        """Baja física: borra el producto, sus variantes, candados de SKU y reseñas de DynamoDB.
        Los pedidos históricos (MySQL) conservan precio y cantidad; solo mostrarán
        «(producto no disponible)» en el título."""
        self._producto_propio(product_id)
        self.catalogo.eliminar_producto_fisico(product_id)

    # =================================================================== administración
    def listar_productos_admin(self, filtro: FiltroProductos | None = None, cursor: str | None = None,
                               limite: int = 30) -> Pagina[ProductoResumen]:
        """Como la tienda, pero incluye productos dados de baja (INACTIVO)."""
        self._requerir_rol("ADMIN")
        f = filtro or FiltroProductos()
        ids_categoria = self._arbol().descendientes(f.category_id) if f.category_id else None
        return self.catalogo.listar_productos(
            ids_categoria=ids_categoria, q=normalizar(f.q) or None, en_cualquier_parte=f.en_cualquier_parte,
            solo_activos=False, cursor=cursor, limite=min(max(limite, 1), 100))

    def listar_vendedores(self) -> list[Usuario]:
        self._requerir_rol("ADMIN")
        return self.sql.listar_usuarios(role="SELLER", status="ACTIVE", q=None, cursor=None, limite=100).items

    def listar_usuarios(self, role: str | None = None, status: str | None = None, q: str | None = None,
                        cursor: str | None = None, limite: int = 30) -> Pagina[Usuario]:
        self._requerir_rol("ADMIN")
        return self.sql.listar_usuarios(role=role or None, status=status or None, q=(q or "").strip() or None,
                                        cursor=cursor, limite=min(max(limite, 1), 100))

    def actualizar_usuario(self, user_id: int, role: str | None = None, status: str | None = None) -> Usuario:
        admin = self._requerir_rol("ADMIN")
        if role and role not in ROLES:
            raise ErrorValidacion("Rol no válido.")
        if status and status not in ("ACTIVE", "SUSPENDED"):
            raise ErrorValidacion("Estatus no válido.")
        if user_id == admin.user_id and ((role and role != "ADMIN") or (status and status != "ACTIVE")):
            raise ErrorValidacion("No puedes quitarte tu propio acceso de administrador.")
        return self.sql.actualizar_usuario(user_id, role=role, status=status)

    def estadisticas(self, total_productos: int | None = None) -> Estadisticas:
        self._requerir_rol("ADMIN")
        roles, pagos, ingresos = self.sql.resumen_administrativo()   # sp_resumen_administrativo
        return Estadisticas(
            usuarios_por_rol=roles, pedidos_por_estatus=self.sql.contar_pedidos_por_estatus(),
            ingresos_aprobados=ingresos, pagos_por_estatus=pagos,
            productos_aprox=total_productos if total_productos is not None else self.catalogo.contar_productos_aprox())

    # =================================================================== diagnóstico
    def estado_conexiones(self) -> list[EstadoConexion]:
        return self.catalogo.salud() + self.sql.salud()
