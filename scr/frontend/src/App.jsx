
import React, { useEffect, useRef, useState } from 'react';

import {
  Routes,
  Route,
  Navigate,
  Outlet,
  Link,
  useLocation,
  useNavigate,
  useParams,
  useSearchParams
} from 'react-router-dom';

import { createPlanningRequest, hasPlanContent, planningTimeout, planningUnavailable } from './services/planningResult.js';
import { api, getApiErrorMessage } from './services/api';
import { clearAuthSession, readAuthSession, saveAuthSession } from './services/authSession';
import { activityDescription, activityTime, lodgingCostNote } from './components/activityDisplay.js';
import MapView from './components/MapView';
import BudgetSummary from './components/BudgetSummary';
import BudgetOptimization from './components/BudgetOptimization';
import { displayPriceNote, displayPriceSource, formatMoney as money, includesBothDirections } from './components/budgetDisplay';
import Login from './pages/Login';
import Register from './pages/Register';
import TravelIcon from './components/TravelIcon';
import { savedDate, transports, tripFacts, validateTrip } from './components/tripDisplay';
import Home from './components/Home';
import { Navbar, Footer } from './components/SiteChrome';

const prefs = [
  'Thiên nhiên', 'Ẩm thực', 'Văn hóa',
  'Mua sắm', 'Phiêu lưu', 'Nghỉ dưỡng'
];

const verificationLabels = {
  verified: 'Đã xác minh theo nguồn dữ liệu',
  unverified_estimate: 'Dự toán nội bộ chưa xác minh',
  explicit_free: 'Được ghi rõ là miễn phí',
  explicit_free_or_included: 'Được ghi rõ là miễn phí/đã bao gồm',
  deduplicated: 'Đã gộp để tránh tính trùng',
  unknown: 'Chưa xác định chi phí',
  partial_estimate: 'Dự toán phần có dữ liệu',
  zero_cost: 'Không phát sinh chi phí trực tiếp',
  included_in_lodging_stay: 'Đã gộp vào chi phí lưu trú',
  included_in_route_estimate: 'Đã gộp vào chi phí tuyến đường'
};

const sightseeingFeeLabels = {
  free: 'Miễn phí vào cửa',
  admission: 'Vé vào cửa',
  required_service: 'Dịch vụ bắt buộc',
  optional: 'Dịch vụ tùy chọn'
};

const unitLabels = {
  'VND/room/night': 'phòng/đêm',
  'VND/person/meal': 'người/bữa',
  'VND/person/boat-activity': 'người/lượt đi thuyền'
};

const mealLabels = {
  breakfast: 'Bữa sáng',
  lunch: 'Bữa trưa',
  dinner: 'Bữa tối',
  snack: 'Ăn nhẹ'
};

function ActivityCostDetails({ details }) {
  if (!details || typeof details !== 'object') return null;

  const rows = [
    details.category === 'sightseeing' && sightseeingFeeLabels[details.fee_kind] &&
      ['Loại phí', sightseeingFeeLabels[details.fee_kind]],
    details.category === 'sightseeing' && details.charges?.some(charge => charge.fee_kind === 'optional') &&
      ['Dịch vụ đã chọn', details.charges.filter(charge => charge.fee_kind === 'optional')
        .map(charge => `${charge.ticket_type} · ${money(charge.total)}`).join(', ')],
    details.destination && ['Địa phương áp dụng', details.destination],
    mealLabels[details.meal] && ['Bữa ăn', mealLabels[details.meal]],
    details.people != null && ['Số người', details.people],
    details.rooms != null && ['Số phòng', details.rooms],
    details.room_capacity != null && [
      details.room_capacity_assumed ? 'Sức chứa giả định/phòng' : 'Sức chứa/phòng',
      details.room_capacity
    ],
    details.nights != null && ['Số đêm', details.nights],
    details.formula && ['Công thức tính', details.formula],
    details.distance_km != null && [
      'Quãng đường tham khảo',
      `${details.distance_km} km`
    ],
    details.unit_price != null && [
      'Đơn giá tham khảo',
      `${money(details.unit_price)}${unitLabels[details.unit] ? `/${unitLabels[details.unit]}` : ''}`
    ],
    details.source && [
      'Nguồn/loại dữ liệu',
      displayPriceSource(details.source)
    ],
    details.verification_status && [
      'Trạng thái',
      verificationLabels[details.verification_status] ||
        'Cần xác nhận'
    ]
  ].filter(Boolean);

  if (!rows.length && !details.note) return null;
  return (
    <details className="activity-cost-details">
      <summary>Chi tiết dự toán</summary>
      <dl className="activity-cost-details-list">
        {rows.map(([label, value]) => (
          <div key={label}>
            <dt>{label}</dt>
            <dd>{value}</dd>
          </div>
        ))}
      </dl>
      {details.note && (
        <p className="activity-cost-details-note">{displayPriceNote(details.note)}</p>
      )}
    </details>
  );
}

