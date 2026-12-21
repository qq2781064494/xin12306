-- Match seat ordering, runnable train work, and unsent wakeups on MySQL 5.7.
ALTER TABLE daily_train_seat
    ADD INDEX seat_route_carriage (`date`,train_code,carriage_index,carriage_seat_index),
    ADD INDEX seat_route_type (`date`,train_code,seat_type,carriage_index,carriage_seat_index);
ALTER TABLE confirm_order ADD INDEX order_runnable (`status`,`date`,train_code,id);
ALTER TABLE order_acceptance ADD INDEX acceptance_pending (sent_at,order_id);
