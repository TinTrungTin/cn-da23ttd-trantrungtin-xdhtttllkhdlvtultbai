import React from 'react';

const icons = {
  meal: 'M4 3v6a3 3 0 0 0 6 0V3M7 3v18M19 21V3c-4 3-5 7-5 11h5',
  bed: 'M3 19V6m0 10h18v3m0-3v-5a2 2 0 0 0-2-2h-7v7M7 9a2 2 0 1 0 0 4 2 2 0 1 0 0-4',
  pin: 'M20 10c0 5.2-8 11-8 11S4 15.2 4 10a8 8 0 1 1 16 0ZM12 7a3 3 0 1 0 0 6 3 3 0 0 0 0-6Z',
  sparkle: 'M10 2l2.5 6.5L19 11l-6.5 2.5L10 20l-2.5-6.5L1 11l6.5-2.5L10 2Zm9 12v7m-3.5-3.5h7M20 2v6m-3-3h6',
  map: 'm3 6 6-3 6 3 6-3v15l-6 3-6-3-6 3V6Zm6-3v15m6-12v15',
  route: 'M5 9a3 3 0 1 0 0-6 3 3 0 0 0 0 6Zm14 12a3 3 0 1 0 0-6 3 3 0 0 0 0 6ZM5 9v7a3 3 0 0 0 3 3h4m7-4V8a3 3 0 0 0-3-3h-4',
  wallet: 'M21 8V6a2 2 0 0 0-2-2H5a2 2 0 0 0 0 4h16Zm0 0v12H5a2 2 0 0 1-2-2V6m18 6h-5a2 2 0 1 0 0 4h5',
  arrow: 'M4 12h15m-6-6 6 6-6 6',
  down: 'M12 4v15m-6-6 6 6 6-6',
  diagonal: 'M6 18 18 6M8 6h10v10',
  menu: 'M4 6h16M4 12h16M4 18h16',
  close: 'm6 6 12 12M18 6 6 18',
};

export default function TravelIcon({ name, size = 24 }) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor"
      strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d={icons[name]} />
    </svg>
  );
}
