const test = require('node:test');
const assert = require('node:assert/strict');

test('cross-day booking keeps the original run date and a string ticket ID', async () => {
  const {bookingRecord} = await import('../src/utils/journey.mjs');
  const record = bookingRecord({
    ticketId: '900000000000000001', runDate: '2026-12-31', trainCode: 'K1',
    start: 'A', end: 'B', startIndex: 2, endIndex: 5,
    departureDate: '2027-01-01', arrivalDate: '2027-01-02',
    startTime: '23:10:00', endTime: '08:00:00',
    offers: [{code: '5', remaining: 4, price: 60}, {code: 'WZ', remaining: 8, price: 60}]
  });
  assert.equal(record.date, '2026-12-31');
  assert.equal(record.departureDate, '2027-01-01');
  assert.equal(record.id, '900000000000000001');
  assert.equal(record.yz, 4);
  assert.equal(record.yzPrice, 60);
  assert.equal(record.wz, undefined, 'standing is not a fabricated numbered seat');
});

test('durations retain days rather than wrapping at 24 hours', async () => {
  const {minutesText} = await import('../src/utils/journey.mjs');
  assert.equal(minutesText(1505), '25小时5分');
  assert.equal(minutesText(20), '20分钟');
  assert.equal(minutesText(60), '1小时');
});
