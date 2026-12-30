
import React, { useState } from 'react';
import { Link, useLocation, useNavigate } from 'react-router-dom';
import { api, getApiErrorMessage } from '../services/api';

export default function Register() {
  const { state } = useLocation();
  const navigate = useNavigate();
  const [form, setForm] = useState({
    full_name: '',
    email: '',
    password: ''
  });
  const [error, setError] = useState('');
  const [visible, setVisible] = useState(false);
  const [loading, setLoading] = useState(false);

  function update(key, value) {
    setForm(prev => ({ ...prev, [key]: value }));
  }

  async function handleSubmit(e) {
    e.preventDefault();
    setLoading(true);
    setError('');

    try {
      await api.post('/api/auth/register', form);
      navigate('/login', { state: { fromResult: state?.fromResult, registered: true } });
    } catch (err) {
      setError(getApiErrorMessage(err));
    } finally {
      setLoading(false);
    }
  }

  return (
    <div className="container account-page py-5">
      <div className="card shadow-sm p-4">
        <h1 className="text-center mb-4">Đăng ký tài khoản</h1>

        <form onSubmit={handleSubmit}>
          <label className="form-label" htmlFor="full-name">Họ và tên</label>
          <input id="full-name" autoComplete="name"
            className="form-control mb-3"
            value={form.full_name}
            onChange={e => update('full_name', e.target.value)}
            required
          />

          <label className="form-label" htmlFor="email">Email</label>
          <input id="email" autoComplete="email"
            type="email"
            className="form-control mb-3"
            value={form.email}
            onChange={e => update('email', e.target.value)}
            required
          />

          <label className="form-label" htmlFor="password">Mật khẩu (ít nhất 8 ký tự)</label>
          <div className="input-group mb-3">
          <input id="password" autoComplete="new-password"
            type={visible ? 'text' : 'password'}
            className="form-control"
            minLength={8}
            value={form.password}
            onChange={e => update('password', e.target.value)}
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
            {loading ? 'Đang đăng ký...' : 'Đăng ký'}
          </button>
        </form>

        <p className="text-center mt-3 mb-0">
          Đã có tài khoản? <Link state={{ fromResult: state?.fromResult }} to="/login">Đăng nhập</Link>
        </p>
      </div>
    </div>
  );
}
