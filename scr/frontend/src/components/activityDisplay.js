export function activityTime(item) {
  const showEnd = item.end_time && !item.is_overnight && !item.intercity_direction;
  return showEnd ? `${item.time}–${item.end_time}` : item.time;
}

export function activityDescription(item) {
  if (!item.is_overnight) return item.activity;
  if (item.lodging_unresolved) return 'Về nơi lưu trú nghỉ ngơi.';
  if (/homestay|resort|nhà nghỉ|hostel/i.test(item.location || '')) return 'Về nơi lưu trú nghỉ ngơi qua đêm.';
  return 'Về khách sạn nghỉ ngơi qua đêm.';
}

export function lodgingCostNote(item) {
  return item.is_overnight && item.charged_at_checkin
    ? 'Chi phí lưu trú đã được tính khi nhận phòng.'
    : null;
}
