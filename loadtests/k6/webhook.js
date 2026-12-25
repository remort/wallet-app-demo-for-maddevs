import crypto from 'k6/crypto';
import http from 'k6/http';
import { check } from 'k6';

import {
  BASE_URL,
  REPEAT,
  RUN_ID,
  arrivalRateOptions,
  customerForVU,
  headers,
  idempotencyKey,
  json,
  paymentAmount,
} from './lib.js';

const WEBHOOK_SECRET = __ENV.STRIPE_WEBHOOK_SECRET || 'whsec_loadtest';

export const options = arrivalRateOptions(20);

function signedWebhook(body) {
  const timestamp = Math.floor(Date.now() / 1000);
  const signature = crypto.hmac(
    'sha256',
    WEBHOOK_SECRET,
    `${timestamp}.${body}`,
    'hex',
  );
  return {
    'Content-Type': 'application/json',
    'Stripe-Signature': `t=${timestamp},v1=${signature}`,
  };
}

export default function () {
  const customer = customerForVU();
  const createRes = http.post(
    `${BASE_URL}/api/v1/payments`,
    JSON.stringify({
      amount: paymentAmount(),
      currency: 'USD',
      description: `k6 webhook ${RUN_ID}`,
    }),
    {
      headers: headers(customer, { 'Idempotency-Key': idempotencyKey('webhook') }),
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

  const intentId = String(payment.client_secret).split('_secret_')[0];
  const event = {
    id: `evt_${RUN_ID}_${__VU}_${__ITER}`,
    type: 'payment_intent.succeeded',
    data: {
      object: {
        id: intentId,
        status: 'succeeded',
        metadata: {
          payment_id: payment.payment_id,
          customer_id: customer,
        },
      },
    },
  };
  const body = JSON.stringify(event);
  const webhookHeaders = signedWebhook(body);

  const webhookRes = http.post(`${BASE_URL}/api/v1/webhooks/stripe`, body, {
    headers: webhookHeaders,
    tags: { step: 'webhook' },
  });
  const accepted = check(webhookRes, {
    'webhook 200': (r) => r.status === 200,
    'webhook received': (r) => {
      const data = json(r);
      return data && data.received === true;
    },
  });

  if (REPEAT && accepted) {
    const repeatRes = http.post(`${BASE_URL}/api/v1/webhooks/stripe`, body, {
      headers: webhookHeaders,
      tags: { step: 'webhook_repeat' },
    });
    check(repeatRes, {
      'repeat webhook 200': (r) => r.status === 200,
      'repeat webhook received': (r) => {
        const data = json(r);
        return data && data.received === true;
      },
    });
  }
}
