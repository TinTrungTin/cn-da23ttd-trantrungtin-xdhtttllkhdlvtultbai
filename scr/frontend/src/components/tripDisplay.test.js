import test from 'node:test';
import assert from 'node:assert/strict';
import { savedDate, tripFacts, validateTrip } from './tripDisplay.js';

test('saved UTC timestamp with or without offset shows Vietnam time', () => {
  assert.equal(savedDate('2026-12-26T01:00:00'), savedDate('2026-12-26T08:00:00+07:00'));
  assert.equal(savedDate(null), 'Chưa xác định');
});

const form = { departure: 'Huế', destination: 'Đà Nẵng', days: 7, people: 2, budget: 10000000, transport: 'driving' };

test('form reports every invalid field in focus order', () => {
  assert.deepEqual(Object.keys(validateTrip({
    departure: ' ', destination: '12', days: 8, people: 0, budget: 99999, transport: ''
  }, 'a')), ['departure', 'destination', 'days', 'people', 'budget', 'transport', 'sightseeing_services']);
});

test('valid travel inputs respect API limits', () => {
  assert.deepEqual(validateTrip({ ...form, budget: 100000, people: 1 }), {});
  assert.deepEqual(validateTrip({ ...form, budget: 1000000000, people: 10 }, 'Vé tàu, Vé cáp treo'), {});
  assert.ok(validateTrip(form, Array(11).fill('Vé tàu').join(',')).sightseeing_services);
  assert.ok(validateTrip({ ...form, days: 1.5 }).days);
});

test('preview and result use the same labels and omit absent legacy values', () => {
  assert.equal(tripFacts(form), '7 ngày · 2 người · Ô tô');
  assert.equal(tripFacts({ ...form, days: Array(7) }), tripFacts(form));
  assert.equal(tripFacts({ days: [{}], transport: 'unknown' }), '1 ngày');
});
