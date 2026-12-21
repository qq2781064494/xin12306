// Inventory uses record.date (original departure); presentation uses actual travel dates.
export const boardingDate = record => record.departureDate || record.date || record.trainDate;

const midnight = date => Date.parse(`${date}T00:00:00+08:00`);
const clockSeconds = clock => clock.split(':').reduce((sum, value) => sum * 60 + Number(value), 0);

export const arrivalDate = record => {
  if (record.arrivalDate) return record.arrivalDate;
  const date = boardingDate(record);
  if (!date || !record.startTime || !record.endTime) return '';
  const days = clockSeconds(record.endTime) < clockSeconds(record.startTime) ? 1 : 0;
  // Adding whole civil days is unambiguous in the railway's UTC+8 time zone.
  return new Date(midnight(date) + days * 86400000 + 8 * 3600000).toISOString().slice(0, 10);
};

export const durationText = record => {
  if (!record.startTime || !record.endTime || !boardingDate(record)) return '--';
  const seconds = (midnight(arrivalDate(record)) - midnight(boardingDate(record))) / 1000
    + clockSeconds(record.endTime) - clockSeconds(record.startTime);
  if (!Number.isFinite(seconds) || seconds < 0) return '--';
  // Hours intentionally do not wrap after 24.
  return `${Math.floor(seconds / 3600)}小时${Math.floor(seconds % 3600 / 60)}分`;
};

export const arrivalLabel = record => {
  const days = Math.round((midnight(arrivalDate(record)) - midnight(boardingDate(record))) / 86400000);
  return days === 0 ? '当日到达' : days === 1 ? '次日到达' : `${days}天后到达`;
};

export const isExpired = (record, now = Date.now()) =>
  now >= Date.parse(`${boardingDate(record)}T${record.startTime}+08:00`);

export const stopTimeText = (time, day = 0) =>
  time ? `${day > 0 ? `第${day + 1}天 ` : ''}${time}` : '-';
