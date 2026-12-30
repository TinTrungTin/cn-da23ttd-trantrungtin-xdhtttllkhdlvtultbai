import assert from 'node:assert/strict';
import test from 'node:test';
import { createPlanningRequest, hasPlanContent, planningTimeout } from './planningResult.js';

const plan = activities => ({ itinerary: { days: [1, 2, 3].map(day => ({ day, activities })) } });

test('empty days, missing days and placeholders do not open the result page', () => {
  assert.equal(hasPlanContent(plan([]), 3), false);
  assert.equal(hasPlanContent(plan([{ category: 'sightseeing', location: 'Bảo tàng' }]), 2), false);
  assert.equal(hasPlanContent(plan([{ category: 'food', location: 'Chưa xác định địa điểm' },
    { category: 'other', is_overnight: true }, { category: 'transport' }]), 3), false);
  assert.equal(hasPlanContent({}, 3), false);
});

test('mixed valid and malformed activities cannot reach the timeline', () => {
  const valid = { category: 'food', location: 'Chợ Đà Lạt' };
  for (const broken of [null, [], 'invalid']) {
    assert.equal(hasPlanContent(plan([valid, broken]), 3), false);
  }
});

test('a named visit can be displayed even when the map is unavailable', () => {
  assert.equal(hasPlanContent(plan([{ category: 'sightseeing', location: 'Bảo tàng', lat: null }]), '3'), true);
});

test('synchronous double submit starts one request and retry gets a fresh signal', () => {
  const request = createPlanningRequest();
  const first = request.start();
  assert.equal(request.start(), null);
  request.finish(first);
  assert.notEqual(request.start(), first);
  assert.ok(planningTimeout > 30000 && planningTimeout < 40000);
});

test('leaving cancels late responses without releasing a subsequent request', () => {
  const request = createPlanningRequest();
  const first = request.start();
  request.cancel();
  const second = request.start();
  request.finish(first);
  assert.equal(first.aborted, true);
  assert.equal(request.current(first), false);
  assert.equal(request.current(second), true);
  assert.equal(request.start(), null);
});
