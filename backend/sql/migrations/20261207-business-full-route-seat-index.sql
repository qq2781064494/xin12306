-- Apply to the intended Business schema. Equality on the full-route bitmap preserves seat order.
ALTER TABLE daily_train_seat
    ADD INDEX seat_route_bitmap_order (`date`,train_code,seat_type,sell,carriage_index,carriage_seat_index),
    ALGORITHM=INPLACE, LOCK=NONE;