// TRANG TẠO LỊCH TRÌNH
function Create({ draft }) {
  const nav = useNavigate();
  const { state, key } = useLocation();
  const previous = draft.current?.key === key ? draft.current : null;
  const [searchParams] = useSearchParams();

  useEffect(() => {
    if (state?.fromHome) window.scrollTo(0, 0);
  }, [state]);

  const [form, setForm] = useState(() => previous?.form ?? ({
    departure: '',
    destination: (searchParams.get('destination') || '').trim().slice(0, 100),
    days: 3,
    budget: '',
    people: 2,
    transport: '',
    departure_date: '',
    departure_time: '',
    return_time: '',
    preferences: []
  }));

  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [requestedServices, setRequestedServices] = useState(previous?.requestedServices || '');
  const [request] = useState(createPlanningRequest);
  useEffect(() => {
    const leave = () => {
      request.cancel();
      setLoading(false);
    };
    window.addEventListener('pagehide', leave);
    return () => {
      window.removeEventListener('pagehide', leave);
      request.cancel();
    };
  }, [request]);

  const set = (key, value) =>
    setForm(prev => ({ ...prev, [key]: value }));

  const [checked, setChecked] = useState(false);
  const errors = checked ? validateTrip(form, requestedServices) : {};
  const field = key => ({
    id: 'trip-' + key,
    'aria-invalid': Boolean(errors[key]),
    'aria-describedby': errors[key] ? 'error-' + key : undefined
  });
  const feedback = key => errors[key] && (
    <div className="invalid-feedback d-block" id={'error-' + key}>{errors[key]}</div>
  );

  async function submit(e) {
    e.preventDefault();
    setChecked(true);
    const invalid = Object.keys(validateTrip(form, requestedServices))[0];
    if (invalid) {
      document.getElementById('trip-' + invalid)?.focus();
      return;
    }
    const signal = request.start();
    if (!signal) return;
    draft.current = { key, form, requestedServices };
    setLoading(true);
    setError('');

    try {
      sessionStorage.removeItem('tripResult');
      const { data } = await api.post(
        '/api/itineraries/generate', {
          ...form,
          departure_date: form.departure_date || null,
          departure_time: form.departure_time || null,
          return_time: form.return_time || null,
          sightseeing_services: requestedServices.split(',').map(value => value.trim()).filter(Boolean)
        }, { signal, timeout: planningTimeout }
      );
      if (!request.current(signal)) return;
      if (!hasPlanContent(data, form.days)) {
        setError(planningUnavailable);
        return;
      }
      sessionStorage.setItem('tripResult', JSON.stringify(data));
      draft.current = null;
      nav('/result');
    } catch (err) {
      if (!request.current(signal)) return;
      const unavailable = !err.response || [429, 502, 503, 504].includes(err.response.status);
      setError(unavailable ? planningUnavailable : getApiErrorMessage(err));
    } finally {
      if (request.current(signal)) {
        request.finish(signal);
        setLoading(false);
      }
    }
  }

  return (
    <div className="container planner py-5">
      <h1>Tạo lịch trình du lịch</h1>
      <p className="text-muted">
        Chọn hành trình và ngân sách cho cả đoàn. Bạn có thể thêm sở thích bên dưới.
      </p>

      <form className="card p-4" noValidate onSubmit={submit} aria-busy={loading}>
        <fieldset disabled={loading}>
          <legend><TravelIcon name="route" /> Thông tin chuyến đi</legend>
          <div className="row g-3">
            {[
              ['departure', 'Điểm xuất phát', 'Ví dụ: Hà Nội'],
              ['destination', 'Điểm đến', 'Ví dụ: Ninh Bình']
            ].map(([key, label, hint]) => (
              <div className="col-md-6" key={key}>
                <label htmlFor={'trip-' + key} className="form-label">{label}</label>
                <input {...field(key)} className="form-control" placeholder={hint} required maxLength={100}
                  value={form[key]} onChange={e => set(key, e.target.value)} />
                {feedback(key)}
              </div>
            ))}
            {[['days', 'Số ngày', 7], ['people', 'Số người', 10]].map(([key, label, max]) => (
              <div className="col-6 col-md-3" key={key}>
                <label htmlFor={'trip-' + key} className="form-label">{label}</label>
                <input {...field(key)} className="form-control" type="number" min="1" max={max} required
                  value={form[key]} onChange={e => set(key, e.target.value === '' ? '' : Number(e.target.value))} />
                {feedback(key)}
              </div>
            ))}
            <div className="col-md-6">
              <label htmlFor="trip-budget" className="form-label">Ngân sách cả đoàn</label>
              <div className="input-group">
                <input {...field('budget')} inputMode="numeric" className="form-control" required
                  placeholder="Ví dụ: 5.000.000" maxLength={15}
                  value={form.budget === '' ? '' : form.budget.toLocaleString('vi-VN')}
                  onChange={e => {
                    const raw = e.target.value.replace(/\D/g, '');
                    set('budget', raw === '' ? '' : Number(raw));
                  }} />
                <span className="input-group-text">VNĐ</span>
              </div>
              {feedback('budget')}
            </div>
            <div className="col-12">
              <label htmlFor="trip-transport" className="form-label">Phương tiện</label>
              <select {...field('transport')} className="form-select" required value={form.transport}
                onChange={e => set('transport', e.target.value)}>
                <option value="" disabled>Chọn phương tiện di chuyển</option>
                {Object.entries(transports).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
              </select>
              {feedback('transport')}
            </div>
          </div>
        </fieldset>
        <fieldset disabled={loading} className="mt-4">
          <legend><TravelIcon name="sparkle" /> Sở thích và tùy chọn</legend>
          <div className="row g-3">
          <div className="col-12">
            <div className="preference-list">
              {prefs.map(p => (
                <label key={p}>
                  <input
                    type="checkbox"
                    className="form-check-input me-2"
                    checked={form.preferences.includes(p)}
                    onChange={e => set(
                      'preferences',
                      e.target.checked
                        ? [...form.preferences, p]
                        : form.preferences.filter(x => x !== p)
                    )}
                  />
                  {p}
                </label>
              ))}
            </div>
          </div>
          <div className="col-12">
            <label className="form-label" htmlFor="trip-sightseeing_services">Dịch vụ tham quan tùy chọn</label>
            <input
              {...field('sightseeing_services')}
              className="form-control"
              placeholder="Ví dụ: Xe trượt Datanla, Đi tàu Ga Đà Lạt"
              value={requestedServices}
              onChange={e => setRequestedServices(e.target.value)}
            />
            {feedback('sightseeing_services')}
          </div>
          <div className="col-12">
            <details>
              <summary>Ngày và giờ di chuyển (tùy chọn)</summary>
              <div className="row g-3 mt-1">
                {[
                  ['departure_date', 'Ngày khởi hành', 'date'],
                  ['departure_time', 'Giờ bắt đầu chặng đi', 'time'],
                  ['return_time', 'Giờ bắt đầu chặng về', 'time']
                ].map(([key, label, type]) => (
                  <div className="col-md-4" key={key}>
                    <label className="form-label" htmlFor={key}>{label}</label>
                    <input className="form-control" id={key} type={type}
                      value={form[key]} onChange={e => set(key, e.target.value)} />
                  </div>
                ))}
              </div>
            </details>
          </div>
        </div>

        </fieldset>
        {error && (
          <div className="alert alert-danger mt-3" role="alert">{error}</div>
        )}

        <button className="btn btn-warning btn-lg mt-4" disabled={loading} aria-live="polite">
          {loading ? 'Đang tạo lịch trình...' : error ? 'Thử lại' : 'Tạo lịch trình bằng AI'}
        </button>
      </form>
    </div>
  );
}

function IntercityTime({ activity, timing, day }) {
  const direction = activity.intercity_direction;
  if (!direction) return null;
  const leg = timing?.[direction];
  const arrival = leg?.arrival_time || activity.end_time;
  const arrivalDay = leg?.arrival_day || activity.end_day || (activity.ends_next_day ? day + 1 : day);
  const dinner = leg?.dinner;
  return (
    <>
      <p className="mb-1 small">
        Khởi hành {leg?.departure_time || activity.time || 'chưa xác định'}
        {' · '}Dự kiến đến {arrival || 'chưa xác định'}
        {arrival && arrivalDay !== day && ` (ngày ${arrivalDay})`}
        {leg?.break_minutes > 0 && (dinner?.on_road
          ? ` · Dừng ${leg.break_minutes} phút dọc đường, gồm bữa tối`
          : ` · Gồm ${leg.break_minutes} phút nghỉ dọc đường`)}
      </p>
      {dinner && (
        <p className="mb-1 small">
          {dinner.time}–{dinner.end_time} · {dinner.on_road ? 'Ăn tối dọc đường' : 'Ăn tối sau khi đến nơi'}
          {' · '}{money(dinner.estimated_cost)} · Chưa xác định quán
        </p>
      )}
    </>
  );
}

function activityCostLabel(activity, roundTripPriced) {
  if (activity.cost_details?.verification_status === 'included_in_route_estimate') {
    return activity.intercity_direction === 'return' && roundTripPriced
      ? 'Chi phí chiều về đã gộp vào dự toán hai chiều.'
      : 'Chi phí đã gộp vào dự toán di chuyển.';
  }
  const freeVisit = activity.category === 'sightseeing' && activity.cost_details?.fee_kind === 'free' &&
    activity.estimated_cost === 0 && activity.cost_details?.verification_status !== 'partial_estimate';
  const cost = freeVisit ? 'Miễn phí' : money(activity.estimated_cost);
  if (activity.estimated_cost == null) return cost;
  return includesBothDirections(activity.cost_details)
    ? `Chi phí di chuyển dự kiến (gồm chiều đi và chiều về): ${cost}`
    : `Chi phí dự kiến: ${cost}`;
}

const activityTypes = {
  sightseeing: ['Tham quan', 'pin'], food: ['Ăn uống', 'meal'],
  accommodation: ['Lưu trú', 'bed'], transport: ['Di chuyển', 'route'],
  rest: ['Nghỉ ngơi', 'bed'], other: ['Hoạt động', 'sparkle']
};

function ActivityHeading({ activity }) {
  const kind = activity.is_rest || activity.is_overnight ? 'rest' : activity.category;
  const [label, icon] = activityTypes[kind] || activityTypes.other;
  return (
    <>
      <span className={'timeline-dot dot-' + kind}><TravelIcon name={icon} size={17} /></span>
      <div className="activity-meta"><strong>{activityTime(activity)}</strong> · {label}</div>
      <h3>{activity.location}</h3>
      {['food', 'sightseeing', 'accommodation'].includes(kind) &&
        (activity.lat == null || activity.lng == null) &&
        <small className="notice">Chưa xác minh tọa độ</small>}
    </>
  );
}

function TripContent({ data }) {
  const itinerary = data.itinerary;
  const days = itinerary.days || [];
  const [selectedDay, setSelectedDay] = useState('all');
  const roundTripPriced = days.some(day => [...(day.activities || []), ...(day.shared_costs || [])]
    .some(item => includesBothDirections(item.cost_details)));
  const lastDay = days.at(-1);
  const hasCheckout = (lastDay?.activities || []).some(activity => activity.is_checkout ||
    /trả phòng|check[- ]?out/i.test(activity.activity || ''));
  const hasStay = days.some(day => (day.activities || []).some(activity =>
    activity.category === 'accommodation' && (day !== lastDay || activity.cost_details?.nights > 0)));
  const missingIntercity = (itinerary.trip_route?.legs || []).filter(leg =>
    ['outbound', 'return'].includes(leg.kind) && !itinerary.intercity_timing?.[leg.kind]?.departure_time &&
    !days.some(day => (day.activities || []).some(activity => activity.intercity_direction === leg.kind)));
  const timingIssues = {
    opening_hours: 'ngoài giờ mở cửa', insufficient_time: 'không đủ thời gian',
    fixed_time_conflict: 'xung đột giờ cố định'
  };
  const gaps = itinerary.trip_route?.total?.unknown_legs;
  return (
    <>
      <p className="trip-facts">{itinerary.departure && <>{itinerary.departure} → </>}
        {itinerary.destination} · {tripFacts(itinerary)}
        <span>{data.mode === 'ai' ? 'Gemini AI' : data.mode === 'demo' ? 'Lịch dự phòng' : 'Chưa rõ nguồn'}</span>
      </p>
      {data.mode === 'demo' && <p role="status">Lịch tham khảo được lập từ dữ liệu điểm đến hiện có.</p>}
      {gaps > 0 && <p className="alert alert-warning">Còn {gaps} chặng chưa xác định. Hãy kiểm tra thời gian di chuyển.</p>}
      {itinerary.timing_validation?.outside_trip > 0 &&
        <p className="alert alert-warning">Giờ đến vượt số ngày đã chọn.</p>}
      {!itinerary.budget_summary && data.warnings?.filter(warning =>
        warning.includes('vượt ngân sách') || warning.includes('chưa xác định được chi phí')
      ).map((warning, i) => <p className="alert alert-warning" key={i}>{warning}</p>)}
      <BudgetSummary summary={itinerary.budget_summary} days={days} />
      <nav id="day-nav" className="day-nav" aria-label="Xem nhanh lịch trình">
        {days.map(day => <a key={day.day} href={'#day-' + day.day}
          aria-current={selectedDay === String(day.day) ? 'true' : undefined}
          onClick={() => setSelectedDay(String(day.day))}>Ngày {day.day}</a>)}
        <a href="#trip-map"><TravelIcon name="map" size={18} /> Bản đồ</a>
      </nav>
      <div className="row g-4">
        <div className="col-lg-7">
          {days.map(day => (
            <section className="card day-card mb-3" id={'day-' + day.day} key={day.day}>
              <h2 className="card-header h5 fw-bold">
                Ngày {day.day}{day.date && ' · ' + day.date.split('-').reverse().join('/')}
              </h2>
              <div className="card-body">
                {(day.shared_costs || []).filter(item => !item.return_dinner && item.estimated_cost !== 0).map(item => (
                  <div className="mb-3" key={item.category}>
                    <strong>Chi phí di chuyển chung{includesBothDirections(item.cost_details) && ' (gồm chiều đi và chiều về)'}
                      {' · '}{money(item.estimated_cost)}</strong>
                    <ActivityCostDetails details={item.cost_details} />
                  </div>
                ))}
                {missingIntercity.filter(leg => leg.day === day.day).map(leg => (
                  <p className="alert alert-warning" key={leg.kind}>
                    Chưa xác định giờ khởi hành và giờ đến cho chặng {leg.kind === 'outbound' ? 'chiều đi' : 'chiều về'}.
                  </p>
                ))}
                {day === lastDay && (itinerary.timing_validation?.missing_checkout || (hasStay && !hasCheckout)) &&
                  <p className="alert alert-warning">Chưa xếp giờ trả phòng vào ngày cuối. Cần xác nhận với nơi lưu trú.</p>}
                {day === lastDay && itinerary.timing_validation?.missing_checkin &&
                  <p className="alert alert-warning">Chưa xếp được giờ nhận phòng.</p>}
                {day.timing?.unscheduled_activities?.some(item => !item.intercity_direction) && (
                  <p className="small text-muted">
                    Chưa xếp được {Array.from(new Set(day.timing.unscheduled_activities
                      .filter(item => !item.intercity_direction)
                      .map(item => item.location + ' (' + (timingIssues[item.reason] || 'thiếu khung giờ') + ')'))).join(', ')}.
                  </p>
                )}
                {day.timing?.missing_meals?.length > 0 &&
                  <p className="notice">Chưa xếp được {day.timing.missing_meals.map(meal => mealLabels[meal] || meal).join(', ')}.</p>}
                {(day.activities || []).map((activity, i) => (
                  <div className="activity" key={i}>
                    <ActivityHeading activity={activity} />
                    {activityDescription(activity) !== activity.location &&
                      <p className="mb-1">{activityDescription(activity)}</p>}
                    {activity.address && activity.address !== activity.location &&
                      <p className="small text-muted mb-1">{activity.address}</p>}
                    <IntercityTime activity={activity} timing={itinerary?.intercity_timing} day={day.day} />
                    {(activity.opening_hours_status === 'unverified' ||
                      (activity.category === 'sightseeing' && !activity.opening_hours_status)) && (
                      <p className="small text-muted mb-1">Chưa xác minh được giờ mở cửa vào khung giờ đã xếp.</p>
                    )}

                    <small className="text-muted">
                      {lodgingCostNote(activity) || activityCostLabel(activity, roundTripPriced)}
                    </small>
                    {!lodgingCostNote(activity) && <ActivityCostDetails details={activity.cost_details} />}
                  </div>
                ))}
              </div>
              <div className="day-links">
                <a href="#day-nav">Chọn ngày</a>
                <a href="#trip-map" onClick={() => setSelectedDay(String(day.day))}>Bản đồ ngày {day.day} →</a>
              </div>
            </section>
          ))}
        </div>

        <div className="col-lg-5">
          <div
            className="card p-3 map-card" id="trip-map"
          >
            <MapView
              route={itinerary?.trip_route}
              days={days}
              selectedDay={selectedDay}
              onDayChange={setSelectedDay}
              roundTripPriced={roundTripPriced}
            />
            <a className="mt-2" href={selectedDay === 'all' ? '#day-nav' : '#day-' + selectedDay}>
              ↑ Xem lịch trình {selectedDay !== 'all' && 'ngày ' + selectedDay}
            </a>
          </div>
        </div>
      </div>
      <BudgetOptimization optimization={itinerary?.budget_optimization} />
    </>
  );
}

// TRANG KẾT QUẢ AI
function Result({ session }) {
  const nav = useNavigate();

  const [data] = useState(() => {
    try {
      return JSON.parse(sessionStorage.getItem('tripResult'));
    } catch {
      return null;
    }
  });

  const [saving, setSaving] = useState(false);
  const [msg, setMsg] = useState('');
  const [savedId, setSavedId] = useState(null);

  if (!data?.itinerary) {
    return (
      <div className="container py-5">
        Chưa có lịch trình. <Link to="/create">Tạo chuyến đi</Link>
      </div>
    );
  }

  async function save() {
    if (!session) {
      nav('/login', { state: { fromResult: true } });
      return;
    }
    setSaving(true);
    setMsg('');

    try {
      const response = await api.post('/api/trips/save', data);
      setSavedId(response.data.id);
      setMsg('Đã lưu lịch trình thành công!');
    } catch (err) {
      setMsg('Không lưu được: ' +
        getApiErrorMessage(err));
    } finally {
      setSaving(false);
    }
  }

  return (
    <div className="container py-5">
      <div className="d-flex flex-wrap justify-content-between gap-2 mb-3">
        <div>
          <h1>Lịch trình {data.itinerary.destination}</h1>
          {!data.itinerary.budget_summary && <p>Chi phí ước tính {money(data.itinerary.total_estimated_cost)}</p>}
        </div>

        <div className="d-flex flex-wrap gap-2 align-items-start">
          <button
            className="btn btn-outline-primary"
            onClick={() => nav('/create')}
          >
            Tạo lại
          </button>

          <button
            className="btn btn-warning"
            disabled={saving || savedId !== null}
            onClick={save}
          >
            {saving ? 'Đang lưu...' :
              savedId !== null ? 'Đã lưu' : session ? 'Lưu lịch trình' : 'Đăng nhập để lưu'}
          </button>

          {savedId !== null && (
            <Link
              className="btn btn-success"
              to={`/trips/${savedId}`}
            >
              Xem lịch trình đã lưu
            </Link>
          )}
        </div>
      </div>

      {msg && <div role="status" className={savedId ? 'alert alert-success' : 'alert alert-danger'}>{msg}</div>}

      <TripContent data={data} />
    </div>
  );
}

// TRANG DANH SÁCH LỊCH TRÌNH ĐÃ LƯU
function SavedTrips() {
  const [notice, setNotice] = useState(null);
  const [deleting, setDeleting] = useState(null);
  const [trips, setTrips] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');

  useEffect(() => {
    let active = true;

    async function loadTrips() {
      try {
        const response = await api.get('/api/trips');
        if (active) setTrips(response.data);
      } catch (err) {
        if (active) {
          setError(getApiErrorMessage(err));
        }
      } finally {
        if (active) setLoading(false);
      }
    }

    loadTrips();

    return () => { active = false; };
  }, []);
// Hàm xóa lịch trình đã lưu
  async function deleteTrip(id) {
    const confirmDelete = window.confirm(
      "Bạn có chắc chắn muốn xóa lịch trình này không?"
    );

    if (!confirmDelete || deleting !== null) return;
    setDeleting(id);
    setNotice(null);

    try {
      await api.delete(`/api/trips/${id}`);

      setTrips(prevTrips =>
        prevTrips.filter(trip => trip.id !== id)
      );

      setNotice({ type: 'success', text: 'Đã xóa lịch trình.' });
    } catch (error) {
      setNotice({ type: 'danger', text: getApiErrorMessage(error) });
    } finally {
      setDeleting(null);
    }
  }

  return (
    <div className="container py-5">
      <div className="d-flex flex-wrap gap-3 justify-content-between align-items-center mb-4">
        <h1>Lịch trình đã lưu</h1>
        <Link to="/create" className="btn btn-primary">
          + Tạo lịch trình mới
        </Link>
      </div>

      {notice && <div role="status" className={'alert alert-' + notice.type}>{notice.text}</div>}
      {loading && <p role="status">Đang tải danh sách lịch trình...</p>}

      {error && (
        <div className="alert alert-danger">
          Không tải được danh sách: {error}
        </div>
      )}

      {!loading && !error && trips.length === 0 && (
        <div className="alert alert-info">
          Bạn chưa lưu lịch trình nào.
        </div>
      )}

      <div className="row g-3">
        {trips.map(trip => (
          <div className="col-md-6 col-lg-4" key={trip.id}>
            <div className="card saved-card h-100">
              <div className="card-body">
                <h2 className="h5 fw-bold"><TravelIcon name="pin" size={20} /> {trip.destination}</h2>
                {trip.departure && <p className="mb-1">Từ {trip.departure}</p>}
                <p className="text-muted mb-2">{tripFacts(trip)}</p>
                <p className="fw-bold">{trip.is_complete ? 'Dự toán' : 'Chi phí đã biết'} · {money(trip.estimated_total)}</p>

                <p className="text-muted">
                  Ngày lưu:{' '}
                  {savedDate(trip.created_at)}
                </p>

                <Link
                  to={`/trips/${trip.id}`}
                  className="btn btn-primary"
                >
                  Xem chi tiết →
                </Link>
                <button type="button" className="btn btn-outline-danger ms-2"
                  disabled={deleting !== null} onClick={() => deleteTrip(trip.id)}>
                  {deleting === trip.id ? 'Đang xóa…' : 'Xóa'}
                </button>
              </div>
            </div>
          </div>
        ))}
      </div>
    </div>
  );
}

// TRANG CHI TIẾT LỊCH TRÌNH ĐÃ LƯU
function SavedTripDetail() {
  const { id } = useParams();

  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');

  useEffect(() => {
    let active = true;

    async function loadDetail() {
      setLoading(true);
      setError('');

      try {
        const response = await api.get(`/api/trips/${id}`);
        if (active) setData(response.data);
      } catch (err) {
        if (active) {
          setError(getApiErrorMessage(err));
        }
      } finally {
        if (active) setLoading(false);
      }
    }

    loadDetail();

    return () => { active = false; };
  }, [id]);

  if (loading) {
    return (
      <div className="container py-5">
        Đang tải chi tiết lịch trình...
      </div>
    );
  }

  if (error || !data?.itinerary) {
    return (
      <div className="container py-5">
        <div className="alert alert-danger">
          {error || 'Dữ liệu lịch trình không hợp lệ.'}
        </div>
        <Link to="/trips" className="btn btn-secondary">
          Quay lại danh sách
        </Link>
      </div>
    );
  }

  return (
    <div className="container py-5">
      <Link to="/trips" className="btn btn-outline-secondary mb-4">
        ← Quay lại danh sách
      </Link>

      <div className="mb-4">
        <h1>Chi tiết lịch trình {data.itinerary.destination}</h1>

        {!data.itinerary.budget_summary && (
          <p>
            <strong>Tổng chi phí dự kiến:</strong>{' '}
            {money(data.itinerary.total_estimated_cost)}
          </p>
        )}
      </div>

      <TripContent data={data} />
    </div>
  );
}

// ĐIỀU HƯỚNG WEBSITE
export default function App() {
  const navigate = useNavigate();
  const draft = useRef(null);
  const { pathname } = useLocation();
  useEffect(() => { window.scrollTo(0, 0); }, [pathname]);
  const [session, setSession] = useState(() => readAuthSession(sessionStorage));
  const [expired, setExpired] = useState(false);

  useEffect(() => {
    function expire() {
      draft.current = null;
      clearAuthSession(sessionStorage);
      setExpired(true);
      setSession(null);
      if (!pathname.startsWith('/trips')) navigate('/login', { replace: true, state: { expired: true } });
    }
    window.addEventListener('session-expired', expire);
    return () => window.removeEventListener('session-expired', expire);
  }, [navigate, pathname]);

  useEffect(() => {
    const restoreSession = event => {
      if (event.persisted) setSession(readAuthSession(sessionStorage));
    };
    window.addEventListener('pageshow', restoreSession);
    return () => window.removeEventListener('pageshow', restoreSession);
  }, []);

  function handleLogin(data) {
    draft.current = null;
    setExpired(false);
    setSession(saveAuthSession(sessionStorage, data));
  }

  function handleLogout() {
    draft.current = null;
    clearAuthSession(sessionStorage);
    setSession(null);
    navigate('/', { replace: true });
  }

  return (
    <>
      
      <Navbar session={session} onLogout={handleLogout} />

      <main className="flex-grow-1">
        <Routes>
          <Route path="/login" element={<Login onLogin={handleLogin} />} />
          <Route path="/register" element={<Register />} />
          <Route path="/" element={<Home />} />
          <Route path="/create" element={<Create draft={draft} />} />
          <Route path="/result" element={<Result session={session} />} />
          <Route element={session ? <Outlet /> : <Navigate to={expired ? '/login' : '/'} state={{ expired }} replace />}>
            <Route path="/trips" element={<SavedTrips />} />
            <Route path="/trips/:id" element={<SavedTripDetail />} />
          </Route>
          <Route path="*" element={<Home />} />
        </Routes>
      </main>

      <Footer />
    </>
  );
}
