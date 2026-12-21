-- Receipt and all tickets are committed in one member-local transaction.
CREATE TABLE IF NOT EXISTS ticket_receipt (
  order_id BIGINT PRIMARY KEY,
  payload_hash CHAR(64) NOT NULL,
  created_at DATETIME(3) NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
