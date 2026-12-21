-- One-time upgrade of the selected business schema; retain attempts/errors for auditing.
CREATE TABLE order_retry (
  order_id BIGINT PRIMARY KEY,
  attempts INT NOT NULL,
  next_attempt DATETIME(3) NOT NULL,
  last_error VARCHAR(500) NOT NULL,
  INDEX retry_due(next_attempt)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
ALTER TABLE ticket_outbox ADD COLUMN delivery_state VARCHAR(20) NOT NULL DEFAULT 'PENDING';
UPDATE ticket_outbox SET delivery_state='SENT' WHERE sent_at IS NOT NULL;
