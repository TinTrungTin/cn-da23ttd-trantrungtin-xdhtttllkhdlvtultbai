import React, { useEffect, useRef, useState } from 'react';
import { Link, NavLink, useLocation } from 'react-router-dom';
import TravelIcon from './TravelIcon';
import './siteChrome.css';

const navigation = [
  { to: '/', text: 'Trang chủ' },
  { to: '/create', text: 'Tạo lịch trình' },
  { to: '/trips', text: 'Lịch trình đã lưu' },
];

const photoCredits = [
  { title: 'Vịnh Hạ Long', author: 'Mustang Joe', file: 'Hạ Long Bay Panorama, Vietnam.jpg', license: 'CC0 1.0', terms: 'publicdomain/zero/1.0' },
  { title: 'Đà Lạt', author: 'P. Hughes', file: 'Da Lat - Xuan Huong Lake.jpg', license: 'CC BY 4.0', terms: 'licenses/by/4.0' },
  { title: 'Đà Nẵng', author: 'Jpatokal', file: 'My Khe Beach Danang Coastline.jpg', license: 'CC BY-SA 4.0', terms: 'licenses/by-sa/4.0' },
  { title: 'Hội An', author: 'Steffen Schmitz', file: 'Hội An, Ancient Town, 2020-01 CN-01.jpg', license: 'CC BY-SA 4.0', terms: 'licenses/by-sa/4.0' },
  { title: 'Ninh Bình', author: 'Shyamal', file: 'View from Hang Mua 2.jpg', license: 'CC BY-SA 4.0', terms: 'licenses/by-sa/4.0' },
];

export function Navbar({ session, onLogout }) {
  const [open, setOpen] = useState(false);
  const { key } = useLocation();
  const toggle = useRef(null);

  useEffect(() => {
    setOpen(false);
  }, [key]);

  function closeMenu(event) {
    if (open && event.key === 'Escape') {
      setOpen(false);
      toggle.current?.focus();
    }
  }

  return (
    <nav className="travel-navbar sticky-top" aria-label="Điều hướng chính" onKeyDown={closeMenu}>
      <div className="site-shell travel-nav-inner">
        <Link className="travel-brand" to="/">
          <span className="travel-brand-mark" aria-hidden="true">✈</span>
          AI Travel Planner
        </Link>
        <button ref={toggle} type="button" className="travel-nav-toggle" aria-expanded={open}
          aria-controls="travel-nav-menu" aria-label={open ? 'Đóng menu' : 'Mở menu'}
          onClick={() => setOpen(current => !current)}>
          <TravelIcon name={open ? 'close' : 'menu'} size={22} />
        </button>
        <div id="travel-nav-menu" className={`travel-nav-menu${open ? ' is-open' : ''}`}>
          <div className="travel-nav-links">
            {navigation.map(({ to, text }) => (
              <NavLink className="nav-link" to={to} end={to === '/'} key={to}>{text}</NavLink>
            ))}
          </div>
          <div className="travel-nav-account">
            {session ? (
              <>
                {session.user && <span className="travel-nav-user">Xin chào, {session.user.full_name}</span>}
                <button type="button" className="travel-account-button" onClick={onLogout}>Đăng xuất</button>
              </>
            ) : (
              <>
                <NavLink className="nav-link" to="/login">Đăng nhập</NavLink>
                <NavLink className="travel-account-button" to="/register">Đăng ký</NavLink>
              </>
            )}
          </div>
        </div>
      </div>
    </nav>
  );
}

export function Footer() {
  return (
    <footer className="footer-custom">
      <div className="site-shell footer-container">
        <div className="footer-content">
          <div className="footer-about">
            <Link className="travel-brand" to="/">
              <span className="travel-brand-mark" aria-hidden="true">✈</span>
              AI Travel Planner
            </Link>
            <p>Trợ lý lập kế hoạch du lịch bằng AI, giúp bạn xây dựng hành trình theo sở thích, thời gian và ngân sách.</p>
          </div>
          <div>
            <h2>Điều hướng</h2>
            <ul className="footer-feature-grid">
              {navigation.map(({to, text}) => <li key={to}><Link to={to}>{text}</Link></li>)}
            </ul>
          </div>
        </div>
        <div className="footer-bottom">
          <span>© 2026 AI Travel Planner.</span>
          <details className="footer-photo-credits">
            <summary>Nguồn ảnh</summary>
            <ul>
              {photoCredits.map(({ title, author, file, license, terms }) => (
                <li key={file}>
                  <a href={`https://commons.wikimedia.org/wiki/File:${encodeURIComponent(file.replaceAll(' ', '_'))}`}>
                    {title} · {author}
                  </a>
                  {' · '}<a href={`https://creativecommons.org/${terms}/`}>{license}</a>
                </li>
              ))}
            </ul>
            <p>Ảnh được cắt khung, đổi kích thước và chuyển sang WebP.</p>
          </details>
        </div>
      </div>
    </footer>
  );
}
