-- Incremental upgrade: keep daily run identities, reservations and all existing orders.
ALTER TABLE station ADD COLUMN telecode CHAR(3) CHARACTER SET ascii NULL,
    ADD UNIQUE KEY station_telecode_unique (telecode);
ALTER TABLE train ADD COLUMN source_train_no VARCHAR(20) CHARACTER SET ascii NULL,
    ADD COLUMN source_date DATE NULL;
ALTER TABLE train_station
    ADD COLUMN arrival_day_offset INT UNSIGNED NOT NULL DEFAULT 0 COMMENT 'Arrival day relative to original departure',
    ADD COLUMN departure_day_offset INT UNSIGNED NOT NULL DEFAULT 0 COMMENT 'Departure day relative to original departure',
    MODIFY COLUMN km DECIMAL(8,2) NULL COMMENT 'Distance from previous stop; NULL when source has no mileage';
ALTER TABLE daily_train_station
    ADD COLUMN arrival_day_offset INT UNSIGNED NOT NULL DEFAULT 0,
    ADD COLUMN departure_day_offset INT UNSIGNED NOT NULL DEFAULT 0,
    MODIFY COLUMN km DECIMAL(8,2) NULL;
ALTER TABLE daily_train_ticket ADD COLUMN departure_date DATE NULL,
    ADD COLUMN arrival_date DATE NULL,
    ADD INDEX ticket_boarding_route (departure_date,`start`,`end`,start_time,train_code);
-- Legacy rows had at most a clock-based overnight inference; freeze that interpretation.
UPDATE daily_train_ticket SET departure_date=`date`,
    arrival_date=DATE_ADD(`date`, INTERVAL IF(end_time<start_time,1,0) DAY)
    WHERE departure_date IS NULL;
-- ASCII preserves the composite bitmap index while supporting routes longer than 50 stops.
ALTER TABLE daily_train_seat MODIFY COLUMN sell VARCHAR(512) CHARACTER SET ascii COLLATE ascii_bin NOT NULL;
