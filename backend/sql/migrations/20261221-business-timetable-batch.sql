-- Daily batches retain execution history and a renewable lease; existing ticket data is untouched.
CREATE TABLE IF NOT EXISTS timetable_batch_run (
    id BIGINT NOT NULL PRIMARY KEY,
    trigger_type VARCHAR(16) NOT NULL,
    target_date DATE NOT NULL COMMENT 'Passenger window starts on this local date',
    horizon_days INT NOT NULL,
    status VARCHAR(20) NOT NULL,
    active_slot TINYINT NULL COMMENT 'Only a running batch occupies slot 1',
    lease_until DATETIME(3) NULL,
    total_runs INT NOT NULL DEFAULT 0,
    completed_runs INT NOT NULL DEFAULT 0,
    created_runs INT NOT NULL DEFAULT 0,
    skipped_runs INT NOT NULL DEFAULT 0,
    failed_runs INT NOT NULL DEFAULT 0,
    last_train_code VARCHAR(20) NULL,
    error_message VARCHAR(1000) NULL,
    started_at DATETIME(3) NOT NULL,
    finished_at DATETIME(3) NULL,
    UNIQUE KEY one_active_batch (active_slot),
    KEY batch_history (started_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
