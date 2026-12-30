import assert from 'node:assert/strict';
import test from 'node:test';
import { activityDescription, activityTime, lodgingCostNote } from './activityDisplay.js';

const stay = Object.freeze({
  activity: 'Lưu trú', time: '18:45', end_time: '19:30',
  is_overnight: true, charged_at_checkin: true, estimated_cost: 0
});

test('overnight rows and map stops show only arrival and the check-in note', () => {
  for (const item of [stay, { ...stay, kind: 'accommodation' }]) {
    assert.equal(activityTime(item), '18:45');
    assert.equal(activityDescription(item), 'Về khách sạn nghỉ ngơi qua đêm.');
    assert.equal(lodgingCostNote(item), 'Chi phí lưu trú đã được tính khi nhận phòng.');
  }
  assert.equal(stay.end_time, '19:30');
  assert.equal(lodgingCostNote({ ...stay, charged_at_checkin: false }), null);
});

test('ordinary activities retain both times and their descriptions even at zero cost', () => {
  for (const activity of ['Nhận phòng', 'Nghỉ trưa', 'Ăn tối', 'Tham quan', 'Trả phòng', 'Lưu trú']) {
    const item = { ...stay, is_overnight: false, activity };
    assert.equal(activityTime(item), '18:45–19:30');
    assert.equal(activityDescription(item), activity);
    assert.equal(lodgingCostNote(item), null);
  }
});

test('overnight descriptions distinguish homestays and unresolved accommodation', () => {
  assert.equal(activityDescription({ ...stay, location: 'Homestay Mẫu' }), 'Về nơi lưu trú nghỉ ngơi qua đêm.');
  assert.equal(activityDescription({ ...stay, lodging_unresolved: true }), 'Về nơi lưu trú nghỉ ngơi.');
});
