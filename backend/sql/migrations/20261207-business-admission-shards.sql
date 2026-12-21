-- Apply before starting the new Business build. Existing dates and orders keep legacy accounting.
CREATE TABLE sk_token_shard (
  `date` DATE NOT NULL,
  train_code VARCHAR(20) NOT NULL,
  shard_no TINYINT UNSIGNED NOT NULL,
  remaining INT UNSIGNED NOT NULL,
  PRIMARY KEY (`date`, train_code, shard_no)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- The allocation is committed with the order so every terminal transition can refund the exact shards.
ALTER TABLE confirm_order ADD COLUMN admission_shares JSON NULL;
