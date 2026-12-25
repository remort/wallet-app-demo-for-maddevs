import http from 'k6/http';
import { check } from 'k6';

import {
  BASE_URL,
  customerAt,
  headers,
  json,
} from './lib.js';

export const options = {
  vus: 1,
  iterations: 1,
  thresholds: {
    checks: ['rate>0.99'],
    http_req_failed: ['rate<0.01'],
  },
};

export default function () {
  const customer = customerAt(0);
  const adminHeaders = headers(customer);

  const walletRes = http.get(`${BASE_URL}/api/v1/wallet`, {
    headers: adminHeaders,
    tags: { step: 'wallet' },
  });
  check(walletRes, { 'wallet 200': (r) => r.status === 200 });

  const createRes = http.post(
    `${BASE_URL}/api/v1/orders`,
    JSON.stringify({
      amount: '1.00',
      currency: 'USD',
      description: 'k6 smoke',
    }),
    { headers: adminHeaders, tags: { step: 'create_order' } },
  );
  if (!check(createRes, { 'create order 201': (r) => r.status === 201 })) {
    return;
  }
  const orderId = json(createRes).order_id;

  const payRes = http.post(`${BASE_URL}/api/v1/orders/${orderId}/pay`, null, {
    headers: adminHeaders,
    tags: { step: 'pay' },
  });
  check(payRes, {
    'pay 200': (r) => r.status === 200,
    'pay paid': (r) => {
      const data = json(r);
      return data && data.status === 'paid';
    },
  });

  const cancelRes = http.post(`${BASE_URL}/api/v1/orders/${orderId}/cancel`, null, {
    headers: adminHeaders,
    tags: { step: 'cancel' },
  });
  check(cancelRes, {
    'cancel 200': (r) => r.status === 200,
    'cancel cancelled': (r) => {
      const data = json(r);
      return data && data.status === 'cancelled';
    },
  });
}
