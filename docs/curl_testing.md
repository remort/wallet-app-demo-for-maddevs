# Ручная проверка основного флоу через curl

Документ описывает проверку сервиса в локальном Docker-окружении с реальным Stripe
**test mode**. Валюта — только `USD`, деньги — с точностью до цента.

## Подготовка окружения

1. Заполните `.env`:

   - `API_KEY` — ключ для заголовка `X-API-Key`;
   - `STRIPE_PUBLISHABLE_KEY` — `pk_test_...` (для demo-страницы);
   - `STRIPE_SECRET_KEY` — `sk_test_...` или ограниченный `rk_test_...`;
   - `STRIPE_WEBHOOK_SECRET` — `whsec_...` (получите из `make stripe-listen` или Dashboard).

2. Запустите сервис:

   ```bash
   docker compose up -d
   # или
   make up
   ```

3. Для проверки webhook в отдельном терминале на хосте запустите:

   ```bash
   make stripe-listen
   # stripe listen --all-snapshot --forward-to localhost:8000/api/v1/webhooks/stripe
   ```

   Скопируйте выведенный `whsec_...` в `STRIPE_WEBHOOK_SECRET` в `.env` и перезапустите
   API без пересоздания контейнера:

   ```bash
   make restart-api
   # или make restart
   ```

   `.env` примонтирован в контейнер read-only, поэтому приложение подхватывает новый
   секрет при старте процесса. Если webhook не запускать, статус платежа всё равно
   синхронизируется через `GET /api/v1/payments/{id}`.

4. Подготовьте переменные shell:

   ```bash
   export API="http://localhost:8000"
   export API_KEY="$(grep '^API_KEY=' .env | cut -d= -f2-)"
   export STRIPE_SECRET_KEY="$(grep '^STRIPE_SECRET_KEY=' .env | cut -d= -f2-)"
   export CUSTOMER="curl-buyer-$(date +%s)"
   ```

   `CUSTOMER` — уникальный `X-Customer-Id` для прогона, чтобы начать с нулевого баланса.

5. Проверьте доступность API и начальный баланс:

   ```bash
   curl -sS "$API/api/v1/wallet" \
     -H "X-API-Key: $API_KEY" \
     -H "X-Customer-Id: $CUSTOMER"
   ```

   Ожидается `balance: "0.00"`, `currency: "USD"`.

## 1. Успешное пополнение через Stripe

### 1.1. Создать пополнение

```bash
curl -sS -X POST "$API/api/v1/payments" \
  -H "X-API-Key: $API_KEY" \
  -H "X-Customer-Id: $CUSTOMER" \
  -H "Idempotency-Key: topup-success-1" \
  -H "Content-Type: application/json" \
  -d '{"amount":"100.00","currency":"USD","description":"Curl top-up"}' \
  -o /tmp/topup-success.json

cat /tmp/topup-success.json
```

Ожидается `201`, `status: "pending"`, `payment_id`, `client_secret`. Сохраните значения:

```bash
export PAYMENT_ID="$(python3 -c 'import json; print(json.load(open("/tmp/topup-success.json"))["payment_id"])')"
export CLIENT_SECRET="$(python3 -c 'import json; print(json.load(open("/tmp/topup-success.json"))["client_secret"])')"
export PI_ID="${CLIENT_SECRET%%_secret_*}"
```

### 1.2. Подтвердить PaymentIntent тестовой картой

Для тестового режима можно подтвердить PaymentIntent через Stripe API тестовым
`PaymentMethod` (аналог ввода карты `4242 4242 4242 4242` в форме):

```bash
curl -sS -u "$STRIPE_SECRET_KEY:" \
  -d "payment_method=pm_card_visa" \
  "https://api.stripe.com/v1/payment_intents/$PI_ID/confirm"
```

Ожидается `"status": "succeeded"`.

В терминале `make stripe-listen` появится событие `payment_intent.succeeded`, а в логах
API — `POST /api/v1/webhooks/stripe 200`.

