-- =====================================================================================
--  DATABASE B · mkt_operations  (Amazon RDS for MySQL 8.4)
--  Tablas: carts, cart_items, orders, order_items
--  Stored procedures: sp_add_to_cart, sp_create_order, sp_change_order_status
--
--  Llaves foráneas FÍSICAS (dentro de esta base):
--    cart_items.cart_id   → carts.cart_id     (ON DELETE CASCADE)
--    order_items.order_id → orders.order_id   (ON DELETE CASCADE)
--  Llaves foráneas LÓGICAS (otra base / DynamoDB, las valida la aplicación):
--    carts.user_id, orders.buyer_id, order_items.seller_id → mkt_users.users
--    cart_items.variant_id, order_items.variant_id         → DynamoDB product_variants
--
--  Requiere MySQL 8.0.16+ (CHECK) y JSON_TABLE (8.0.4+); probado para 8.4. Idempotente.
-- =====================================================================================

CREATE DATABASE IF NOT EXISTS `mkt_operations` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
USE `mkt_operations`;

-- -------------------------------------------------------------------- 5. carts
CREATE TABLE IF NOT EXISTS carts (
    cart_id    BIGINT      NOT NULL AUTO_INCREMENT,
    user_id    BIGINT      NOT NULL,
    status     VARCHAR(20) NOT NULL DEFAULT 'ACTIVE',
    created_at DATETIME    NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at DATETIME    NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT pk_carts        PRIMARY KEY (cart_id),
    CONSTRAINT ck_carts_status CHECK (status IN ('ACTIVE','CONVERTED','ABANDONED')),
    INDEX ix_carts_user_status (user_id, status)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- -------------------------------------------------------------------- 6. cart_items
CREATE TABLE IF NOT EXISTS cart_items (
    cart_item_id BIGINT      NOT NULL AUTO_INCREMENT,
    cart_id      BIGINT      NOT NULL,
    variant_id   VARCHAR(36) NOT NULL,
    quantity     INT         NOT NULL,
    CONSTRAINT pk_cart_items          PRIMARY KEY (cart_item_id),
    CONSTRAINT uq_cart_items_variant  UNIQUE (cart_id, variant_id),
    CONSTRAINT ck_cart_items_quantity CHECK (quantity > 0),
    CONSTRAINT fk_cart_items_cart_id_carts
        FOREIGN KEY (cart_id) REFERENCES carts (cart_id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- -------------------------------------------------------------------- 7. orders
CREATE TABLE IF NOT EXISTS orders (
    order_id         BIGINT        NOT NULL AUTO_INCREMENT,
    buyer_id         BIGINT        NOT NULL,
    status           VARCHAR(20)   NOT NULL DEFAULT 'PENDING',
    total_amount     DECIMAL(12,2) NOT NULL,
    shipping_address VARCHAR(500)  NOT NULL,
    order_date       DATETIME      NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT pk_orders              PRIMARY KEY (order_id),
    CONSTRAINT ck_orders_status       CHECK (status IN ('PENDING','PAID','SHIPPED','DELIVERED','CANCELLED')),
    CONSTRAINT ck_orders_total_amount CHECK (total_amount >= 0),
    INDEX ix_orders_buyer_id  (buyer_id, order_id),
    INDEX ix_orders_status_id (status, order_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- -------------------------------------------------------------------- 8. order_items
CREATE TABLE IF NOT EXISTS order_items (
    order_item_id BIGINT        NOT NULL AUTO_INCREMENT,
    order_id      BIGINT        NOT NULL,
    variant_id    VARCHAR(36)   NOT NULL,
    seller_id     BIGINT        NOT NULL,
    unit_price    DECIMAL(12,2) NOT NULL,      -- precio CONGELADO al momento de comprar
    quantity      INT           NOT NULL,
    subtotal      DECIMAL(12,2) NOT NULL,
    CONSTRAINT pk_order_items          PRIMARY KEY (order_item_id),
    CONSTRAINT ck_order_items_quantity CHECK (quantity > 0),
    CONSTRAINT fk_order_items_order_id_orders
        FOREIGN KEY (order_id) REFERENCES orders (order_id) ON DELETE CASCADE,
    INDEX ix_order_items_order     (order_id),
    INDEX ix_order_items_variant   (variant_id),
    INDEX ix_order_items_seller_id (seller_id, order_item_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;


-- =====================================================================================
--  STORED PROCEDURES
-- =====================================================================================
DELIMITER $$

-- SP 4 ─ Agrega una variante al carrito (o suma la cantidad si ya estaba).
--        Limita el carrito a p_max_items productos distintos.
DROP PROCEDURE IF EXISTS sp_add_to_cart $$
CREATE PROCEDURE sp_add_to_cart(
    IN p_cart_id    BIGINT,
    IN p_variant_id VARCHAR(36),
    IN p_quantity   INT,
    IN p_max_items  INT
)
BEGIN
    DECLARE v_item_id BIGINT DEFAULT NULL;
    DECLARE v_items INT DEFAULT 0;
    DECLARE EXIT HANDLER FOR SQLEXCEPTION
    BEGIN
        ROLLBACK;
        RESIGNAL;
    END;

    IF p_quantity IS NULL OR p_quantity <= 0 THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'INVALID_QUANTITY';
    END IF;

    START TRANSACTION;
        SELECT cart_item_id INTO v_item_id
          FROM cart_items
         WHERE cart_id = p_cart_id AND variant_id = p_variant_id
         FOR UPDATE;

        IF v_item_id IS NOT NULL THEN
            UPDATE cart_items SET quantity = quantity + p_quantity
             WHERE cart_item_id = v_item_id;
        ELSE
            SELECT COUNT(*) INTO v_items FROM cart_items WHERE cart_id = p_cart_id;
            IF v_items >= p_max_items THEN
                SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'CART_FULL';
            END IF;
            INSERT INTO cart_items (cart_id, variant_id, quantity)
            VALUES (p_cart_id, p_variant_id, p_quantity);
            SET v_item_id = LAST_INSERT_ID();
        END IF;

        UPDATE carts SET updated_at = UTC_TIMESTAMP() WHERE cart_id = p_cart_id;
    COMMIT;

    SELECT cart_item_id, quantity FROM cart_items WHERE cart_item_id = v_item_id;
END $$

-- SP 5 ─ CHECKOUT: en UNA transacción convierte el carrito, crea el pedido y sus líneas.
--        p_items es un arreglo JSON con el precio CONGELADO de cada línea:
--        [{"variant_id":"…","seller_id":2,"unit_price":"249.90","quantity":1}, …]
--        El UPDATE condicional del carrito evita pedidos duplicados por doble clic.
DROP PROCEDURE IF EXISTS sp_create_order $$
CREATE PROCEDURE sp_create_order(
    IN p_buyer_id         BIGINT,
    IN p_cart_id          BIGINT,
    IN p_shipping_address VARCHAR(500),
    IN p_items            JSON
)
BEGIN
    DECLARE v_order_id BIGINT;
    DECLARE v_total DECIMAL(12,2) DEFAULT 0;
    DECLARE v_count INT DEFAULT 0;
    DECLARE EXIT HANDLER FOR SQLEXCEPTION
    BEGIN
        ROLLBACK;
        RESIGNAL;
    END;

    START TRANSACTION;
        UPDATE carts
           SET status = 'CONVERTED', updated_at = UTC_TIMESTAMP()
         WHERE cart_id = p_cart_id AND user_id = p_buyer_id AND status = 'ACTIVE';
        IF ROW_COUNT() <> 1 THEN
            SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'CART_ALREADY_PROCESSED';
        END IF;

        SELECT COUNT(*), COALESCE(SUM(ROUND(jt.unit_price * jt.quantity, 2)), 0)
          INTO v_count, v_total
          FROM JSON_TABLE(p_items, '$[*]' COLUMNS (
                 unit_price DECIMAL(12,2) PATH '$.unit_price',
                 quantity   INT           PATH '$.quantity')) AS jt;
        IF v_count = 0 THEN
            SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'ORDER_WITHOUT_ITEMS';
        END IF;

        INSERT INTO orders (buyer_id, status, total_amount, shipping_address, order_date)
        VALUES (p_buyer_id, 'PENDING', v_total, p_shipping_address, UTC_TIMESTAMP());
        SET v_order_id = LAST_INSERT_ID();

        INSERT INTO order_items (order_id, variant_id, seller_id, unit_price, quantity, subtotal)
        SELECT v_order_id, jt.variant_id, jt.seller_id, jt.unit_price, jt.quantity,
               ROUND(jt.unit_price * jt.quantity, 2)
          FROM JSON_TABLE(p_items, '$[*]' COLUMNS (
                 variant_id VARCHAR(36)   PATH '$.variant_id',
                 seller_id  BIGINT        PATH '$.seller_id',
                 unit_price DECIMAL(12,2) PATH '$.unit_price',
                 quantity   INT           PATH '$.quantity')) AS jt;
    COMMIT;

    SELECT v_order_id AS order_id, v_total AS total_amount;
END $$

-- SP 6 ─ Cambia el estatus de un pedido respetando la máquina de estados:
--        PENDING→PAID|CANCELLED · PAID→SHIPPED|CANCELLED · SHIPPED→DELIVERED
--        p_from = estatus de origen aceptados, separados por coma (UPDATE condicional).
--        Devuelve affected_rows = 1 si ESTA llamada hizo el cambio (evita reembolsos/stock duplicados).
DROP PROCEDURE IF EXISTS sp_change_order_status $$
CREATE PROCEDURE sp_change_order_status(
    IN p_order_id BIGINT,
    IN p_from     VARCHAR(100),
    IN p_to       VARCHAR(20)
)
BEGIN
    DECLARE v_current VARCHAR(20) DEFAULT NULL;
    DECLARE v_rows INT DEFAULT 0;
    DECLARE EXIT HANDLER FOR SQLEXCEPTION
    BEGIN
        ROLLBACK;
        RESIGNAL;
    END;

    START TRANSACTION;
        SELECT status INTO v_current FROM orders WHERE order_id = p_order_id FOR UPDATE;

        IF v_current IS NOT NULL AND FIND_IN_SET(v_current, p_from) > 0 THEN
            IF NOT ((v_current = 'PENDING' AND p_to IN ('PAID','CANCELLED'))
                 OR (v_current = 'PAID'    AND p_to IN ('SHIPPED','CANCELLED'))
                 OR (v_current = 'SHIPPED' AND p_to = 'DELIVERED')) THEN
                SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'INVALID_TRANSITION';
            END IF;
            UPDATE orders SET status = p_to WHERE order_id = p_order_id;
            SET v_rows = ROW_COUNT();
        END IF;
    COMMIT;

    SELECT v_rows AS affected_rows, v_current AS previous_status;
END $$

DELIMITER ;
