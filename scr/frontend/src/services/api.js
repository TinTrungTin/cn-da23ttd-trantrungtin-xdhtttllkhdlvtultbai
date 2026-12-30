
import axios from 'axios';

export function getApiErrorMessage(error) {
  const status = error?.response?.status;
  const detail = error?.response?.data?.detail;
  if (status === 422) {
    return 'Thông tin nhập chưa hợp lệ. Vui lòng kiểm tra các trường trong biểu mẫu.';
  }
  const hasTechnicalDetails =
    typeof detail === 'string' &&
    (detail.length > 240 || /https?:\/\/|Traceback|[A-Za-z]+Error:|api[_ -]?key|bearer |JWT|SQLAlchemy|token=/i.test(detail));

  if (status < 500 && typeof detail === 'string' && detail && !hasTechnicalDetails) {
    return detail;
  }

  if (status === 429) {
    return 'Dịch vụ AI đã hết hạn mức sử dụng. Vui lòng thử lại sau.';
  }
  if (status === 503) {
    return 'Dịch vụ AI đang tạm thời không khả dụng. Vui lòng thử lại sau.';
  }
  if (status === 504 || error?.code === 'ECONNABORTED') {
    return 'Yêu cầu mất quá nhiều thời gian. Vui lòng thử lại sau.';
  }
  if (status >= 500 || hasTechnicalDetails) {
    return 'Chưa thể xử lý yêu cầu lúc này. Vui lòng thử lại sau.';
  }
  if (!error?.response) {
    return 'Không thể kết nối đến dịch vụ. Vui lòng kiểm tra kết nối mạng.';
  }

  return 'Đã xảy ra lỗi. Vui lòng thử lại.';
}

export const api = axios.create({
  baseURL: import.meta.env.VITE_API_URL || (import.meta.env.DEV ? 'http://127.0.0.1:8000' : '/'),
  timeout: 300000,
});

// Tu dong gui JWT khi goi API
api.interceptors.request.use(
  (config) => {
    const token = sessionStorage.getItem('access_token');

    if (token && config.url?.startsWith('/api/trips')) {
      config.headers.Authorization = `Bearer ${token}`;
    }

    return config;
  },
  (error) => Promise.reject(error)
);

api.interceptors.response.use(response => response, error => {
  const auth = error.config?.headers?.Authorization;
  if (error.response?.status === 401 && auth && auth === 'Bearer ' + sessionStorage.getItem('access_token')) {
    window.dispatchEvent(new Event('session-expired'));
  }
  return Promise.reject(error);
});
