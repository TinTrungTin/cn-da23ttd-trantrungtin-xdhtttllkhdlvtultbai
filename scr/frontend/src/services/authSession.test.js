import assert from 'node:assert/strict';
import test from 'node:test';
import { clearAuthSession, readAuthSession, saveAuthSession } from './authSession.js';

function makeStorage(initial = {}) {
  const values = new Map(Object.entries(initial));
  return {
    getItem: key => values.get(key) ?? null,
    setItem: (key, value) => values.set(key, String(value)),
    removeItem: key => values.delete(key)
  };
}

test('logout clears authentication and the cached itinerary while preserving unrelated session data', () => {
  const storage = makeStorage({
    access_token: 'old-token',
    trip_user: JSON.stringify({ id: 5 }),
    tripResult: 'cached itinerary',
    preference: 'vi'
  });
  assert.deepEqual(readAuthSession(storage), { user: { id: 5 } });
  clearAuthSession(storage);
  assert.equal(readAuthSession(storage), null);
  for (const key of ['access_token', 'trip_user', 'tripResult']) {
    assert.equal(storage.getItem(key), null);
  }
  assert.equal(storage.getItem('preference'), 'vi');
});

test('a stored profile alone grants no session and an older token-only session can still log out', () => {
  const storage = makeStorage({ trip_user: JSON.stringify({ id: 5 }) });
  assert.equal(readAuthSession(storage), null);
  storage.setItem('access_token', 'old-token');
  storage.setItem('trip_user', 'invalid profile JSON');
  assert.deepEqual(readAuthSession(storage), { user: null });
  clearAuthSession(storage);
  assert.equal(readAuthSession(storage), null);
});

test('logging in after logout uses the new token and account switches clear cached itineraries', () => {
  const storage = makeStorage({ tripResult: 'anonymous itinerary' });
  const first = { id: 5, full_name: 'Tài khoản 1' };
  assert.deepEqual(saveAuthSession(storage, { access_token: 'first-token', user: first }), { user: first });
  assert.equal(storage.getItem('tripResult'), 'anonymous itinerary');
  const second = { id: 6, full_name: 'Tài khoản 2' };
  saveAuthSession(storage, { access_token: 'second-token', user: second });
  assert.equal(storage.getItem('tripResult'), null);
  clearAuthSession(storage);
  saveAuthSession(storage, { access_token: 'new-token', user: first });
  assert.equal(storage.getItem('access_token'), 'new-token');
  assert.deepEqual(readAuthSession(storage), { user: first });
});