### 1.3. Проверить платёж, баланс и историю

```bash
curl -sS "$API/api/v1/payments/$PAYMENT_ID" \
  -H "X-API-Key: $API_KEY" \
  -H "X-Customer-Id: $CUSTOMER"

curl -sS "$API/api/v1/wallet" \
  -H "X-API-Key: $API_KEY" \
  -H "X-Customer-Id: $CUSTOMER"

curl -sS "$API/api/v1/wallet/transactions" \
  -H "X-API-Key: $API_KEY" \
  -H "X-Customer-Id: $CUSTOMER"
```

Ожидается:

- платёж `succeeded`;
- баланс `100.00`;
- ровно одна транзакция `topup` на `+100.00`.

## 2. Идемпотентность и повторный webhook

### 2.1. Повторное создание с тем же `Idempotency-Key`

Повторите запрос из шага 1.1 с тем же `Idempotency-Key: topup-success-1` и тем же телом:

```bash
curl -sS -X POST "$API/api/v1/payments" \
  -H "X-API-Key: $API_KEY" \
  -H "X-Customer-Id: $CUSTOMER" \
  -H "Idempotency-Key: topup-success-1" \
  -H "Content-Type: application/json" \
  -d '{"amount":"100.00","currency":"USD","description":"Curl top-up"}'
```

Ожидается `201` с тем же `payment_id` и `client_secret`; второй PaymentIntent в Stripe
не создаётся.

Тот же ключ, но другое тело (например, `amount: "99.00"`):

```bash
curl -sS -w '\nHTTP %{http_code}\n' -X POST "$API/api/v1/payments" \
  -H "X-API-Key: $API_KEY" \
  -H "X-Customer-Id: $CUSTOMER" \
  -H "Idempotency-Key: topup-success-1" \
  -H "Content-Type: application/json" \
  -d '{"amount":"99.00","currency":"USD","description":"Curl top-up"}'
```

Ожидается `HTTP 409`, в `detail.code` — `idempotency_conflict`.

### 2.2. Повторная доставка webhook

В выводе `make stripe-listen` возьмите `event_id` успешного события (`evt_...`) и
перешлите его повторно:

```bash
stripe events resend evt_...
```

После этого снова запросите баланс и историю из шага 1.3. Ожидается, что баланс
останется `100.00`, а записей `topup` — ровно одна.

## 3. Отказ карты

Создайте новое пополнение с другим `Idempotency-Key`:

```bash
curl -sS -X POST "$API/api/v1/payments" \
  -H "X-API-Key: $API_KEY" \
  -H "X-Customer-Id: $CUSTOMER" \
  -H "Idempotency-Key: topup-decline-1" \
  -H "Content-Type: application/json" \
  -d '{"amount":"5.00","currency":"USD","description":"Curl declined top-up"}' \
  -o /tmp/topup-decline.json

export PAYMENT_DECLINE_ID="$(python3 -c 'import json; print(json.load(open("/tmp/topup-decline.json"))["payment_id"])')"
export CLIENT_SECRET_DECLINE="$(python3 -c 'import json; print(json.load(open("/tmp/topup-decline.json"))["client_secret"])')"
export PI_DECLINE_ID="${CLIENT_SECRET_DECLINE%%_secret_*}"
```

Подтвердите картой отказа `4000 0000 0000 0002`:

```bash
curl -sS -u "$STRIPE_SECRET_KEY:" \
  -d "payment_method=pm_card_visa_chargeDeclined" \
  "https://api.stripe.com/v1/payment_intents/$PI_DECLINE_ID/confirm"
```

Stripe вернёт ошибку с `decline_code: generic_decline`. Проверьте статус платежа и
баланс:

