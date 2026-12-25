import http from 'k6/http';
import { check } from 'k6';

import {
  BASE_URL,
  arrivalRateOptions,
  customerForVU,
  headers,
} from './lib.js';

const endpoints = [
  { name: 'wallet', path: '/api/v1/wallet' },
  { name: 'transactions', path: '/api/v1/wallet/transactions?limit=50' },
  { name: 'orders', path: '/api/v1/orders?limit=50' },
  { name: 'payments', path: '/api/v1/payments?limit=50' },
];

export const options = arrivalRateOptions(100);

export default function () {
  const customer = customerForVU();
  const endpoint = endpoints[(__ITER + __VU) % endpoints.length];
  const res = http.get(`${BASE_URL}${endpoint.path}`, {
    headers: headers(customer),
    tags: { endpoint: endpoint.name },
  });
  check(res, {
    [`${endpoint.name} 200`]: (r) => r.status === 200,
  });
}
