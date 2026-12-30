
import React, { useState } from 'react';
import { Link, useLocation, useNavigate } from 'react-router-dom';
import { api, getApiErrorMessage } from '../services/api';

export default function Login({ onLogin }) {
  const { state } = useLocation();
  const navigate = useNavigate();
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [error, setError] = useState('');
  const [visible, setVisible] = useState(false);
  const [loading, setLoading] = useState(false);

  async function handleSubmit(e) {
    e.preventDefault();
    setLoading(true);
    setError('');

    try {
      const { data } = await api.post('/api/auth/login', {
        email,
        password
      });

      onLogin(data);
      navigate(state?.fromResult ? '/result' : '/');
    } catch (err) {
      setError(getApiErrorMessage(err));
    } finally {
      setLoading(false);
    }
  }

  return (
    <div className="container account-page py-5">
      <div className="card shadow-sm p-4">
        <h1 className="text-center mb-4">Đăng nhập</h1>
        {state?.expired && !error && <p role="alert" className="alert alert-warning">Phiên đăng nhập không còn hợp lệ. Vui lòng đăng nhập lại.</p>}
        {state?.registered && !error && <p role="status" className="alert alert-success">Đã tạo tài khoản. Vui lòng đăng nhập.</p>}

        <form onSubmit={handleSubmit}>
          <label className="form-label" htmlFor="email">Email</label>
          <input id="email" autoComplete="email"
            type="email"
            className="form-control mb-3"
            value={email}
            onChange={e => setEmail(e.target.value)}
            required
          />

          <label className="form-label" htmlFor="password">Mật khẩu</label>
          <div className="input-group mb-3">
          <input id="password" autoComplete="current-password"
            type={visible ? 'text' : 'password'}
            className="form-control"
            value={password}
            onChange={e => setPassword(e.target.value)}
            required
          />

          <button className="btn btn-outline-primary" type="button"
            aria-label={visible ? 'Ẩn mật khẩu' : 'Hiện mật khẩu'} aria-pressed={visible}
            onClick={() => setVisible(!visible)}>{visible ? 'Ẩn' : 'Hiện'}</button>
          </div>
          {error && (
            <div role="alert" className="alert alert-danger">{error}</div>
          )}

          <button
            className="btn btn-primary w-100"
            disabled={loading}
          >
            {loading ? 'Đang đăng nhập...' : 'Đăng nhập'}
          </button>
        </form>

        <p className="text-center mt-3 mb-0">
          Chưa có tài khoản? <Link state={{ fromResult: state?.fromResult }} to="/register">Đăng ký</Link>
        </p>
      </div>
    </div>
  );
}