```bash
curl -sS "$API/api/v1/payments/$PAYMENT_DECLINE_ID" \
  -H "X-API-Key: $API_KEY" \
  -H "X-Customer-Id: $CUSTOMER"

curl -sS "$API/api/v1/wallet" \
  -H "X-API-Key: $API_KEY" \
  -H "X-Customer-Id: $CUSTOMER"

curl -sS "$API/api/v1/wallet/transactions" \
  -H "X-API-Key: $API_KEY" \
  -H "X-Customer-Id: $CUSTOMER"
```

Ожидается:

- платёж `failed`, `failure_code: "generic_decline"`;
- баланс остался `100.00`;
- новых записей в истории нет (по-прежнему одна `topup` на `100.00`).

## 4. Заказы: оплата, недостаток средств, возврат и выдача

На этом шаге баланс покупателя `100.00`.

### 4.1. Создать два заказа по 80.00

```bash
curl -sS -X POST "$API/api/v1/orders" \
  -H "X-API-Key: $API_KEY" \
  -H "X-Customer-Id: $CUSTOMER" \
  -H "Content-Type: application/json" \
  -d '{"amount":"80.00","currency":"USD","description":"Order A"}' \
  -o /tmp/order-a.json

curl -sS -X POST "$API/api/v1/orders" \
  -H "X-API-Key: $API_KEY" \
  -H "X-Customer-Id: $CUSTOMER" \
  -H "Content-Type: application/json" \
  -d '{"amount":"80.00","currency":"USD","description":"Order B"}' \
  -o /tmp/order-b.json

export ORDER_A="$(python3 -c 'import json; print(json.load(open("/tmp/order-a.json"))["order_id"])')"
export ORDER_B="$(python3 -c 'import json; print(json.load(open("/tmp/order-b.json"))["order_id"])')"
```

Оба заказа в статусе `awaiting_payment`.

### 4.2. Оплатить первый заказ

```bash
curl -sS -X POST "$API/api/v1/orders/$ORDER_A/pay" \
  -H "X-API-Key: $API_KEY" \
  -H "X-Customer-Id: $CUSTOMER"
```

Ожидается `200`, `status: "paid"`, `wallet_balance: "20.00"`.

### 4.3. Попытка оплатить второй заказ при балансе 20.00

```bash
curl -sS -w '\nHTTP %{http_code}\n' -X POST "$API/api/v1/orders/$ORDER_B/pay" \
  -H "X-API-Key: $API_KEY" \
  -H "X-Customer-Id: $CUSTOMER"
```

Ожидается `HTTP 402`, `detail.code: "insufficient_funds"`. Заказ B остаётся
`awaiting_payment`, баланс — `20.00`.

### 4.4. Повторная оплата уже оплаченного заказа

```bash
curl -sS -X POST "$API/api/v1/orders/$ORDER_A/pay" \
  -H "X-API-Key: $API_KEY" \
  -H "X-Customer-Id: $CUSTOMER"
```

Ожидается `200`, `status: "paid"`, `idempotent: true`; повторного списания нет.

### 4.5. Отмена оплаченного заказа и возврат

```bash
curl -sS -X POST "$API/api/v1/orders/$ORDER_A/cancel" \
  -H "X-API-Key: $API_KEY" \
  -H "X-Customer-Id: $CUSTOMER"
```

Ожидается `200`, `status: "cancelled"`, `refunded_amount: "80.00"`,
`wallet_balance: "100.00"`.

Повторите отмену ещё раз:

```bash
curl -sS -X POST "$API/api/v1/orders/$ORDER_A/cancel" \
  -H "X-API-Key: $API_KEY" \
  -H "X-Customer-Id: $CUSTOMER"
```

Ожидается `200` и тот же результат; второго возврата нет.

### 4.6. Оплатить второй заказ, выдать и проверить запрет отмены

Теперь на балансе достаточно денег:

```bash
curl -sS -X POST "$API/api/v1/orders/$ORDER_B/pay" \
  -H "X-API-Key: $API_KEY" \
  -H "X-Customer-Id: $CUSTOMER"
```

