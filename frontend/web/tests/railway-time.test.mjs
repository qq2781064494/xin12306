import test from 'node:test';
import assert from 'node:assert/strict';
import {boardingDate, arrivalDate, durationText, arrivalLabel, isExpired} from '../src/utils/railway-time.mjs';

test('next-day boarding uses the actual departure date without changing the run key', () => {
  const ticket = {date: '2026-12-20', departureDate: '2026-12-21', arrivalDate: '2026-12-21',
    startTime: '06:10:00', endTime: '12:00:00'};
  assert.equal(boardingDate(ticket), '2026-12-21');
  assert.equal(ticket.date, '2026-12-20');
  assert.equal(isExpired(ticket, Date.parse('2026-12-21T06:00:00+08:00')), false);
  assert.equal(isExpired(ticket, Date.parse('2026-12-21T06:10:00+08:00')), true);
});

test('multi-day duration never wraps at 24 hours and crosses year boundaries', () => {
  const ticket = {date: '2026-12-31', departureDate: '2026-12-31', arrivalDate: '2027-01-02',
    startTime: '23:00:00', endTime: '08:00:00'};
  assert.equal(durationText(ticket), '33小时0分');
  assert.equal(arrivalLabel(ticket), '2天后到达');
});

test('same clock time can represent a full day, and legacy overnight rows remain readable', () => {
  assert.equal(durationText({date: '2026-12-20', departureDate: '2026-12-20',
    arrivalDate: '2026-12-21', startTime: '08:00:00', endTime: '08:00:00'}), '24小时0分');
  const legacy = {date: '2026-12-31', startTime: '23:00:00', endTime: '01:30:00'};
  assert.equal(arrivalDate(legacy), '2027-01-01');
  assert.equal(durationText(legacy), '2小时30分');
});
