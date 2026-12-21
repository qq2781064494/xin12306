-- Terminal results of durable queue requests. Processing and quota debit commit together.
CREATE TABLE queued_order_request (
    request_id CHAR(64) CHARACTER SET ascii PRIMARY KEY,
    member_id BIGINT NOT NULL,
    order_id BIGINT NULL,
    status VARCHAR(12) NOT NULL,
    message VARCHAR(150) NULL,
    completed_at DATETIME(3) NULL,
    UNIQUE KEY queued_order_id (order_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
