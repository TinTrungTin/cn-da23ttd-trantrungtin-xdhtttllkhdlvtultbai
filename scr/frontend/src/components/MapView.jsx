import React, { useLayoutEffect, useRef, useMemo, useState } from 'react';
import { MapContainer, Marker, Polyline, Popup, TileLayer, useMap, useMapEvents } from 'react-leaflet';
import L from 'leaflet';
import 'leaflet/dist/leaflet.css';

import { activityDescription, activityTime, lodgingCostNote } from './activityDisplay.js';
import { groupMarkers, mapScope, fitOptions } from './mapData.js';
import { formatMoney } from './budgetDisplay';

const customTiles = import.meta.env.VITE_TILE_URL;
const tileUrl = customTiles || 'https://{s}.tile.openstreetmap.fr/hot/{z}/{x}/{y}.png';
const tileAttribution = customTiles
  ? (import.meta.env.VITE_TILE_CREDIT || '').replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;')
  : '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors · HOT · OSM France';

const stopTypes = {
  departure: ['Xuất phát', '#177142'],
  return: ['Về nơi xuất phát', '#b32739'],
  destination: ['Mốc tại điểm đến', '#21476d'],
  accommodation: ['Lưu trú', '#713795'],
  food: ['Ăn uống', '#9a4812'],
  sightseeing: ['Tham quan', '#125ec1'],
  transport: ['Di chuyển', '#475569'],
  other: ['Điểm dừng', '#475569']
};

const routeTypes = {
  outbound: ['Chiều đi', '#177142'],
  return: ['Chiều về', '#b32739'],
  local: ['Nội vùng', '#125ec1']
};

const distance = value => value.toLocaleString('vi-VN', { maximumFractionDigits: 2 });

function formatDuration(minutes) {
  const rounded = Math.round(minutes);
  const hours = Math.floor(rounded / 60);
  return hours ? `${hours} giờ ${rounded % 60} phút` : `${rounded} phút`;
}

function RouteTotal({ label, total }) {
  if (!total) return <p>Chưa có dữ liệu đủ để tính quãng đường và thời gian.</p>;
  const source = [
    total.osrm_legs && `${total.osrm_legs} chặng theo đường đi`,
    total.estimated_legs && `${total.estimated_legs} chặng ước tính`,
    total.unknown_legs && `${total.unknown_legs} chặng chưa xác định`
  ].filter(Boolean).join(' · ');
  const details = total.known_distance_km != null
    ? `${distance(total.known_distance_km)} km · ${formatDuration(total.known_duration_minutes)}` : null;
  return (
    <div className="mb-2">
      <strong>{label}</strong>
      <div>{total.complete ? details : `Chưa đầy đủ${details ? ` · Phần có dữ liệu ${details}` : ''}`}</div>
      {source && <small className="text-muted">{source}</small>}
    </div>
  );
}

function MapViewport({ bounds, expanded, fitRequest }) {
  const map = useMap();
  useLayoutEffect(() => {
    const container = map.getContainer();
    let frame;
    function scheduleFit() {
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(() => {
        if (!container.isConnected || !container.clientWidth || !container.clientHeight) return;
        map.stop();
        map.invalidateSize({ animate: false });
        if (bounds.length) map.fitBounds(bounds, fitOptions(container.clientWidth, container.clientHeight));
      });
    }
    const observer = new ResizeObserver(scheduleFit);
    observer.observe(container);
    scheduleFit();
    return () => {
      cancelAnimationFrame(frame);
      observer.disconnect();
    };
  }, [map, bounds, expanded, fitRequest]);
  return null;
}

function MapIcon({ name }) {
  const paths = {
    expand: 'M4 10V4h6 M14 4h6v6 M20 14v6h-6 M10 20H4v-6',
    shrink: 'M10 4v6H4 M20 10h-6V4 M14 20v-6h6 M4 14h6v6',
    close: 'M6 6l12 12M18 6L6 18'
  };
  return <svg width="19" height="19" viewBox="0 0 24 24" aria-hidden="true">
    <path d={paths[name]} fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" />
  </svg>;
}

function StopDetails({ stop, roundTripPriced }) {
  const [type] = stopTypes[stop.kind] || stopTypes.other;
  return (
    <div>
      <strong>{stop.number}. {stop.location}</strong>
      <div>{type} {stop.time && `· ${activityTime(stop)}`}</div>
      {stop.activity && <div>{activityDescription(stop)}</div>}
      {stop.estimated_cost != null && (
        <div>{lodgingCostNote(stop) || (roundTripPriced && stop.kind === 'return' && stop.estimated_cost === 0
          ? 'Chi phí chiều về đã gộp vào dự toán hai chiều.'
          : `Chi phí dự kiến ${formatMoney(stop.estimated_cost)}`)}</div>
      )}
    </div>
  );
}

