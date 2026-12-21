// Include day offsets when a stop itself crosses midnight.
export const stopDuration = station => {
  if (!station.inTime || !station.outTime) return '00:00:00';
  const seconds = clock => clock.split(':').reduce((sum, part) => sum * 60 + Number(part), 0);
  const diff = ((station.departureDayOffset || 0) - (station.arrivalDayOffset || 0)) * 86400
    + seconds(station.outTime) - seconds(station.inTime);
  if (!Number.isFinite(diff) || diff < 0 || diff >= 86400) return undefined;
  return [Math.floor(diff / 3600), Math.floor(diff % 3600 / 60), diff % 60]
    .map(value => String(value).padStart(2, '0')).join(':');
};
