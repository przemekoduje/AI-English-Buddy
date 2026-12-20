export const getApiBaseUrl = () => {
  if (process.env.REACT_APP_API_URL) {
    return process.env.REACT_APP_API_URL;
  }
  if (typeof window !== 'undefined' && window.location) {
    const hostname = window.location.hostname;
    // Lokalne środowisko deweloperskie
    if (hostname.includes('localhost') || hostname.includes('127.0.0.1')) {
      return 'http://127.0.0.1:5001';
    }
  }
  // Produkcja: bezpośrednie połączenie z Cloud Run (Warszawa europe-central2)
  return 'https://speakling-backend-665075210565.europe-central2.run.app';
};

export const API_BASE_URL = getApiBaseUrl();

export const getAuthHeaders = (extra = {}) => {
  const headers = { ...extra };
  try {
    if (typeof window !== 'undefined' && window.localStorage) {
      const raw =
        window.localStorage.getItem('buddy_user') ||
        window.localStorage.getItem('buddy_guest_user');
      const token = raw ? JSON.parse(raw)?.token : null;
      if (token) {
        headers['X-Session-Token'] = token;
        headers['Authorization'] = `Bearer ${token}`;
      }
    }
  } catch (e) {}
  return headers;
};

export const STRIPE_PUBLISHABLE_KEY =
  process.env.REACT_APP_STRIPE_PUBLISHABLE_KEY ||
  'pk_test_51UQUViEvr5fdmAgWFbwgVcCm14xZwO6Re6F9oN6yafLc0Jem1kmNBiwAx7fFgoQM3zTO4Tm2dL9qjckHKMN6lW0s00PXyJf6YY';
