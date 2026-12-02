-- =====================================================================================
--  BASE A · mkt_usuarios  (Amazon RDS for MySQL 8.0)
--  Tablas: usuarios, pagos          Stored procedures: sp_registrar_pago,
--                                                      sp_reembolsar_pagos,
--                                                      sp_resumen_administrativo
--
--  Originalmente esta base iba a ser Oracle (datos sensibles: credenciales y pagos).
--  Se migró a MySQL; se mantiene AISLADA en su propia base/instancia por seguridad.
--
--  Ejecutar con:  python scripts/instalar_bd.py        (lo hace todo, en orden)
--  o en MySQL Workbench: File ▸ Open SQL Script ▸ ⚡ Execute (respeta DELIMITER).
--  Es idempotente: puede ejecutarse varias veces.
-- =====================================================================================

CREATE DATABASE IF NOT EXISTS `mkt_usuarios` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
USE `mkt_usuarios`;

-- -------------------------------------------------------------------- 1. usuarios
CREATE TABLE IF NOT EXISTS usuarios (
    id_usuario      BIGINT       NOT NULL AUTO_INCREMENT,
    correo          VARCHAR(255) NOT NULL,
    contrasena_hash VARCHAR(255) NOT NULL,                 -- bcrypt, nunca la contraseña
    rol             VARCHAR(20)  NOT NULL DEFAULT 'COMPRADOR',
    nombre          VARCHAR(100) NOT NULL,
    apellido        VARCHAR(100) NOT NULL,
    telefono        VARCHAR(30)  NULL,
    estatus         VARCHAR(20)  NOT NULL DEFAULT 'ACTIVO',
    fecha_registro  DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT pk_usuarios         PRIMARY KEY (id_usuario),
    CONSTRAINT uq_usuarios_correo  UNIQUE (correo),
    CONSTRAINT ck_usuarios_rol     CHECK (rol IN ('COMPRADOR','VENDEDOR','ADMIN')),
    CONSTRAINT ck_usuarios_estatus CHECK (estatus IN ('ACTIVO','SUSPENDIDO'))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- (se crea solo si no existe: MySQL no tiene CREATE INDEX IF NOT EXISTS)
SET @existe := (SELECT COUNT(*) FROM information_schema.statistics
                WHERE table_schema = DATABASE() AND table_name = 'usuarios' AND index_name = 'ix_usuarios_rol_id');
SET @sql := IF(@existe = 0, 'CREATE INDEX ix_usuarios_rol_id ON usuarios (rol, id_usuario)', 'DO 0');
PREPARE st FROM @sql;
EXECUTE st;
DEALLOCATE PREPARE st;

-- -------------------------------------------------------------------- 9. pagos
-- pagos.id_pedido → pedidos.id_pedido vive en OTRA base (mkt_operaciones): MySQL no permite
-- FOREIGN KEY entre bases separadas, así que esa integridad la valida la aplicación (capa core).
CREATE TABLE IF NOT EXISTS pagos (
    id_pago                BIGINT        NOT NULL AUTO_INCREMENT,
    id_pedido              BIGINT        NOT NULL,
    metodo_pago            VARCHAR(30)   NOT NULL,
    estatus                VARCHAR(20)   NOT NULL,
    monto                  DECIMAL(12,2) NOT NULL,
    referencia_transaccion VARCHAR(100)  NULL,
    fecha_pago             DATETIME      NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT pk_pagos         PRIMARY KEY (id_pago),
    CONSTRAINT ck_pagos_estatus CHECK (estatus IN ('APROBADO','RECHAZADO','REEMBOLSADO')),
    CONSTRAINT ck_pagos_monto   CHECK (monto >= 0)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

SET @existe := (SELECT COUNT(*) FROM information_schema.statistics
                WHERE table_schema = DATABASE() AND table_name = 'pagos' AND index_name = 'ix_pagos_id_pedido');
SET @sql := IF(@existe = 0, 'CREATE INDEX ix_pagos_id_pedido ON pagos (id_pedido)', 'DO 0');
PREPARE st FROM @sql;
EXECUTE st;
DEALLOCATE PREPARE st;


-- =====================================================================================
--  STORED PROCEDURES
-- =====================================================================================
DELIMITER $$

-- SP 1 ─ Registra el resultado de un cobro (lo llama el checkout después de la pasarela).
--        Devuelve la fila insertada.
DROP PROCEDURE IF EXISTS sp_registrar_pago $$
CREATE PROCEDURE sp_registrar_pago(
    IN p_id_pedido  BIGINT,
    IN p_metodo     VARCHAR(30),
    IN p_estatus    VARCHAR(20),
    IN p_monto      DECIMAL(12,2),
    IN p_referencia VARCHAR(100)
)
BEGIN
    DECLARE v_id BIGINT;
    DECLARE EXIT HANDLER FOR SQLEXCEPTION
    BEGIN
        ROLLBACK;
        RESIGNAL;
    END;

    IF p_metodo NOT IN ('TARJETA','TRANSFERENCIA','PAYPAL','OXXO') THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'METODO_PAGO_INVALIDO';
    END IF;

    START TRANSACTION;
        INSERT INTO pagos (id_pedido, metodo_pago, estatus, monto, referencia_transaccion, fecha_pago)
        VALUES (p_id_pedido, p_metodo, p_estatus, p_monto, p_referencia, UTC_TIMESTAMP());
        SET v_id = LAST_INSERT_ID();
    COMMIT;

    SELECT * FROM pagos WHERE id_pago = v_id;
END $$

-- SP 2 ─ Reembolsa TODOS los pagos aprobados de un pedido (cancelaciones).
--        Devuelve cuántos pagos cambiaron.
DROP PROCEDURE IF EXISTS sp_reembolsar_pagos $$
CREATE PROCEDURE sp_reembolsar_pagos(IN p_id_pedido BIGINT)
BEGIN
    DECLARE v_filas INT DEFAULT 0;
    DECLARE EXIT HANDLER FOR SQLEXCEPTION
    BEGIN
        ROLLBACK;
        RESIGNAL;
    END;

    START TRANSACTION;
        UPDATE pagos SET estatus = 'REEMBOLSADO'
         WHERE id_pedido = p_id_pedido AND estatus = 'APROBADO';
        SET v_filas = ROW_COUNT();
    COMMIT;

    SELECT v_filas AS filas;
END $$

-- SP 3 ─ Indicadores del panel de administración en UNA sola llamada:
--        usuarios por rol, pagos por estatus e ingresos aprobados.
--        Formato: (tipo, clave, valor)
DROP PROCEDURE IF EXISTS sp_resumen_administrativo $$
CREATE PROCEDURE sp_resumen_administrativo()
BEGIN
    SELECT 'ROL' AS tipo, rol AS clave, COUNT(*) AS valor
      FROM usuarios GROUP BY rol
    UNION ALL
    SELECT 'PAGO', estatus, COUNT(*)
      FROM pagos GROUP BY estatus
    UNION ALL
    SELECT 'INGRESOS', 'APROBADO', COALESCE(SUM(monto), 0)
      FROM pagos WHERE estatus = 'APROBADO';
END $$

DELIMITER ;