function StopMarkers({ points, roundTripPriced }) {
  const map = useMap();
  const [zoom, setZoom] = useState(map.getZoom());
  useMapEvents({ zoomend: () => setZoom(map.getZoom()) });
  const groups = useMemo(() => groupMarkers(points, point => {
    const { x, y } = map.project([point.lat, point.lng], zoom);
    return [x, y];
  }), [map, points, zoom]);

  return groups.map(({ anchor, points: members }) => {
    const combined = members.length > 1;
    const color = combined ? '#243447' : (stopTypes[anchor.kind] || stopTypes.other)[1];
    const label = combined ? `+${members.length}` : anchor.number;
    const title = combined
      ? `Điểm dừng ${members.map(point => point.number).join(', ')}`
      : `${anchor.number}. ${anchor.location || 'Điểm dừng'}`;
    const icon = L.divIcon({
      className: 'number-marker-wrapper',
      html: `<span class="map-stop-number" style="background:${color}">${label}</span>`,
      iconSize: [36, 36], iconAnchor: [18, 18], popupAnchor: [0, -18]
    });
    const markerKey = members.map(stop => `${stop.id}:${stop.number}`).join('-');
    return (
      <Marker key={markerKey} position={[anchor.lat, anchor.lng]} icon={icon} title={title} alt={title}>
        <Popup maxHeight={240}>
          {combined && <strong>{title}</strong>}
          {members.map(stop => (
            <div key={stop.id} className="mb-2"><StopDetails stop={stop} roundTripPriced={roundTripPriced} /></div>
          ))}
        </Popup>
      </Marker>
    );
  });
}

