export function hasCoordinates(point) {
  return [point?.lat, point?.lng].every(value =>
    (typeof value === 'number' || (typeof value === 'string' && value.trim())) &&
    Number.isFinite(Number(value))
  ) && Math.abs(Number(point.lat)) <= 90 && Math.abs(Number(point.lng)) <= 180;
}

function normalize(value) {
  return String(value || '').normalize('NFD').replace(/\p{M}/gu, '')
    .toLowerCase().replace(/đ/g, 'd').trim();
}

// Old results already in session storage may predate the backend map payload.
export function legacyMapStops(days) {
  const stops = [];
  for (const day of days) {
    let previous;
    for (const activity of day.activities || []) {
      if (activity.free_rest || normalize(activity.location) === 'nghi ngoi tu do' ||
          (!activity.location && !hasCoordinates(activity) &&
            (activity.is_rest || /^(nghi ngoi|nghi trua)$/.test(normalize(activity.activity))))) continue;
      const sameLocation = previous && (normalize(previous.location) === normalize(activity.location) ||
        (hasCoordinates(previous) && hasCoordinates(activity) &&
          Number(previous.lat) === Number(activity.lat) && Number(previous.lng) === Number(activity.lng)));
      if (sameLocation && (activity.is_rest ||
          /^(nghi ngoi( tai .+)?|nghi trua)$/.test(normalize(activity.activity)))) continue;
      previous = { ...activity, day: day.day, id: stops.length + 1,
        kind: ['departure', 'destination', 'return'].includes(activity.role) ? activity.role : activity.category };
      stops.push(previous);
    }
  }
  return stops;
}

function validPath(path, from, to) {
  if (!Array.isArray(path) || path.length < 2 || !path.every(pair =>
    Array.isArray(pair) && pair.length === 2 && hasCoordinates({ lat: pair[0], lng: pair[1] }))) return false;
  const km = (point, pair) => Math.hypot(point.lat - pair[0],
    (point.lng - pair[1]) * Math.cos(point.lat * Math.PI / 180)) * 111.2;
  const tolerance = Math.min(.5, Math.max(.03, km(from, [to.lat, to.lng]) * .25));
  return km(from, path[0]) <= tolerance && km(to, path.at(-1)) <= tolerance;
}

function mapped(stop) {
  return hasCoordinates(stop) && !stop.lodging_unresolved &&
    !['chua xac dinh dia diem', 'chua ro'].includes(normalize(stop.location));
}

export function mapScope(route, days, selectedDay, showDeparture) {
  const all = selectedDay === 'all';
  const inScope = day => all || String(day) === String(selectedDay);
  const sequence = route?.stops ?? legacyMapStops(days);
  const legs = (route?.legs || []).filter(leg => inScope(leg.day));
  // A morning transfer starts at the previous night's hotel.
  const origins = new Set(legs.filter(leg => leg.kind === 'local').map(leg => leg.from));
  const stops = sequence.filter(stop => inScope(stop.day) || origins.has(stop.id) ||
    (stop.arrival_day != null && inScope(stop.arrival_day)));
  const order = new Map(sequence.map((stop, index) => [stop.id, index]));
  const visible = stops.filter(stop => showDeparture || !['departure', 'return'].includes(stop.kind));
  const points = visible.filter(mapped).map((stop, index) => ({
    ...stop, lat: Number(stop.lat), lng: Number(stop.lng), number: index + 1
  }));
  const byId = new Map(points.map(point => [point.id, point]));
  const paths = legs.flatMap(leg => {
    const from = byId.get(leg.from);
    const to = byId.get(leg.to);
    if (!from || !to || order.get(to.id) <= order.get(from.id)) return [];
    if (sequence.slice(order.get(from.id) + 1, order.get(to.id)).some(stop => !mapped(stop))) return [];
    if (leg.source === 'osrm' && validPath(leg.geometry, from, to)) return [{ ...leg, positions: leg.geometry }];
    if (leg.source === 'estimate') return [{ ...leg, positions: [[from.lat, from.lng], [to.lat, to.lng]] }];
    return [];
  });
  return { points, paths, legs, missing: stops.filter(stop => !mapped(stop)).length,
    count: stops.length, hasDeparture: stops.some(stop => hasCoordinates(stop) &&
      ['departure', 'return'].includes(stop.kind)) };
}

export function groupMarkers(points, project, radius = 38) {
  const groups = [];
  for (const point of points) {
    const [x, y] = project(point);
    const group = groups.find(candidate => Math.hypot(x - candidate.x, y - candidate.y) < radius);
    if (group) group.points.push(point);
    else groups.push({ x, y, anchor: point, points: [point] });
  }
  return groups;
}

// Reserve the left zoom controls, marker radius and bottom attribution.
export function fitOptions(width, height) {
  return {
    paddingTopLeft: [Math.min(68, width / 4), Math.min(36, height / 4)],
    paddingBottomRight: [Math.min(36, width / 4), Math.min(48, height / 4)],
    maxZoom: 15,
    animate: false
  };
}
