import http from 'k6/http';
import { check } from 'k6';

import {
  BASE_URL,
  RUN_ID,
  arrivalRateOptions,
  createOrder,
  customerForVU,
  headers,
  json,
} from './lib.js';

// One expected non-2xx response is possible in this scenario: pay after cancel -> 409.
export const options = arrivalRateOptions(10, {
  http_req_failed: ['rate<0.6'],
  http_req_duration: [`p(95)<${__ENV.P95_MS || '2000'}`],
});

export default function () {
  const customer = customerForVU();
  const orderRes = createOrder(customer, `k6 race ${RUN_ID} ${__VU}-${__ITER}`);
  if (!check(orderRes, { 'create order 201': (r) => r.status === 201 })) {
    return;
  }
  const orderId = json(orderRes).order_id;

  const responses = http.batch([
    {
      method: 'POST',
      url: `${BASE_URL}/api/v1/orders/${orderId}/pay`,
      params: {
        headers: headers(customer),
        tags: { step: 'race_pay' },
      },
    },
    {
      method: 'POST',
      url: `${BASE_URL}/api/v1/orders/${orderId}/cancel`,
      params: {
        headers: headers(customer),
        tags: { step: 'race_cancel' },
      },
    },
  ]);
  const [payRes, cancelRes] = responses;

  check(cancelRes, {
    'cancel 200': (r) => r.status === 200,
    'cancel cancelled': (r) => {
      const data = json(r);
      return data && data.status === 'cancelled';
    },
  });

  check(payRes, {
    'pay 200 or 409': (r) => r.status === 200 || r.status === 409,
    'pay 200 means paid': (r) => {
      if (r.status !== 200) return true;
      const data = json(r);
      return data && data.status === 'paid';
    },
    'pay 409 is order_cancelled': (r) => {
      if (r.status !== 409) return true;
      const data = json(r);
      return data && data.detail && data.detail.code === 'order_cancelled';
    },
  });

  const finalRes = http.get(`${BASE_URL}/api/v1/orders/${orderId}`, {
    headers: headers(customer),
    tags: { step: 'final_order' },
  });
  check(finalRes, {
    'final order 200': (r) => r.status === 200,
    'final order cancelled': (r) => {
      const data = json(r);
      return data && data.status === 'cancelled';
    },
  });
}
