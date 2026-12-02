-- =====================================================================================
--  DATABASE A · mkt_users  (Amazon RDS for MySQL 8.4)
--  Tablas: users, payments          Stored procedures: sp_register_payment,
--                                                      sp_refund_payments,
--                                                      sp_admin_summary
--
--  Originalmente esta base iba a ser Oracle (datos sensibles: credenciales y pagos).
--  Se migró a MySQL; se mantiene AISLADA en su propia base/instancia por seguridad.
--
--  Ejecutar con:  python scripts/instalar_bd.py        (lo hace todo, en orden)
--  o en MySQL Workbench: File ▸ Open SQL Script ▸ ⚡ Execute (respeta DELIMITER).
--  Es idempotente: puede ejecutarse varias veces.
-- =====================================================================================

CREATE DATABASE IF NOT EXISTS `mkt_users` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
USE `mkt_users`;

-- -------------------------------------------------------------------- 1. users
CREATE TABLE IF NOT EXISTS users (
    user_id       BIGINT       NOT NULL AUTO_INCREMENT,
    email         VARCHAR(255) NOT NULL,
    password_hash VARCHAR(255) NOT NULL,                 -- bcrypt, nunca la contraseña
    role          VARCHAR(20)  NOT NULL DEFAULT 'BUYER',
    name          VARCHAR(100) NOT NULL,
    last_name     VARCHAR(100) NOT NULL,
    phone         VARCHAR(30)  NULL,
    status        VARCHAR(20)  NOT NULL DEFAULT 'ACTIVE',
    created_at    DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT pk_users        PRIMARY KEY (user_id),
    CONSTRAINT uq_users_email  UNIQUE (email),
    CONSTRAINT ck_users_role   CHECK (role IN ('BUYER','SELLER','ADMIN')),
    CONSTRAINT ck_users_status CHECK (status IN ('ACTIVE','SUSPENDED'))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- (se crea solo si no existe: MySQL no tiene CREATE INDEX IF NOT EXISTS)
SET @existe := (SELECT COUNT(*) FROM information_schema.statistics
                WHERE table_schema = DATABASE() AND table_name = 'users' AND index_name = 'ix_users_role_id');
SET @sql := IF(@existe = 0, 'CREATE INDEX ix_users_role_id ON users (role, user_id)', 'DO 0');
PREPARE st FROM @sql;
EXECUTE st;
DEALLOCATE PREPARE st;

-- -------------------------------------------------------------------- 9. payments
-- payments.order_id → orders.order_id vive en OTRA base (mkt_operations): MySQL no permite
-- FOREIGN KEY entre bases separadas, así que esa integridad la valida la aplicación (capa core).
CREATE TABLE IF NOT EXISTS payments (
    payment_id            BIGINT        NOT NULL AUTO_INCREMENT,
    order_id              BIGINT        NOT NULL,
    payment_method        VARCHAR(30)   NOT NULL,
    status                VARCHAR(20)   NOT NULL,
    amount                DECIMAL(12,2) NOT NULL,
    transaction_reference VARCHAR(100)  NULL,
    payment_date          DATETIME      NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT pk_payments        PRIMARY KEY (payment_id),
    CONSTRAINT ck_payments_status CHECK (status IN ('APPROVED','REJECTED','REFUNDED')),
    CONSTRAINT ck_payments_amount CHECK (amount >= 0)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

SET @existe := (SELECT COUNT(*) FROM information_schema.statistics
                WHERE table_schema = DATABASE() AND table_name = 'payments' AND index_name = 'ix_payments_order_id');
SET @sql := IF(@existe = 0, 'CREATE INDEX ix_payments_order_id ON payments (order_id)', 'DO 0');
PREPARE st FROM @sql;
EXECUTE st;
DEALLOCATE PREPARE st;


-- =====================================================================================
--  STORED PROCEDURES
-- =====================================================================================
DELIMITER $$

-- SP 1 ─ Registra el resultado de un cobro (lo llama el checkout después de la pasarela).
--        Devuelve la fila insertada.
DROP PROCEDURE IF EXISTS sp_register_payment $$
CREATE PROCEDURE sp_register_payment(
    IN p_order_id       BIGINT,
    IN p_payment_method VARCHAR(30),
    IN p_status         VARCHAR(20),
    IN p_amount         DECIMAL(12,2),
    IN p_reference      VARCHAR(100)
)
BEGIN
    DECLARE v_id BIGINT;
    DECLARE EXIT HANDLER FOR SQLEXCEPTION
    BEGIN
        ROLLBACK;
        RESIGNAL;
    END;

    IF p_payment_method NOT IN ('CARD','TRANSFER','PAYPAL','OXXO') THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'INVALID_PAYMENT_METHOD';
    END IF;

    START TRANSACTION;
        INSERT INTO payments (order_id, payment_method, status, amount, transaction_reference, payment_date)
        VALUES (p_order_id, p_payment_method, p_status, p_amount, p_reference, UTC_TIMESTAMP());
        SET v_id = LAST_INSERT_ID();
    COMMIT;

    SELECT * FROM payments WHERE payment_id = v_id;
END $$

-- SP 2 ─ Reembolsa TODOS los pagos aprobados de un pedido (cancelaciones).
--        Devuelve cuántos pagos cambiaron.
DROP PROCEDURE IF EXISTS sp_refund_payments $$
CREATE PROCEDURE sp_refund_payments(IN p_order_id BIGINT)
BEGIN
    DECLARE v_rows INT DEFAULT 0;
    DECLARE EXIT HANDLER FOR SQLEXCEPTION
    BEGIN
        ROLLBACK;
        RESIGNAL;
    END;

    START TRANSACTION;
        UPDATE payments SET status = 'REFUNDED'
         WHERE order_id = p_order_id AND status = 'APPROVED';
        SET v_rows = ROW_COUNT();
    COMMIT;

    SELECT v_rows AS affected_rows;
END $$

-- SP 3 ─ Indicadores del panel de administración en UNA sola llamada:
--        usuarios por rol, pagos por estatus e ingresos aprobados.
--        Formato: (kind, item_key, item_value)
DROP PROCEDURE IF EXISTS sp_admin_summary $$
CREATE PROCEDURE sp_admin_summary()
BEGIN
    SELECT 'ROLE' AS kind, role AS item_key, COUNT(*) AS item_value
      FROM users GROUP BY role
    UNION ALL
    SELECT 'PAYMENT', status, COUNT(*)
      FROM payments GROUP BY status
    UNION ALL
    SELECT 'REVENUE', 'APPROVED', COALESCE(SUM(amount), 0)
      FROM payments WHERE status = 'APPROVED';
END $$

DELIMITER ;
