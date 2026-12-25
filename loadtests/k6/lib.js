import http from 'k6/http';

export const BASE_URL = (__ENV.BASE_URL || 'http://payment_api_loadtest:8000').replace(/\/+$/, '');
export const API_KEY = __ENV.API_KEY || 'loadtest-api-key';
export const CUSTOMER_PREFIX = __ENV.CUSTOMER_PREFIX || 'loadtest';
export const CUSTOMERS = Math.max(1, parseInt(__ENV.CUSTOMERS || '50', 10));
export const RUN_ID = __ENV.RUN_ID || `${Date.now()}`;
export const REPEAT = (__ENV.REPEAT || 'false').toLowerCase() === 'true';

export function headers(customerId, extra) {
  const result = {
    'X-API-Key': API_KEY,
    'X-Customer-Id': customerId,
    'Content-Type': 'application/json',
  };
  if (extra) {
    for (const [key, value] of Object.entries(extra)) {
      result[key] = value;
    }
  }
  return result;
}

export function customerForVU() {
  return `${CUSTOMER_PREFIX}-${(__VU - 1) % CUSTOMERS}`;
}

export function customerAt(index) {
  return `${CUSTOMER_PREFIX}-${Math.abs(index) % CUSTOMERS}`;
}

export function randomCustomer() {
  return `${CUSTOMER_PREFIX}-${Math.floor(Math.random() * CUSTOMERS)}`;
}

export function json(res) {
  try {
    return res.json();
  } catch (_) {
    return null;
  }
}

export function idempotencyKey(kind) {
  return `k6-${kind}-${RUN_ID}-${__VU}-${__ITER}`;
}

export function orderAmount() {
  return __ENV.ORDER_AMOUNT || '1.00';
}

export function paymentAmount() {
  return __ENV.PAYMENT_AMOUNT || '1.00';
}

export function arrivalRateOptions(defaultRate, extraThresholds) {
  const rate = Math.max(1, parseInt(__ENV.RATE || String(defaultRate), 10));
  const duration = __ENV.DURATION || '30s';
  const preAllocatedVUs = Math.max(
    10,
    parseInt(__ENV.PRE_VUS || String(Math.ceil(rate / 2)), 10),
  );
  const maxVUs = Math.max(
    preAllocatedVUs + 10,
    parseInt(__ENV.MAX_VUS || String(preAllocatedVUs * 10), 10),
  );
  const thresholds = {
    checks: ['rate>0.99'],
    http_req_failed: ['rate<0.01'],
    http_req_duration: [`p(95)<${__ENV.P95_MS || '1000'}`],
  };
  if (extraThresholds) {
    Object.assign(thresholds, extraThresholds);
  }
  return {
    scenarios: {
      load: {
        executor: 'constant-arrival-rate',
        rate,
        timeUnit: '1s',
        duration,
        preAllocatedVUs,
        maxVUs,
        gracefulStop: '5s',
      },
    },
    thresholds,
  };
}

export function createOrder(customer, description) {
  return http.post(
    `${BASE_URL}/api/v1/orders`,
    JSON.stringify({
      amount: orderAmount(),
      currency: 'USD',
      description,
    }),
    {
      headers: headers(customer),
      tags: { step: 'create_order' },
    },
  );
}
