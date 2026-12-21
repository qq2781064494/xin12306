-- Keep train_date as the original departure date; add the passenger's actual travel dates.
ALTER TABLE ticket ADD COLUMN departure_date DATE NULL, ADD COLUMN arrival_date DATE NULL;
UPDATE ticket SET departure_date=train_date,
    arrival_date=DATE_ADD(train_date, INTERVAL IF(end_time<start_time,1,0) DAY)
    WHERE departure_date IS NULL;
