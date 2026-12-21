// 行程金额按单人展示；预订仍使用运行日和原始余票ID，不能替换成实际上车日。
export const minutesText = value => {
  const minutes = Math.max(0, Number(value) || 0);
  return minutes >= 60 ? `${Math.floor(minutes / 60)}小时${minutes % 60 ? `${minutes % 60}分` : ''}` : `${minutes}分钟`;
};

export const clockText = value => value ? value.slice(11, 16) : '--:--';
export const dateText = value => value ? value.slice(0, 10) : '';
export const moneyText = value => Number(value || 0).toFixed(2);

export const bookingRecord = leg => {
  const record = {
    id: leg.ticketId, date: leg.runDate, trainCode: leg.trainCode,
    start: leg.start, end: leg.end, startIndex: leg.startIndex, endIndex: leg.endIndex,
    departureDate: leg.departureDate, arrivalDate: leg.arrivalDate,
    startTime: leg.startTime, endTime: leg.endTime
  };
  const fields = {'1': 'ydz', '2': 'edz', '3': 'rw', '4': 'yw', '5': 'yz'};
  Object.values(fields).forEach(field => { record[field] = -1; record[`${field}Price`] = 0; });
  leg.offers.forEach(offer => {
    const field = fields[offer.code];
    if (field) {
      record[field] = offer.remaining;
      record[`${field}Price`] = offer.price;
    }
  });
  return record;
};
