export const transports = {
  driving: 'Ô tô', motorbike: 'Xe máy', bus: 'Xe khách', train: 'Tàu hỏa',
  flight: 'Máy bay', taxi: 'Taxi / Grab', bicycling: 'Xe đạp', walking: 'Đi bộ'
};

export function tripFacts(trip) {
  const days = Array.isArray(trip.days) ? trip.days.length : trip.days;
  return [days && `${days} ngày`, trip.people && `${trip.people} người`,
    transports[trip.transport]].filter(Boolean).join(' · ');
}

// FastAPI serializes the UTC time stored by SavedTrip without a zone.
export function savedDate(value) {
  if (!value) return 'Chưa xác định';
  const date = new Date(/(Z|[+-]\d\d:\d\d)$/i.test(value) ? value : value + 'Z');
  return Number.isNaN(date.valueOf()) ? 'Chưa xác định'
    : date.toLocaleString('vi-VN', { timeZone: 'Asia/Ho_Chi_Minh' });
}

export function validateTrip(form, services = '') {
  const errors = {};
  for (const key of ['departure', 'destination']) {
    const value = form[key].trim();
    if (value.length < 2 || !/\p{L}/u.test(value)) errors[key] = 'Nhập tên địa phương có chữ cái và ít nhất 2 ký tự.';
  }
  if (!Number.isInteger(form.days) || form.days < 1 || form.days > 7) errors.days = 'Chọn từ 1 đến 7 ngày.';
  if (!Number.isInteger(form.people) || form.people < 1 || form.people > 10) errors.people = 'Chọn từ 1 đến 10 người.';
  if (!Number.isInteger(form.budget) || form.budget < 100000 || form.budget > 1000000000)
    errors.budget = 'Nhập từ 100.000 đến 1.000.000.000 đồng.';
  if (!Object.hasOwn(transports, form.transport)) errors.transport = 'Chọn phương tiện di chuyển.';
  const items = services.split(',').map(value => value.trim()).filter(Boolean);
  if (items.length > 10 || items.some(value => value.length < 2 || value.length > 100))
    errors.sightseeing_services = 'Nhập tối đa 10 dịch vụ, mỗi tên từ 2 đến 100 ký tự.';
  return errors;
}