export default function MapView({ route, days, selectedDay, onDayChange, roundTripPriced }) {
  const panel = useRef(null);
  const toggle = useRef(null);
  const [expanded, setExpanded] = useState(false);
  const [fitRequest, setFitRequest] = useState(0);

  // Switch the same DOM subtree between inline and modal display.
  function changeMode(next) {
    const dialog = panel.current;
    dialog.close();
    if (next) dialog.showModal();
    else {
      dialog.open = true;
      toggle.current.focus({ preventScroll: true });
    }
    setExpanded(next);
  }

  const [showDeparture, setShowDeparture] = useState(false);
  const [tileError, setTileError] = useState(false);
  const scope = useMemo(() => mapScope(route, days, selectedDay, showDeparture), [route, days, selectedDay, showDeparture]);
  const { points, paths, legs, hasDeparture, missing, count } = scope;
  const bounds = useMemo(() => [
    ...points.map(point => [point.lat, point.lng]), ...paths.flatMap(path => path.positions)
  ], [points, paths]);
  const all = selectedDay === 'all';
  const localLegs = legs.filter(leg => leg.kind === 'local');
  const missingGeometry = legs.some(leg => leg.source === 'osrm' &&
    (showDeparture || leg.kind === 'local') && !paths.some(path => path.from === leg.from && path.to === leg.to));
  const hasEstimates = paths.some(path => path.source === 'estimate');

  return (
    <dialog open ref={panel} className="trip-map-panel" aria-label="Bản đồ hành trình"
      onCancel={event => { event.preventDefault(); changeMode(false); }}>
      <div className="map-heading">
        <h2 className="h5 fw-bold">Bản đồ hành trình</h2>
        <button ref={toggle} type="button" className="btn btn-primary btn-sm"
          aria-expanded={expanded} onClick={() => changeMode(!expanded)}>
          <MapIcon name={expanded ? 'shrink' : 'expand'} />
          {expanded ? 'Thu nhỏ' : 'Mở rộng bản đồ'}
        </button>
        {expanded && <button type="button" className="btn btn-outline-primary"
          aria-label="Đóng bản đồ" title="Đóng (Esc)" onClick={() => changeMode(false)}>
          <MapIcon name="close" />
        </button>}
      </div>
      <div className="map-actions">
        <select id="map-day" className="form-select" aria-label="Chọn ngày xem bản đồ"
          value={selectedDay} onChange={event => onDayChange(event.target.value)}>
          <option value="all">Toàn bộ hành trình</option>
          {days.map(day => <option key={day.day} value={String(day.day)}>Ngày {day.day}</option>)}
        </select>
        <button type="button" className="btn btn-outline-primary btn-sm" disabled={!points.length}
          onClick={() => setFitRequest(value => value + 1)}>Xem tất cả điểm đến</button>
        {hasDeparture && (
          <button type="button" className="btn btn-outline-primary btn-sm"
            aria-pressed={showDeparture} onClick={() => setShowDeparture(value => !value)}>
            {showDeparture ? 'Chỉ xem khu vực điểm đến' : 'Xem cả điểm xuất phát'}
          </button>
        )}
      </div>
      <div className="route-summary" aria-live="polite">
        <RouteTotal label={all ? 'Toàn bộ hành trình' : `Di chuyển ngày ${selectedDay}`}
          total={all ? route?.total : route?.days?.[selectedDay]} />
        <details>
        <summary>Chi tiết di chuyển</summary>
        {localLegs.length > 0 && <RouteTotal label="Nội vùng"
          total={all ? route?.local : route?.daily_local?.[selectedDay]} />}
        {['outbound', 'return'].map(kind => legs.some(leg => leg.kind === kind) && (
          <RouteTotal key={kind} label={routeTypes[kind][0]} total={route[kind]} />
        ))}
        {legs.length > 0 && <small className="text-muted">Thời gian di chuyển chưa gồm thời gian đệm và nghỉ dọc đường.</small>}
        </details>
      </div>
      {missing > 0 && <p className="alert alert-warning">Đã xác định tọa độ {count - missing}/{count} điểm dừng.</p>}
      {route?.geometry_omitted && <p className="alert alert-warning">Bản lưu giữ số liệu từng chặng. Một số đường đi quá dài để lưu trên bản đồ.</p>}
      {missingGeometry && !route?.geometry_omitted && (
        <p className="alert alert-warning">Một số chặng thiếu dữ liệu để vẽ đường đi trên bản đồ.</p>
      )}
      {points.length === 0 ? (
        <p className="alert alert-warning">Chưa có điểm dừng có tọa độ trong phạm vi đang xem.</p>
      ) : (
        <>
          {tileError && <p className="notice" role="status">Một số ô bản đồ không tải được.{!expanded && ' Xem danh sách điểm dừng bên dưới.'}</p>}
          <MapContainer center={[points[0].lat, points[0].lng]} zoom={12} zoomAnimation={false} scrollWheelZoom={false}>
            <TileLayer attribution={tileAttribution}
              eventHandlers={{ tileerror: () => setTileError(true) }}
              url={tileUrl} maxZoom={19} />
            {paths.map(path => (
              <Polyline key={`${path.kind}-${path.from}-${path.to}`} positions={path.positions}
                pathOptions={{ color: routeTypes[path.kind][1], weight: 4,
                  dashArray: path.source === 'estimate' ? '6 8' : undefined }}>
                <Popup>{routeTypes[path.kind][0]} · {path.source === 'estimate' ? 'Hướng di chuyển ước tính' : 'Theo đường đi'}</Popup>
              </Polyline>
            ))}
            <StopMarkers points={points} roundTripPriced={roundTripPriced} />
            <MapViewport bounds={bounds} expanded={expanded} fitRequest={fitRequest} />
          </MapContainer>
          <div className="map-legend">
            {Object.entries(routeTypes).map(([kind, [label, color]]) => paths.some(path => path.kind === kind) &&
              <span key={kind}><i style={{background: color}} />{label}</span>)}
          </div>
          {hasEstimates && <small className="text-muted">Nét đứt biểu thị hướng di chuyển ước tính.</small>}
          <details className="mt-2">
          <summary>Thứ tự các điểm dừng ({points.length})</summary>
          <div className="list-group">
            {points.map(stop => (
              <div className="list-group-item d-flex gap-2 align-items-center" key={stop.id}>
                <span className="map-stop-number" style={{ background: (stopTypes[stop.kind] || stopTypes.other)[1] }}>
                  {stop.number}
                </span>
                <div>
                  <strong>{stop.location}</strong>
                  <div className="text-muted small">
                    {(stopTypes[stop.kind] || stopTypes.other)[0]} · Ngày {stop.arrival_day || stop.day}
                    {stop.time && ` · ${activityTime(stop)}`}
                  </div>
                </div>
              </div>
            ))}
          </div>
          </details>
        </>
      )}
    </dialog>
  );
}