Ожидается `200`, `status: "paid"`, `wallet_balance: "20.00"`.

Отметьте выдачу:

```bash
curl -sS -X POST "$API/api/v1/orders/$ORDER_B/deliver" \
  -H "X-API-Key: $API_KEY" \
  -H "X-Customer-Id: $CUSTOMER"
```

Ожидается `200`, `status: "delivered"`.

Попробуйте отменить доставленный заказ:

```bash
curl -sS -w '\nHTTP %{http_code}\n' -X POST "$API/api/v1/orders/$ORDER_B/cancel" \
  -H "X-API-Key: $API_KEY" \
  -H "X-Customer-Id: $CUSTOMER"
```

Ожидается `HTTP 409`, `detail.code: "order_delivered"`, баланс остаётся `20.00`.

### 4.7. Проверить итоговую историю

```bash
curl -sS "$API/api/v1/wallet/transactions" \
  -H "X-API-Key: $API_KEY" \
  -H "X-Customer-Id: $CUSTOMER"
```

В истории должны быть операции:

1. `topup` `+100.00`;
2. `order_payment` `-80.00` по заказу A;
3. `order_refund` `+80.00` по заказу A;
4. `order_payment` `-80.00` по заказу B.

Итоговый баланс — `20.00`.

## 5. Проверка подписи webhook

Невалидная подпись должна возвращать `400`:

```bash
curl -sS -o /dev/null -w '%{http_code}\n' -X POST "$API/api/v1/webhooks/stripe" \
  -H "Content-Type: application/json" \
  -H "Stripe-Signature: t=1,v1=bad" \
  -d '{"id":"evt_bad","type":"payment_intent.succeeded","data":{"object":{}}}'
```

Ожидается `400`.

## 6. Конкурентные сценарии

Гонки `pay`/`pay` и `pay`/`cancel`, а также кейс «100.00 на балансе и два заказа по
80.00 одновременно» воспроизводятся автоматическими тестами:

```bash
uv run pytest -q
# или make test
```

Они проверяют, что при конкурентных запросах списание/возврат происходят ровно один
раз, а итоговый баланс согласован с историей.

## Тестовые карты Stripe

| Карта | Результат |
|---|---|
| `4242 4242 4242 4242` | успешная оплата |
| `4000 0000 0000 0002` | отказ, `generic_decline` |

Для тестовых карт подходит любой будущий срок действия и любой CVC из трёх цифр.
В demo-странице (`http://localhost:8000/`) эти же сценарии можно пройти через
Stripe Elements без ручного вызова Stripe API.

## 7. Как показать идемпотентность и гонки: Swagger и demo-страница

Swagger UI: **http://localhost:8000/docs**. Для запросов вводите `X-API-Key` и
`X-Customer-Id`; у `POST /api/v1/payments` также нужен `Idempotency-Key`.

### 7.1. Повторное подтверждение платежа (Stripe webhook)

В Swagger нельзя вручную отправить валидный webhook: эндпоинт проверяет
`Stripe-Signature`, а подпись вычисляется секретом `STRIPE_WEBHOOK_SECRET`.
Поэтому показываем через реальный Stripe CLI:

1. Запустите `make stripe-listen` и проведите успешное пополнение (через demo-страницу
   или `curl` из раздела 1).
2. В выводе `stripe listen` найдите `evt_...` события `payment_intent.succeeded`.
3. Перешлите его повторно:
   ```bash
   stripe events resend evt_...
   ```
4. В demo-странице нажмите «Обновить» (или запросите `GET /api/v1/wallet` и
   `GET /api/v1/wallet/transactions`). Баланс и история не меняются: одна операция
   `topup`. В БД повторный `event_id` отсекается `stripe_webhook_events`, а повторное
   подтверждение того же платежа с новым `event_id` — проверкой статуса `succeeded`.

