export const budgetCategories = [
  { key: 'transport', label: 'Di chuyển', color: '#2878c7' },
  { key: 'accommodation', label: 'Lưu trú', color: '#497bb8' },
  { key: 'food', label: 'Ăn uống', color: '#39859e' },
  { key: 'sightseeing', label: 'Tham quan', color: '#5a83ac' },
  { key: 'other', label: 'Chi phí khác', color: '#718096' },
  { key: 'reserve', label: 'Dự phòng', color: '#829ab6' }
];

const legacyPriceNotes = {
  'General internal estimate; not a verified market rate.': 'Khung dự toán nội bộ, chưa được xác minh theo giá thị trường.',
  'Proposed planning estimate; not a verified market rate.': 'Khung dự toán đề xuất, chưa được xác minh theo giá thị trường.',
  'Legacy planning estimate limited to a Tràng An boat activity; verify with the provider.':
    'Khung tham khảo cho hoạt động đi thuyền tại Tràng An, cần xác nhận với đơn vị cung cấp.'
};

const sourceLabels = {
  'Gemini estimate': 'Dự toán từ Gemini AI',
  'Gemini Estimate': 'Dự toán từ Gemini AI',
  'General internal estimate': 'Khung dự toán nội bộ',
  'Existing project internal estimate': 'Khung dự toán nội bộ',
  'User-provided proposed estimate': 'Khung dự toán đề xuất do người dùng cung cấp',
  'OSRM route distance + internal planning estimate': 'Khoảng cách OSRM kết hợp khung dự toán nội bộ',
  'OSRM/fallback distance + internal planning estimate': 'Dữ liệu tuyến đường và khung dự toán nội bộ',
  'OSRM/fallback distance + internal taxi estimate': 'Dữ liệu tuyến đường và khung dự toán taxi nội bộ',
  'Fallback route distance + internal public transport estimate': 'Quãng đường ước tính và khung dự toán vé nội bộ',
  'Direct walking cost': 'Chi phí đi bộ trực tiếp',
  'Explicitly marked free or included': 'Thông tin miễn phí hoặc đã bao gồm trong lịch trình',
  'Explicitly marked free': 'Thông tin miễn phí trong lịch trình'
};

export const displayPriceNote = note => Object.hasOwn(legacyPriceNotes, note) ? legacyPriceNotes[note] : note;
export const displayPriceSource = source => Object.hasOwn(sourceLabels, source) ? sourceLabels[source] : source;

export function toNumber(value) {
  if (typeof value !== 'number' && (typeof value !== 'string' || !value.trim())) return null;
  const number = Number(value);
  return Number.isFinite(number) ? number : null;
}

export function formatMoney(value) {
  const amount = toNumber(value);
  return amount === null ? 'Chưa xác định chi phí' : `${amount.toLocaleString('vi-VN')} VNĐ`;
}

export const formatPercent = value => `${value.toLocaleString('vi-VN', { maximumFractionDigits: 1 })}%`;

export function includesBothDirections(details) {
  const distances = details?.route_distances;
  return ['outbound', 'return'].every(direction =>
    ['osrm', 'estimate'].some(source => toNumber(distances?.[direction]?.[source]) > 0));
}

export function budgetGapMessages(summary, days) {
  const labels = Object.fromEntries(budgetCategories.map(category => [category.key, category.label]));
  const label = (day, text) => day != null ? `Ngày ${day} · ${text}` : text;
  const gaps = Array.isArray(summary.budget_gaps) ? summary.budget_gaps : [];
  if (gaps.length) {
    return [...new Set(gaps.filter(gap => gap?.message).map(gap =>
      label(gap.day, [labels[gap.category], gap.message].filter(Boolean).join(' · '))))];
  }
  return [...new Set(days.flatMap(day => [
    ...(day.timing?.missing_meals || []).map(meal => label(day.day, `Chưa xếp được ${meal}.`)),
    ...(day.timing?.unscheduled_activities || []).map(item => label(day.day, `Chưa xếp được ${item.location}.`))
  ]))];
}

export function describeBudget(summary, days = []) {
  const budget = toNumber(summary.budget);
  const total = toNumber(summary.estimated_total);
  const unknownCount = toNumber(summary.unknown_cost_count);
  const items = new Map();
  const incomplete = new Set(Array.isArray(summary.incomplete_categories) ? summary.incomplete_categories : []);
  for (const { key } of budgetCategories) {
    const amount = key === 'reserve' ? summary.reserve_amount : summary.breakdown?.[key];
    if (amount === null) incomplete.add(key);
  }
  for (const day of days) {
    for (const item of [...(day.activities || []), ...(day.shared_costs || [])]) {
      const key = budgetCategories.some(category => category.key === item.category && category.key !== 'reserve')
        ? item.category
        : 'other';
      const amount = toNumber(item.estimated_cost);
      const details = item.cost_details;
      const partial = details?.verification_status === 'partial_estimate';
      const unknown = (Object.hasOwn(item, 'estimated_cost') && amount === null) ||
        details?.verification_status === 'unknown';
      if (partial || unknown) incomplete.add(key);
      if (amount === null && !unknown && !details) continue;
      if (!items.has(key)) items.set(key, []);
      items.get(key).push({
        name: item.location && item.location !== 'Chưa xác định địa điểm'
          ? item.location
          : item.activity || 'Khoản chi',
        day: day.day,
        amount,
        details,
        partial,
        unknown
      });
    }
  }

  const hasComparison = budget !== null && total !== null;
  const exceeded = toNumber(summary.exceeded);
  const over = summary.within_budget === false || exceeded > 0 ||
    (hasComparison && total > budget);
  const completeFlag = summary.is_complete === true || (
    summary.is_complete === undefined && typeof summary.within_budget === 'boolean' && unknownCount === 0
  );
  const complete = completeFlag && summary.within_budget !== null &&
    !(unknownCount > 0) && !incomplete.size && hasComparison;
  const knownExcess = hasComparison && total > budget ? total - budget : null;
  const remaining = toNumber(summary.remaining) ?? (hasComparison ? Math.max(0, budget - total) : null);
  const balance = over ? (exceeded > 0 ? exceeded : knownExcess) : remaining;

  const groups = budgetCategories.map(category => {
    const reserve = category.key === 'reserve';
    const provided = reserve ? Object.hasOwn(summary, 'reserve_amount') : Object.hasOwn(summary.breakdown || {}, category.key);
    const amount = toNumber(reserve ? summary.reserve_amount : summary.breakdown?.[category.key]);
    const rowItems = items.get(category.key) || [];
    const partial = incomplete.has(category.key);
    const visible = partial || amount > 0 || (amount === null && (provided || rowItems.length > 0));
    const displayedAmount = partial && amount === 0 ? null : amount;
    const percent = displayedAmount === null || total === null ? null : total > 0 ? displayedAmount / total * 100 : 0;
    return { ...category, amount: displayedAmount, percent, visible, items: rowItems, partial };
  });
  const utilization = hasComparison && budget > 0 ? total / budget * 100 : null;
  return { budget, total, over, complete, balance, unknownCount, groups, utilization };
}

export function pricedSuggestions(optimization) {
  if (!Array.isArray(optimization.suggestions)) return [];
  return optimization.suggestions.filter(suggestion => {
    const current = toNumber(suggestion?.current_cost);
    const alternative = toNumber(suggestion?.alternative_cost);
    const savings = toNumber(suggestion?.estimated_savings);
    return typeof suggestion?.description === 'string' && Boolean(suggestion.description.trim()) &&
      current !== null && alternative !== null &&
      alternative >= 0 && current > alternative && savings > 0;
  });
}
