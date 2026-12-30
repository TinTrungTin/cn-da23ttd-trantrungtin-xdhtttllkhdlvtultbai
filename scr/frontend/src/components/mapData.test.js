import assert from 'node:assert/strict';
import test from 'node:test';
import { fitOptions, groupMarkers, mapScope } from './mapData.js';

test('day two includes the previous hotel for its morning leg only', () => {
  const stops = [
    { id: 1, day: 1, kind: 'food', lat: 10, lng: 106 },
    { id: 2, day: 1, is_overnight: true, kind: 'accommodation', lat: 10.1, lng: 106 },
    { id: 3, day: 2, kind: 'food', lat: 10.2, lng: 106 }
  ];
  const route = { stops, legs: [{ from: 2, to: 3, day: 2, kind: 'local', source: 'estimate' }] };
  const day = mapScope(route, [], '2', false);
  assert.deepEqual(day.points.map(p => p.id), [2, 3]);
  assert.equal(day.paths.length, 1);
  assert.equal(mapScope(route, [], '3', true).points.length, 0);
  assert.equal(mapScope(route, [], 'all', true).points.length, 3);
});

test('broken, reversed and distant geometry never reaches Leaflet', () => {
  const stops = [{ id: 1, day: 1, lat: 10, lng: 106 }, { id: 2, day: 1, lat: 11, lng: 106 }];
  for (const geometry of [[[10, 106], null], [[11, 106], [10, 106]], [[0, 0], [11, 106]]]) {
    const legs = [{ day: 1, source: 'osrm', from: 1, to: 2, geometry }];
    assert.deepEqual(mapScope({ stops, legs }, [], 'all', true).paths, []);
  }
});

test('a saved shortcut cannot bypass an unresolved lodging stop', () => {
  const stops = [{ id: 1, lat: 10, lng: 106 }, { id: 2, lat: 10, lng: 106, lodging_unresolved: true },
    { id: 3, lat: 11, lng: 106 }];
  const scope = mapScope({ stops, legs: [{ from: 1, to: 3, source: 'estimate' }] }, [], 'all', true);
  assert.equal(scope.missing, 1);
  assert.deepEqual(scope.paths, []);
});

test('old itinerary merges a meal and its rest and numbers only mapped stops', () => {
  const scope = mapScope(null, [{ day: 1, activities: [
    { location: 'Quán ăn', category: 'food', lat: 10, lng: 106 },
    { location: 'Quán ăn', category: 'other', activity: 'Nghỉ ngơi', lat: 10, lng: 106.0002 },
    { location: 'Chưa rõ', lat: '', lng: '' },
    { location: 'Bảo tàng', category: 'sightseeing', lat: 10.1, lng: 106.1 }
  ] }], 'all', false);
  assert.equal(scope.missing, 1);
  assert.deepEqual(scope.points.map(point => [point.number, point.location]), [[1, 'Quán ăn'], [2, 'Bảo tàng']]);
  assert.deepEqual(scope.paths, []);
});

test('markers overlapping in screen pixels share a popup and preserve all stop numbers', () => {
  const points = [{ number: 1, x: 0 }, { number: 3, x: 0 }, { number: 2, x: 24 }, { number: 4, x: 60 }];
  const group = scale => groupMarkers(points, point => [scale * point.x, 0]);
  assert.deepEqual(group(1).map(group => group.points.map(point => point.number)), [[1, 3, 2], [4]]);
  assert.deepEqual(group(2).map(group => group.points.map(point => point.number)), [[1, 3], [2], [4]]);
});

test('day and departure toggles only reveal corresponding routes and never bridge a gap', () => {
  const stop = (id, day, kind, extra) => ({ id, day, kind, lat: 10 + id / 10, lng: 106, ...extra });
  const route = { stops: [stop(1, 1, 'departure'), stop(2, 1, 'destination', { arrival_day: 2 }),
    stop(3, 2, 'food', { lat: null }), stop(4, 2, 'sightseeing'), stop(5, 2, 'return')],
  legs: [
    { from: 1, to: 2, day: 1, kind: 'outbound', source: 'osrm', geometry: [[10.1, 106], [10.2, 106]] },
    { from: 2, to: 3, day: 2, kind: 'local', source: 'unknown' },
    { from: 3, to: 4, day: 2, kind: 'local', source: 'unknown' },
    { from: 4, to: 5, day: 2, kind: 'return', source: 'estimate' }
  ] };
  assert.deepEqual(mapScope(route, [], '1', true).paths.map(leg => leg.kind), ['outbound']);
  assert.deepEqual(mapScope(route, [], '2', true).paths.map(leg => leg.kind), ['return']);
  assert.deepEqual(mapScope(route, [], '2', false).points.map(point => [point.id, point.number]), [[2, 1], [4, 2]]);
  assert.deepEqual(mapScope(route, [], 'all', false).paths, []);
});

test('free rest creates neither a marker nor a missing stop', () => {
  const days = [{ day: 1, activities: [
    { location: 'Quán ăn', lat: 10, lng: 106 },
    { location: 'Nghỉ ngơi tự do', free_rest: true, is_rest: true },
    { location: 'Bảo tàng', lat: 10.1, lng: 106.1 }
  ] }];
  const scope = mapScope(null, days, 'all', true);
  assert.equal(scope.count, 2);
  assert.equal(scope.missing, 0);
  assert.deepEqual(scope.points.map(p => p.number), [1, 2]);
});

test('viewport padding leaves space for zoom controls and attribution at mobile widths', () => {
  for (const width of [240, 320, 390, 768, 1024, 1280, 1440]) {
    const { paddingTopLeft: [left, top], paddingBottomRight: [right, bottom], maxZoom, animate } =
      fitOptions(width, 200);
    assert.ok(left >= 60 && right >= 18 && top >= 18 && bottom >= 36);
    assert.ok(left + right < width && top + bottom < 200);
    assert.equal(maxZoom, 15);
    assert.equal(animate, false);
  }
});

test('single stop, empty day and all days preserve the same route without bridging a gap', () => {
  const route = {
    stops: [
      { id: 1, day: 1, lat: 10, lng: 106, kind: 'departure' },
      { id: 2, day: 1, lat: 11, lng: 107 },
      { id: 3, day: 2, lat: null, lng: null },
      { id: 4, day: 3, lat: 12, lng: 108 }
    ],
    legs: [{ kind: 'local', source: 'estimate', day: 3, from: 2, to: 4 }]
  };
  const original = structuredClone(route);
  assert.deepEqual(mapScope(route, [], '1', false).points.map(p => p.id), [2]);
  assert.equal(mapScope(route, [], '2', false).points.length, 0);
  assert.equal(mapScope(route, [], 'all', true).points.length, 3);
  assert.deepEqual(mapScope(route, [], 'all', true).paths, []);
  assert.deepEqual(route, original);
});
