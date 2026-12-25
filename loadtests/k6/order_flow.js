import http from 'k6/http';
import { check } from 'k6';

import {
  BASE_URL,
  REPEAT,
  RUN_ID,
  arrivalRateOptions,
  createOrder,
  customerForVU,
  headers,
  json,
} from './lib.js';

export const options = arrivalRateOptions(10);

export default function () {
  const customer = customerForVU();
  const orderRes = createOrder(customer, `k6 order ${RUN_ID} ${__VU}-${__ITER}`);
  if (!check(orderRes, { 'create order 201': (r) => r.status === 201 })) {
    return;
  }
  const order = json(orderRes);
  if (
    !check(Boolean(order && order.order_id), { 'order_id present': (v) => v === true })
  ) {
    return;
  }
  const orderId = order.order_id;
  const payUrl = `${BASE_URL}/api/v1/orders/${orderId}/pay`;

  const payRes = http.post(payUrl, null, {
    headers: headers(customer),
    tags: { step: 'pay' },
  });
  const payOk = check(payRes, {
    'pay 200': (r) => r.status === 200,
    'pay returns paid': (r) => {
      const data = json(r);
      return data && data.status === 'paid' && data.idempotent === false;
    },
  });
  if (!payOk) {
    return;
  }

  if (REPEAT) {
    const repeatPayRes = http.post(payUrl, null, {
      headers: headers(customer),
      tags: { step: 'pay_repeat' },
    });
    check(repeatPayRes, {
      'repeat pay 200': (r) => r.status === 200,
      'repeat pay idempotent': (r) => {
        const data = json(r);
        return data && data.status === 'paid' && data.idempotent === true;
      },
    });
  }

  const cancelUrl = `${BASE_URL}/api/v1/orders/${orderId}/cancel`;
  const cancelRes = http.post(cancelUrl, null, {
    headers: headers(customer),
    tags: { step: 'cancel' },
  });
  const cancelOk = check(cancelRes, {
    'cancel 200': (r) => r.status === 200,
    'cancel returns cancelled': (r) => {
      const data = json(r);
      return data && data.status === 'cancelled' && data.idempotent === false;
    },
  });
  if (!cancelOk || !REPEAT) {
    return;
  }

  const repeatCancelRes = http.post(cancelUrl, null, {
    headers: headers(customer),
    tags: { step: 'cancel_repeat' },
  });
  check(repeatCancelRes, {
    'repeat cancel 200': (r) => r.status === 200,
    'repeat cancel idempotent': (r) => {
      const data = json(r);
      return data && data.status === 'cancelled' && data.idempotent === true;
    },
  });
}
