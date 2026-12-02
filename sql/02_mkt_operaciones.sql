-- =====================================================================================
--  BASE B · mkt_operaciones  (Amazon RDS for MySQL 8.0)
--  Tablas: carritos, detalle_carrito, pedidos, detalle_pedido
--  Stored procedures: sp_agregar_al_carrito, sp_crear_pedido, sp_cambiar_estatus_pedido
--
--  Llaves foráneas FÍSICAS (dentro de esta base):
--    detalle_carrito.id_carrito → carritos.id_carrito   (ON DELETE CASCADE)
--    detalle_pedido.id_pedido   → pedidos.id_pedido     (ON DELETE CASCADE)
--  Llaves foráneas LÓGICAS (otra base / DynamoDB, las valida la aplicación):
--    carritos.id_usuario, pedidos.id_comprador, detalle_pedido.id_vendedor → mkt_usuarios.usuarios
--    detalle_carrito.id_variante, detalle_pedido.id_variante          → DynamoDB variantes_producto
--
--  Requiere MySQL 8.0.16+ (CHECK) y JSON_TABLE (8.0.4+). Idempotente.
-- =====================================================================================

CREATE DATABASE IF NOT EXISTS `mkt_operaciones` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
USE `mkt_operaciones`;

-- -------------------------------------------------------------------- 5. carritos
CREATE TABLE IF NOT EXISTS carritos (
    id_carrito          BIGINT      NOT NULL AUTO_INCREMENT,
    id_usuario          BIGINT      NOT NULL,
    estatus             VARCHAR(20) NOT NULL DEFAULT 'ACTIVO',
    fecha_creacion      DATETIME    NOT NULL DEFAULT CURRENT_TIMESTAMP,
    fecha_actualizacion DATETIME    NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT pk_carritos         PRIMARY KEY (id_carrito),
    CONSTRAINT ck_carritos_estatus CHECK (estatus IN ('ACTIVO','CONVERTIDO','ABANDONADO')),
    INDEX ix_carritos_usuario_estatus (id_usuario, estatus)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- -------------------------------------------------------------------- 6. detalle_carrito
CREATE TABLE IF NOT EXISTS detalle_carrito (
    id_detalle_carrito BIGINT      NOT NULL AUTO_INCREMENT,
    id_carrito         BIGINT      NOT NULL,
    id_variante        VARCHAR(36) NOT NULL,
    cantidad           INT         NOT NULL,
    CONSTRAINT pk_detalle_carrito          PRIMARY KEY (id_detalle_carrito),
    CONSTRAINT uq_detalle_carrito_variante UNIQUE (id_carrito, id_variante),
    CONSTRAINT ck_detalle_carrito_cantidad CHECK (cantidad > 0),
    CONSTRAINT fk_detalle_carrito_id_carrito_carritos
        FOREIGN KEY (id_carrito) REFERENCES carritos (id_carrito) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- -------------------------------------------------------------------- 7. pedidos
CREATE TABLE IF NOT EXISTS pedidos (
    id_pedido       BIGINT        NOT NULL AUTO_INCREMENT,
    id_comprador    BIGINT        NOT NULL,
    estatus         VARCHAR(20)   NOT NULL DEFAULT 'PENDIENTE',
    monto_total     DECIMAL(12,2) NOT NULL,
    direccion_envio VARCHAR(500)  NOT NULL,
    fecha_pedido    DATETIME      NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT pk_pedidos             PRIMARY KEY (id_pedido),
    CONSTRAINT ck_pedidos_estatus     CHECK (estatus IN ('PENDIENTE','PAGADO','ENVIADO','ENTREGADO','CANCELADO')),
    CONSTRAINT ck_pedidos_monto_total CHECK (monto_total >= 0),
    INDEX ix_pedidos_comprador_id (id_comprador, id_pedido),
    INDEX ix_pedidos_estatus_id   (estatus, id_pedido)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- -------------------------------------------------------------------- 8. detalle_pedido
CREATE TABLE IF NOT EXISTS detalle_pedido (
    id_detalle_pedido BIGINT        NOT NULL AUTO_INCREMENT,
    id_pedido         BIGINT        NOT NULL,
    id_variante       VARCHAR(36)   NOT NULL,
    id_vendedor       BIGINT        NOT NULL,
    precio_unitario   DECIMAL(12,2) NOT NULL,      -- precio CONGELADO al momento de comprar
    cantidad          INT           NOT NULL,
    subtotal          DECIMAL(12,2) NOT NULL,
    CONSTRAINT pk_detalle_pedido          PRIMARY KEY (id_detalle_pedido),
    CONSTRAINT ck_detalle_pedido_cantidad CHECK (cantidad > 0),
    CONSTRAINT fk_detalle_pedido_id_pedido_pedidos
        FOREIGN KEY (id_pedido) REFERENCES pedidos (id_pedido) ON DELETE CASCADE,
    INDEX ix_detalle_pedido_pedido      (id_pedido),
    INDEX ix_detalle_pedido_variante    (id_variante),
    INDEX ix_detalle_pedido_vendedor_id (id_vendedor, id_detalle_pedido)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;


-- =====================================================================================
--  STORED PROCEDURES
-- =====================================================================================
DELIMITER $$

-- SP 4 ─ Agrega una variante al carrito (o suma la cantidad si ya estaba).
--        Limita el carrito a p_max_lineas productos distintos.
DROP PROCEDURE IF EXISTS sp_agregar_al_carrito $$
CREATE PROCEDURE sp_agregar_al_carrito(
    IN p_id_carrito  BIGINT,
    IN p_id_variante VARCHAR(36),
    IN p_cantidad    INT,
    IN p_max_lineas  INT
)
BEGIN
    DECLARE v_id_detalle BIGINT DEFAULT NULL;
    DECLARE v_lineas INT DEFAULT 0;
    DECLARE EXIT HANDLER FOR SQLEXCEPTION
    BEGIN
        ROLLBACK;
        RESIGNAL;
    END;

    IF p_cantidad IS NULL OR p_cantidad <= 0 THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'CANTIDAD_INVALIDA';
    END IF;

    START TRANSACTION;
        SELECT id_detalle_carrito INTO v_id_detalle
          FROM detalle_carrito
         WHERE id_carrito = p_id_carrito AND id_variante = p_id_variante
         FOR UPDATE;

        IF v_id_detalle IS NOT NULL THEN
            UPDATE detalle_carrito SET cantidad = cantidad + p_cantidad
             WHERE id_detalle_carrito = v_id_detalle;
        ELSE
            SELECT COUNT(*) INTO v_lineas FROM detalle_carrito WHERE id_carrito = p_id_carrito;
            IF v_lineas >= p_max_lineas THEN
                SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'CARRITO_LLENO';
            END IF;
            INSERT INTO detalle_carrito (id_carrito, id_variante, cantidad)
            VALUES (p_id_carrito, p_id_variante, p_cantidad);
            SET v_id_detalle = LAST_INSERT_ID();
        END IF;

        UPDATE carritos SET fecha_actualizacion = UTC_TIMESTAMP() WHERE id_carrito = p_id_carrito;
    COMMIT;

    SELECT id_detalle_carrito, cantidad FROM detalle_carrito WHERE id_detalle_carrito = v_id_detalle;
END $$

-- SP 5 ─ CHECKOUT: en UNA transacción convierte el carrito, crea el pedido y sus líneas.
--        p_lineas es un arreglo JSON con el precio CONGELADO de cada línea:
--        [{"id_variante":"…","id_vendedor":2,"precio_unitario":"249.90","cantidad":1}, …]
--        El UPDATE condicional del carrito evita pedidos duplicados por doble clic.
DROP PROCEDURE IF EXISTS sp_crear_pedido $$
CREATE PROCEDURE sp_crear_pedido(
    IN p_id_comprador BIGINT,
    IN p_id_carrito   BIGINT,
    IN p_direccion    VARCHAR(500),
    IN p_lineas       JSON
)
BEGIN
    DECLARE v_id_pedido BIGINT;
    DECLARE v_total DECIMAL(12,2) DEFAULT 0;
    DECLARE v_num INT DEFAULT 0;
    DECLARE EXIT HANDLER FOR SQLEXCEPTION
    BEGIN
        ROLLBACK;
        RESIGNAL;
    END;

    START TRANSACTION;
        UPDATE carritos
           SET estatus = 'CONVERTIDO', fecha_actualizacion = UTC_TIMESTAMP()
         WHERE id_carrito = p_id_carrito AND id_usuario = p_id_comprador AND estatus = 'ACTIVO';
        IF ROW_COUNT() <> 1 THEN
            SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'CARRITO_PROCESADO';
        END IF;

        SELECT COUNT(*), COALESCE(SUM(ROUND(jt.precio_unitario * jt.cantidad, 2)), 0)
          INTO v_num, v_total
          FROM JSON_TABLE(p_lineas, '$[*]' COLUMNS (
                 precio_unitario DECIMAL(12,2) PATH '$.precio_unitario',
                 cantidad        INT           PATH '$.cantidad')) AS jt;
        IF v_num = 0 THEN
            SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'PEDIDO_SIN_LINEAS';
        END IF;

        INSERT INTO pedidos (id_comprador, estatus, monto_total, direccion_envio, fecha_pedido)
        VALUES (p_id_comprador, 'PENDIENTE', v_total, p_direccion, UTC_TIMESTAMP());
        SET v_id_pedido = LAST_INSERT_ID();

        INSERT INTO detalle_pedido (id_pedido, id_variante, id_vendedor, precio_unitario, cantidad, subtotal)
        SELECT v_id_pedido, jt.id_variante, jt.id_vendedor, jt.precio_unitario, jt.cantidad,
               ROUND(jt.precio_unitario * jt.cantidad, 2)
          FROM JSON_TABLE(p_lineas, '$[*]' COLUMNS (
                 id_variante     VARCHAR(36)   PATH '$.id_variante',
                 id_vendedor     BIGINT        PATH '$.id_vendedor',
                 precio_unitario DECIMAL(12,2) PATH '$.precio_unitario',
                 cantidad        INT           PATH '$.cantidad')) AS jt;
    COMMIT;

    SELECT v_id_pedido AS id_pedido, v_total AS monto_total;
END $$

-- SP 6 ─ Cambia el estatus de un pedido respetando la máquina de estados:
--        PENDIENTE→PAGADO|CANCELADO · PAGADO→ENVIADO|CANCELADO · ENVIADO→ENTREGADO
--        p_desde = estatus de origen aceptados, separados por coma (UPDATE condicional).
--        Devuelve filas = 1 si ESTA llamada hizo el cambio (evita reembolsos/stock duplicados).
DROP PROCEDURE IF EXISTS sp_cambiar_estatus_pedido $$
CREATE PROCEDURE sp_cambiar_estatus_pedido(
    IN p_id_pedido BIGINT,
    IN p_desde     VARCHAR(100),
    IN p_hacia     VARCHAR(20)
)
BEGIN
    DECLARE v_actual VARCHAR(20) DEFAULT NULL;
    DECLARE v_filas INT DEFAULT 0;
    DECLARE EXIT HANDLER FOR SQLEXCEPTION
    BEGIN
        ROLLBACK;
        RESIGNAL;
    END;

    START TRANSACTION;
        SELECT estatus INTO v_actual FROM pedidos WHERE id_pedido = p_id_pedido FOR UPDATE;

        IF v_actual IS NOT NULL AND FIND_IN_SET(v_actual, p_desde) > 0 THEN
            IF NOT ((v_actual = 'PENDIENTE' AND p_hacia IN ('PAGADO','CANCELADO'))
                 OR (v_actual = 'PAGADO'    AND p_hacia IN ('ENVIADO','CANCELADO'))
                 OR (v_actual = 'ENVIADO'   AND p_hacia = 'ENTREGADO')) THEN
                SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'TRANSICION_INVALIDA';
            END IF;
            UPDATE pedidos SET estatus = p_hacia WHERE id_pedido = p_id_pedido;
            SET v_filas = ROW_COUNT();
        END IF;
    COMMIT;

    SELECT v_filas AS filas, v_actual AS estatus_anterior;
END $$

DELIMITER ;
