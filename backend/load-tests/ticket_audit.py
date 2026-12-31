"""两种隔离环境共用的逐票核对。数据库名、查询入口和准入分片由各自夹具提供。"""

import json
from collections import Counter


def reconcile(date, accepted_ids, sql, business, member, shards):
    # Recompute availability from persisted seat bitmaps rather than comparing aggregate counts alone.
    seat_rows = [line.split('\t') for line in sql(business,
                 "SELECT seat_type,sell,carriage_index,`row`,col FROM daily_train_seat WHERE date='%s' AND train_code='G1001'" % date).splitlines()]
    seats = [(row[0], row[1]) for row in seat_rows]
    stock = [list(map(int, line.split('\t'))) for line in sql(business,
             "SELECT start_index,end_index,ydz,edz,rw,yw FROM daily_train_ticket WHERE date='%s' AND train_code='G1001'" % date).splitlines()]
    stock_ok = all(row[2 + kind] == sum(seat_type == str(kind + 1) and '1' not in bitmap[row[0]:row[1]]
                                      for seat_type, bitmap in seats)
                   for row in stock for kind in range(4))
    orders = [line.split('\t') for line in sql(business,
              "SELECT id,status FROM confirm_order WHERE date='%s' AND train_code='G1001'" % date).splitlines()]
    ids_ok = Counter(accepted_ids) == Counter(order_id for order_id, status in orders)
    fields = ('memberId', 'passengerId', 'carriageIndex', 'seatRow', 'seatCol', 'startStation', 'endStation', 'seatType')
    expected = []
    for line in sql(business, "SELECT payload FROM ticket_outbox b JOIN confirm_order o ON o.id=b.order_id WHERE o.date='%s' AND o.status='S'" % date).splitlines():
        expected.extend(tuple(str(ticket[field]) for field in fields) for ticket in json.loads(line)['tickets'])
    actual = []
    query = "SELECT JSON_OBJECT('memberId',member_id,'passengerId',passenger_id,'carriageIndex',carriage_index,'seatRow',seat_row,'seatCol',seat_col,'startStation',start_station,'endStation',end_station,'seatType',seat_type) FROM ticket WHERE train_date='%s' AND train_code='G1001'" % date
    for line in sql(member, query).splitlines():
        ticket = json.loads(line)
        actual.append(tuple(str(ticket[field]) for field in fields))
    stations = dict((name, int(index)) for name, index in (line.split('\t') for line in sql(business,
                    "SELECT name,`index` FROM daily_train_station WHERE date='%s' AND train_code='G1001'" % date).splitlines()))
    occupied = {}
    no_overlap = True
    for ticket in actual:
        coordinate = ticket[2:5]
        if ticket[5] not in stations or ticket[6] not in stations or stations[ticket[5]] >= stations[ticket[6]]:
            no_overlap = False
            continue
        segments = set(range(stations[ticket[5]], stations[ticket[6]]))
        previous = occupied.setdefault(coordinate, set())
        if previous & segments: no_overlap = False
        previous.update(segments)
    bitmaps_match_tickets = True
    for kind, bitmap, carriage, row, col in seat_rows:
        coordinate = (carriage, row, col)
        if {index for index, value in enumerate(bitmap) if value == '1'} != occupied.pop(coordinate, set()):
            bitmaps_match_tickets = False
    if occupied: bitmaps_match_tickets = False
    successful = [order_id for order_id, status in orders if status == 'S']
    # Keep each query below MySQL's packet limit even on the 300,000-order endurance run.
    receipt_count = sum(int(sql(member, "SELECT COUNT(*) FROM ticket_receipt WHERE state='S' AND order_id IN ("
                                + ','.join(successful[index:index + 4000]) + ')'))
                        for index in range(0, len(successful), 4000))
    reserved = int(sql(business, "SELECT COALESCE(SUM(JSON_LENGTH(tickets)),0) FROM confirm_order WHERE date='%s' AND train_code='G1001' AND status IN ('I','P','W','S')" % date))
    budget = sum(shards.values()) if shards else int(sql(business, "SELECT count FROM sk_token WHERE date='%s' AND train_code='G1001'" % date))
    checks = {'all_interval_stock_matches_seat_bitmaps': stock_ok,
            'accepted_order_ids_match_database_exactly': ids_ok,
            'successful_ticket_items_match_outbox_exactly': Counter(expected) == Counter(actual),
            'no_duplicate_ticket_items': all(count == 1 for count in Counter(actual).values()),
            'every_successful_order_has_member_receipt': receipt_count == len(successful),
            'no_overlapping_ticket_seat_segments': no_overlap,
            'seat_occupancy_matches_issued_tickets_exactly': bitmaps_match_tickets,
            'all_orders_terminal': all(status in ('S', 'E', 'F', 'C') for order_id, status in orders),
            'admission_budget_reconciles_with_active_orders': budget == len(seats) * len(stations) - reserved}
    if shards:
        original_quota = len(seats) * len(stations)
        expected = {shard: original_quota // 32 + (shard < original_quota % 32) for shard in range(32)}
        allocations_valid = True
        for row in sql(business, "SELECT admission_shares,JSON_LENGTH(tickets) FROM confirm_order WHERE date='%s' AND train_code='G1001' AND status IN ('I','P','W','S')" % date).splitlines():
            shares, quantity = row.split('\t')
            allocation = json.loads(shares) if shares != 'NULL' else {}
            allocations_valid &= bool(allocation) and sum(allocation.values()) == int(quantity)
            for shard, amount in allocation.items():
                shard = int(shard)
                allocations_valid &= shard in expected and isinstance(amount, int) and amount > 0
                if shard in expected:
                    expected[shard] -= amount
        checks['each_order_debits_exact_passenger_quantity'] = allocations_valid
        checks['all_shard_balances_reconcile_exactly'] = shards == expected and all(amount >= 0 for amount in shards.values())
    return checks
