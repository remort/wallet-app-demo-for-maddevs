import http from 'k6/http';
import { check } from 'k6';

import {
  BASE_URL,
  RUN_ID,
  arrivalRateOptions,
  customerForVU,
  headers,
  idempotencyKey,
  json,
  paymentAmount,
} from './lib.js';

export const options = arrivalRateOptions(20);

export default function () {
  const customer = customerForVU();
  const createRes = http.post(
    `${BASE_URL}/api/v1/payments`,
    JSON.stringify({
      amount: paymentAmount(),
      currency: 'USD',
      description: `k6 payment ${RUN_ID}`,
    }),
    {
      headers: headers(customer, { 'Idempotency-Key': idempotencyKey('pay') }),
      tags: { step: 'create_payment' },
    },
  );
  if (!check(createRes, { 'create payment 201': (r) => r.status === 201 })) {
    return;
  }

  const payment = json(createRes);
  if (
    !check(
      Boolean(payment && payment.payment_id && payment.client_secret),
      { 'payment id and secret present': (v) => v === true },
    )
  ) {
    return;
  }

  // Pending payment syncs status through the mock Stripe retrieve endpoint.
  const getRes = http.get(`${BASE_URL}/api/v1/payments/${payment.payment_id}`, {
    headers: headers(customer),
    tags: { step: 'get_payment' },
  });
  check(getRes, {
    'get payment 200': (r) => r.status === 200,
    'payment remains pending': (r) => {
      const data = json(r);
      return data && data.status === 'pending';
    },
  });
}
