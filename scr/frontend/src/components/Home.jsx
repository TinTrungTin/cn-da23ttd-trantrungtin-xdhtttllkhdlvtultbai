import React, { useEffect } from 'react';
import { Link, useLocation } from 'react-router-dom';
import TravelIcon from './TravelIcon';
import haLong from '../assets/home/ha-long.webp';
import haLongSmall from '../assets/home/ha-long-small.webp';
import daLat from '../assets/home/da-lat.webp';
import daNang from '../assets/home/da-nang.webp';
import hoiAn from '../assets/home/hoi-an.webp';
import ninhBinh from '../assets/home/ninh-binh.webp';
import './home.css';

const steps = [
  { icon: 'pin', title: 'Chọn điểm đến', description: 'Nhập điểm xuất phát, điểm đến, ngân sách và sở thích.' },
  { icon: 'sparkle', title: 'AI lập kế hoạch', description: 'Hệ thống tạo và tối ưu lịch trình phù hợp với bạn.' },
  { icon: 'map', title: 'Khám phá hành trình', description: 'Xem bản đồ, dự toán kinh phí và lưu lịch trình.' },
];

const destinations = [
  { name: 'Đà Lạt', description: 'Thành phố ngàn hoa', image: daLat, alt: 'Hồ Xuân Hương ở Đà Lạt' },
  { name: 'Đà Nẵng', description: 'Khám phá thành phố biển', image: daNang, alt: 'Đường bờ biển Mỹ Khê, Đà Nẵng' },
  { name: 'Hội An', description: 'Trải nghiệm vẻ đẹp phố cổ', image: hoiAn, alt: 'Nhà cổ Hội An bên sông Thu Bồn' },
  { name: 'Ninh Bình', description: 'Khám phá thiên nhiên hùng vĩ', image: ninhBinh, alt: 'Thung lũng Tam Cốc nhìn từ Hang Múa, Ninh Bình' },
];

const features = [
  { icon: 'sparkle', title: 'Lập lịch trình bằng AI', description: 'Gợi ý hoạt động theo sở thích và thời gian bạn có.' },
  { icon: 'route', title: 'Tối ưu tuyến đường', description: 'Sắp xếp các điểm dừng theo lộ trình thuận tiện.' },
  { icon: 'wallet', title: 'Dự toán và quản lý kinh phí', description: 'Theo dõi từng nhóm chi phí và so với ngân sách.' },
  { icon: 'map', title: 'Bản đồ du lịch trực quan', description: 'Xem các điểm dừng và tuyến đường theo từng ngày.' },
];

export default function Home() {
  const { hash } = useLocation();

  useEffect(() => {
    if (hash === '#diem-den') {
      document.getElementById('diem-den')?.scrollIntoView();
    } else if (!hash) {
      window.scrollTo(0, 0);
    }
  }, [hash]);

  return (
    <div className="home-page">
      <section className="home-hero home-shell" aria-labelledby="home-title">
        <picture className="home-hero-photo">
          <source media="(max-width: 600px)" srcSet={haLongSmall} />
          <img src={haLong} alt="Vịnh Hạ Long, Quảng Ninh" fetchpriority="high" />
        </picture>
        <div className="home-hero-content">
          <h1 id="home-title">Chuyến đi của bạn,<br />kế hoạch của AI.</h1>
          <p>Khám phá Việt Nam với lịch trình cá nhân hóa theo sở thích, thời gian và ngân sách của bạn.</p>
          <div className="home-hero-actions">
            <Link to="/create" state={{ fromHome: true }} className="home-button home-button-primary">
              Bắt đầu lập kế hoạch <TravelIcon name="arrow" size={19} />
            </Link>
            <a href="#diem-den" className="home-button home-button-secondary">
              Xem điểm đến <TravelIcon name="down" size={18} />
            </a>
          </div>
        </div>
        <span className="home-photo-label"><TravelIcon name="pin" size={16} /> Vịnh Hạ Long, Quảng Ninh</span>
      </section>

      <section className="home-shell home-section home-steps" aria-labelledby="steps-title">
        <h2 id="steps-title">3 bước để khám phá</h2>
        <ol className="home-step-grid">
          {steps.map(({ icon, title, description }, index) => (
            <li className="home-step-card" key={title}>
              <div className="home-step-top">
                <span className="home-icon"><TravelIcon name={icon} /></span>
                <span className="home-step-number" aria-hidden="true">0{index + 1}</span>
              </div>
              <h3>{title}</h3>
              <p>{description}</p>
            </li>
          ))}
        </ol>
      </section>

      <section id="diem-den" className="home-shell home-section home-destinations" aria-labelledby="destinations-title">
        <h2 id="destinations-title">Điểm đến nổi bật</h2>
        <div className="home-destination-grid">
          {destinations.map(({ name, description, image, alt }) => (
            <Link to={`/create?destination=${encodeURIComponent(name)}`} state={{ fromHome: true }}
              className="home-destination-card" key={name}>
              <img src={image} alt={alt} width="720" height="540" loading="lazy" decoding="async" />
              <div className="home-destination-text">
                <h3>{name}</h3>
                <p>{description}</p>
              </div>
              <span className="home-destination-arrow"><TravelIcon name="diagonal" size={17} /></span>
            </Link>
          ))}
        </div>
      </section>

      <section className="home-section home-features" aria-labelledby="features-title">
        <div className="home-shell">
          <h2 id="features-title">Tại sao chọn AI Travel Planner?</h2>
          <div className="home-feature-grid">
            {features.map(({ icon, title, description }) => (
              <article className="home-feature-card" key={title}>
                <span className="home-icon"><TravelIcon name={icon} /></span>
                <h3>{title}</h3>
                <p>{description}</p>
              </article>
            ))}
          </div>
        </div>
      </section>

      <section className="home-shell home-section home-cta-section" aria-labelledby="cta-title">
        <div className="home-cta">
          <div>
            <h2 id="cta-title">Sẵn sàng cho chuyến đi tiếp theo?</h2>
            <p>Hãy để AI giúp bạn xây dựng hành trình phù hợp với sở thích, thời gian và ngân sách.</p>
          </div>
          <Link className="home-button home-button-primary" to="/create" state={{ fromHome: true }}>
            Tạo lịch trình ngay <TravelIcon name="arrow" size={19} />
          </Link>
        </div>
      </section>
    </div>
  );
}
