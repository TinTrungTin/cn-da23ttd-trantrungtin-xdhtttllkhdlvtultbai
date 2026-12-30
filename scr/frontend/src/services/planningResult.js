export const planningUnavailable =
  'Hệ thống chưa thể tạo lịch trình phù hợp do dữ liệu địa điểm hoặc dịch vụ lập kế hoạch chưa khả dụng. Vui lòng thử lại.';

// Also guard against a successful HTTP response from an older backend.
export function hasPlanContent(data, requestedDays) {
  const days = data?.itinerary?.days;
  if (!Array.isArray(days) || !days.length || days.length !== Number(requestedDays)) return false;
  return days.every(day => Array.isArray(day?.activities) &&
    day.activities.every(item => item && typeof item === 'object' && !Array.isArray(item))) &&
    days.some(day => day.activities.some(item =>
      ['sightseeing', 'food'].includes(item?.category) && !item.is_rest &&
      typeof item.location === 'string' && item.location.trim() &&
      !/^chưa xác định/i.test(item.location.trim())
    ));
}

// Leave a little transport time beyond the server's 30-second target.
export const planningTimeout = 35000;

export function createPlanningRequest() {
  let active;
  return {
    start() {
      if (active) return null;
      active = new AbortController();
      return active.signal;
    },
    current(signal) {
      return active?.signal === signal && !signal.aborted;
    },
    finish(signal) {
      if (active?.signal === signal) active = null;
    },
    cancel() {
      active?.abort();
      active = null;
    }
  };
}
