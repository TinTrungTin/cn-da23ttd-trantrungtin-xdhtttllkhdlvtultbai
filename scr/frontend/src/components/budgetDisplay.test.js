import assert from 'node:assert/strict';
import test from 'node:test';
import { budgetGapMessages, describeBudget, formatMoney, includesBothDirections, pricedSuggestions } from './budgetDisplay.js';

const complete = {
  budget: 1000000,
  estimated_total: 880000,
  reserve_amount: 80000,
  remaining: 120000,
  exceeded: 0,
  within_budget: true,
  is_complete: true,
  unknown_cost_count: 0,
  breakdown: { transport: 100000, accommodation: 0, food: 200000, sightseeing: 500000, other: 0 }
};

test('complete one-day budget preserves amounts and hides unused lodging and other costs', () => {
  const result = describeBudget(complete);
  assert.equal(result.complete, true);
  assert.equal(result.over, false);
  assert.equal(result.balance, 120000);
  assert.equal(result.total, 880000);
  assert.equal(result.utilization, 88);
  assert.deepEqual(result.groups.filter(group => group.visible).map(group => group.key),
    ['transport', 'food', 'sightseeing', 'reserve']);
});

test('known expenditure over budget takes priority over an incomplete conclusion', () => {
  const result = describeBudget({
    ...complete,
    estimated_total: 1200000,
    exceeded: 200000,
    remaining: 0,
    is_complete: false,
    within_budget: null,
    unknown_cost_count: 2
  });
  assert.equal(result.over, true);
  assert.equal(result.complete, false);
  assert.equal(result.balance, 200000);
  assert.equal(result.utilization, 120);
});

test('an incomplete budget still shows its provisional remaining amount with zero counted unknowns', () => {
  const result = describeBudget({ ...complete, is_complete: false, within_budget: null });
  assert.equal(result.complete, false);
  assert.equal(result.over, false);
  assert.equal(result.balance, 120000);
});

test('incomplete expense groups show unknown amounts separately from known partial amounts', () => {
  const result = describeBudget({
    ...complete,
    incomplete_categories: ['accommodation', 'food'],
    is_complete: false
  });
  const lodging = result.groups.find(group => group.key === 'accommodation');
  assert.equal(lodging.visible, true);
  assert.equal(lodging.amount, null);
  const food = result.groups.find(group => group.key === 'food');
  assert.equal(food.partial, true);
  assert.equal(food.amount, 200000);
  assert.equal(food.percent, 200000 / 880000 * 100);
  assert.equal(formatMoney(0), '0 VNĐ');
  assert.equal(formatMoney(null), 'Chưa xác định chi phí');

  const explicitUnknown = describeBudget({ ...complete, breakdown: { food: null } });
  assert.equal(explicitUnknown.complete, false);
  assert.equal(explicitUnknown.groups.find(group => group.key === 'food').visible, true);
});

test('old itineraries can identify unknown or partial cost groups from their activities', () => {
  const result = describeBudget(complete, [{
    day: 1,
    activities: [
      { category: 'accommodation', estimated_cost: null },
      { category: 'sightseeing', estimated_cost: 500000, cost_details: { verification_status: 'partial_estimate' } }
    ]
  }]);
  assert.equal(result.complete, false);
  assert.equal(result.groups.find(group => group.key === 'accommodation').visible, true);
  assert.equal(result.groups.find(group => group.key === 'sightseeing').partial, true);
});

test('a legacy summary without completeness evidence stays provisional', () => {
  assert.equal(describeBudget({ budget: 1000000, estimated_total: 880000, within_budget: true }).complete, false);
  const result = describeBudget({ budget: 1000000, estimated_total: 1200000 });
  assert.equal(result.over, true);
  assert.equal(result.balance, 200000);
});

test('optimization displays only priced savings, including a verified zero-cost alternative', () => {
  const priced = { description: 'Phương án đủ giá', current_cost: 400000, alternative_cost: 0, estimated_savings: 400000 };
  const advice = { description: 'Lời khuyên chung', current_cost: 400000, alternative_cost: null, estimated_savings: null };
  const samePrice = { description: 'Cùng giá', current_cost: 400000, alternative_cost: 400000, estimated_savings: 0 };
  assert.deepEqual(pricedSuggestions({ suggestions: [priced, advice, samePrice] }), [priced]);
  assert.deepEqual(pricedSuggestions({ suggestions: [advice] }), []);
});

test('round-trip label requires priced distance in both directions', () => {
  const route_distances = { outbound: { osrm: 120 }, return: { estimate: 127 } };
  assert.equal(includesBothDirections({ route_distances }), true);
  assert.equal(includesBothDirections({ route_distances: { ...route_distances, return: { osrm: 0 } } }), false);
  assert.equal(includesBothDirections(null), false);
});

test('budget details use explicit reasons and can explain older unscheduled meals', () => {
  const days = [{ day: 3, timing: { missing_meals: ['bữa tối'] } }];
  assert.deepEqual(budgetGapMessages({}, days), ['Ngày 3 · Chưa xếp được bữa tối.']);
  assert.deepEqual(budgetGapMessages({
    budget_gaps: [{ day: 3, category: 'food', message: 'Chưa có dự toán cho bữa tối.' }]
  }, days), ['Ngày 3 · Ăn uống · Chưa có dự toán cho bữa tối.']);
});