Автотесты: `test_topup_lifecycle_duplicate_webhook_and_history` (повтор с тем же
`event_id` и с новым `event_id`).

### 7.2. Повторная оплата заказа (`pay`)

Через Swagger:

1. Создайте заказ `POST /api/v1/orders`.
2. Выполните `POST /api/v1/orders/{order_id}/pay` — ответ `200`, `idempotent: false`,
   баланс уменьшился, в истории одна `order_payment`.
3. Нажмите Execute ещё раз с тем же `order_id` — ответ `200`, `status: "paid"`,
   `idempotent: true`, `wallet_balance` не изменился, новых списаний в истории нет.

Через demo-страницу: после оплаты у заказа остаётся кнопка **«Повторить оплату»** —
она отправляет тот же `POST .../pay`, показывает сообщение «Заказ уже был оплачен —
повторного списания нет», а история и баланс не меняются.

Автотест: `test_insufficient_funds_and_duplicate_pay` (два одновременных `pay` дают
один `order_payment`).

### 7.3. Повторная отмена оплаченного заказа (`cancel`)

Через Swagger:

1. Оплатите заказ.
2. Выполните `POST /api/v1/orders/{order_id}/cancel` — ответ `200`,
   `status: "cancelled"`, `refunded_amount` равен сумме заказа, `idempotent: false`,
   баланс вернулся, в истории одна `order_refund`.
3. Нажмите Execute ещё раз — ответ `200`, `idempotent: true`, баланс тот же,
   второй `order_refund` в истории не появился.

Через demo-страницу: у отменённого заказа есть кнопка **«Повторить отмену»** —
сообщение «Заказ уже был отменён — повторного возврата нет», баланс и история не
меняются. Флаг `idempotent` в ответе `cancel` как раз показывает, был ли возврат
выполнен этим запросом или заказ уже был отменён ранее.

Важно: `pay` и `cancel` не используют `Idempotency-Key` — идемпотентность
обеспечивается статусом заказа и блокировкой строки (`SELECT ... FOR UPDATE`).
Если повторить отмену того же заказа с другим `Idempotency-Key` (или без него),
второго возврата всё равно не будет: вернётся `200` с `idempotent: true`.

Автотест: `test_duplicate_cancel_returns_money_once` (две одновременные отмены с
разными `Idempotency-Key`: одна с `idempotent: false`, вторая с `idempotent: true`,
возврат ровно один; третья отмена с ещё одним ключом — `idempotent: true`).

### 7.4. Одновременные `pay` и `cancel` одного заказа

Последовательно в Swagger этот кейс не воспроизвести — запросы должны прийти
параллельно. Варианты показа:

- **Demo-страница:** у заказа в статусе `awaiting_payment` нажмите кнопку
  **«Pay + Cancel»** — страница отправляет оба запроса одновременно через
  `Promise.allSettled` и показывает исход. После обновления заказ `cancelled`,
  баланс равен исходному, в истории либо одна `order_payment` + одна `order_refund`,
  либо ни одной операции по заказу (если отмена успела первой).
- **Два терминала / curl:** одновременно запустите
  `curl -X POST .../orders/{id}/pay` и `curl -X POST .../orders/{id}/cancel`,
  затем проверьте `GET /api/v1/orders/{id}`, `GET /api/v1/wallet` и
  `GET /api/v1/wallet/transactions`.
- **Автотест:** `test_concurrent_pay_and_cancel_same_order` (15 итераций). Допустимые
  исходы:
  - `cancel` успел первым → `pay` получает `409 order_cancelled`; заказ `cancelled`;
  - `pay` успел первым → `cancel` возвращает деньги; оба `200`, заказ `cancelled`,
    в истории `order_payment` и `order_refund`, баланс в итоге исходный.

В обоих случаях итоговый статус `cancelled`, баланс согласован с историей, а клиент
получает понятный ответ (`200` с `idempotent`/`refunded_amount` или `409` с кодом
`order_cancelled`).
