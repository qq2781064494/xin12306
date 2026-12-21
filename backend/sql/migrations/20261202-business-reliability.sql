-- Apply only to the selected business database after backup/review.
CREATE TABLE IF NOT EXISTS ticket_outbox (
  order_id BIGINT PRIMARY KEY,
  payload JSON NOT NULL,
  attempts INT NOT NULL DEFAULT 0,
  next_attempt DATETIME(3) NOT NULL,
  sent_at DATETIME(3) NULL,
  last_error VARCHAR(500) NULL,
  INDEX pending_delivery(sent_at, next_attempt)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- The acceptance event and token reservation share the order transaction.
CREATE TABLE IF NOT EXISTS order_acceptance (
  order_id BIGINT PRIMARY KEY,
  member_id BIGINT NOT NULL,
  request_key VARCHAR(64) NOT NULL,
  payload JSON NOT NULL,
  sent_at DATETIME(3) NULL,
  UNIQUE KEY member_request(member_id, request_key)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
