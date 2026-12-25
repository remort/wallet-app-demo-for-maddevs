import http from 'k6/http';
import { check } from 'k6';

import {
  BASE_URL,
  RUN_ID,
  arrivalRateOptions,
  createOrder,
  customerAt,
  headers,
  json,
} from './lib.js';

// All VUs use the same customer: wallet row locks serialize balance updates.
export const options = arrivalRateOptions(10, {
  http_req_duration: [`p(95)<${__ENV.P95_MS || '2000'}`],
});

export default function () {
  const customer = customerAt(0);
  const orderRes = createOrder(customer, `k6 hot-wallet ${RUN_ID} ${__VU}-${__ITER}`);
  if (!check(orderRes, { 'create order 201': (r) => r.status === 201 })) {
    return;
  }
  const orderId = json(orderRes).order_id;

  const payRes = http.post(`${BASE_URL}/api/v1/orders/${orderId}/pay`, null, {
    headers: headers(customer),
    tags: { step: 'pay' },
  });
  if (!check(payRes, { 'pay 200': (r) => r.status === 200 })) {
    return;
  }

  const cancelRes = http.post(`${BASE_URL}/api/v1/orders/${orderId}/cancel`, null, {
    headers: headers(customer),
    tags: { step: 'cancel' },
  });
  check(cancelRes, {
    'cancel 200': (r) => r.status === 200,
    'cancel status cancelled': (r) => {
      const data = json(r);
      return data && data.status === 'cancelled';
    },
  });
}
