# Технический план доработки payment_service под требования ТЗ

## 1. Цель и границы

Превратить текущую заготовку сервиса платежей в сервис кошелька покупателя:

- пополнение кошелька через Stripe (test/sandbox) с возможностью узнать статус позже;
- оплата заказа с баланса с атомарной проверкой средств;
- отмена заказа до выдачи товара и возврат денег в кошелёк;
- история пополнений, списаний и возвратов, согласованная с балансом и статусами;
- идемпотентность повторных запросов и повторных подтверждений от платёжного оператора;
- корректность при конкурентных запросах: два списания с одного баланса, повторное списание/отмена, одновременные оплата и отмена одного заказа;
- удаление RabbitMQ: асинхронные доставки заменяются outbox-таблицей в PostgreSQL.

Вне рамок: реальный эквайринг/вывод средств, доставка цифрового товара (только смена статуса заказа), полноценный фронтенд. Для проверки Stripe допустим отдельный demo-скрипт; минимальная HTML-страница с Stripe.js — опциональна.

## 2. Исходное состояние репозитория и что в нём не так

Сейчас есть:

- FastAPI + SQLAlchemy async + PostgreSQL + Alembic;
- таблицы `payments` и `outbox`;
- `POST/GET /api/v1/payments` с `Idempotency-Key`, но без привязки к покупателю/кошельку;
- RabbitMQ (`aio-pika`): `OutboxProcessor` публикует `payment.created`, отдельный consumer эмулирует платёжный шлюз (`app/utils/payment_emulator.py`), обновляет статус и отправляет webhook;
- нет кошелька, заказов, проводок (транзакций), возвратов, Stripe и тестов.

Проблемы, которые нужно устранить:

1. Гонка идемпотентности в `PaymentService.create_payment`: `get_by_idempotency_key` → `create` без обработки уникального конфликта; параллельные запросы с одним ключом дадут `IntegrityError`.
2. `managed_db_session` открывает `async with db_session.begin()`, затем отдельно вызывает `commit()`. Транзакциями должны управлять методы сервисов явно.
3. Outbox-процессор выбирает события без `FOR UPDATE SKIP LOCKED` — при нескольких экземплярах возможна дублирующая публикация; нет backoff/ошибок.
4. Consumer меняет статус платежа без проверки текущего состояния и без блокировки — повторная доставка сообщения может повторно начислить деньги (после появления кошелька это критично).
5. Эмулятор шлюза (`random`, задержка 2–5 сек) не соответствует Stripe и не даёт управляемых кейсов успех/отказ.
6. `Base.metadata.create_all` в lifespan конфликтует с Alembic.
7. Docker: `DATABASE_URL` из `.env.example` указывает на `localhost`, а API работает в контейнере; в `docker-compose.yml` лишние RabbitMQ/consumer; `Dockerfile` использует `uv sync --frozen` без закоммиченного `uv.lock`.
8. Нет тестов; `test_api.sh` проверяет только создание/чтение платежа и зависит от `jq`.

## 3. Ключевые решения и допущения

1. **Идентификация покупателя.** Сервис остаётся API с сервисным ключом `X-API-Key`. Покупатель задаётся обязательным заголовком `X-Customer-Id` (строка 1–64, `[A-Za-z0-9_-]`). Все данные (кошельки, платежи, заказы, история) привязаны к `customer_id`; чужой ресурс возвращает 404. Один и тот же `customer_id` с разных устройств = один кошелёк.
2. **Кошелёк — на покупателя и валюту.** Уникальность `(customer_id, currency)`. Поддержка валют `USD`, `EUR`, `RUB` (как в текущей схеме), без конвертации; по умолчанию для демо — `USD`. Для Stripe суммы переводятся в минимальные единицы валюты (для USD/EUR/RUB — центы).
3. **Деньги — только `Decimal`/`Numeric(14,2)`**, никаких `float` в БД и расчётах. Суммы > 0, не более 2 знаков после запятой.
4. **Баланс хранится в `wallets.balance` и меняется только в транзакции с блокировкой строки кошелька.** Каждое изменение баланса сопровождается записью в append-only таблица `wallet_transactions` с `balance_after`. Уникальные ограничения `wallet_transactions` — страховка от двойного начисления/списания.
5. **Идемпотентность:**
   - создание пополнения — по `Idempotency-Key` в рамках `customer_id` (уникальный индекс + повторный возврат того же платежа);
   - оплата/отмена заказа — идемпотентны по состоянию заказа: повторный запрос по уже оплаченному/отменённому заказу возвращает 200 с текущим результатом и не создаёт новую проводку; работает с любого устройства и не зависит от хранения ответа;
   - webhook Stripe — дедупликация по `event_id` + блокировка платежа + уникальность записей `wallet_transactions`.
6. **Источник истины по пополнению — Stripe webhook.** Плюс fallback: `GET /payments/{id}` для нетерминального платежа может запросить статус PaymentIntent в Stripe и применить ту же идемпотентную функцию перехода (полезно локально и если webhook задержался).
7. **RabbitMQ удаляется.** Outbox в PostgreSQL остаётся для исходящих уведомлений (webhook покупателю), обрабатывается in-process воркером в API через `SELECT ... FOR UPDATE SKIP LOCKED`. Входящий Stripe webhook обрабатывается синхронно в HTTP-запросе (быстрая транзакция в БД), без брокера.
8. **Статус платежа:** сохраняем существующий `PaymentStatus` (`pending`, `succeeded`, `failed`), не добавляя новый enum-статус. `payment_intent.canceled` маппится в `failed` с `failure_code='canceled'`. Это упрощает миграцию нативного PostgreSQL enum.
9. **Статус заказа:** `awaiting_payment`, `paid`, `cancelled`, `delivered`.
10. **Выдача товара:** эндпоинт `POST /api/v1/orders/{order_id}/deliver` (сервисный, под `X-API-Key`) переводит `paid` → `delivered`. После `delivered` отмена запрещена.

## 4. Модель данных

### 4.1 Новые таблицы

**`wallets`**
- `id` PK (integer)
- `customer_id` varchar(64) NOT NULL
- `currency` varchar(3) NOT NULL
- `balance` numeric(14,2) NOT NULL DEFAULT 0
- `created_at`, `updated_at` timestamptz NOT NULL DEFAULT now()
- `UNIQUE (customer_id, currency)` — `uq_wallets_customer_currency`
- `CHECK (balance >= 0)` — `ck_wallets_balance_nonnegative`
- индекс по `customer_id`

**`wallet_transactions`** (append-only история транзакций)
- `id` PK (bigint/integer)
- `wallet_id` FK `wallets.id` NOT NULL, индекс
- `kind` — `topup` | `order_payment` | `order_refund` (string/enum non-native)
- `amount` numeric(14,2) NOT NULL — знаковая: плюс для пополнения/возврата, минус для оплаты заказа
- `balance_after` numeric(14,2) NOT NULL
- `reference_id` varchar(36) NOT NULL — `payment_id` для topup, `order_id` для оплаты/возврата
- `description` varchar(255) NULL
- `created_at` timestamptz NOT NULL DEFAULT now()
- `UNIQUE (wallet_id, kind, reference_id)` — `uq_wallet_transactions_wallet_kind_ref` (нельзя дважды списать/зачислить одно и то же)
- `CHECK (amount <> 0)`
- индекс `(wallet_id, id DESC)` для истории

Записи `wallet_transactions` не обновляются и не удаляются. `balance_after` заполняется в той же транзакции после изменения `wallets.balance`.

**`orders`**
- `id` PK
- `order_id` varchar(36) UNIQUE NOT NULL (публичный UUID)
- `customer_id` varchar(64) NOT NULL, индекс
- `amount` numeric(14,2) NOT NULL, `CHECK (amount > 0)`
- `currency` varchar(3) NOT NULL
- `description` varchar(255) NULL
- `status` `awaiting_payment` | `paid` | `cancelled` | `delivered` NOT NULL DEFAULT `awaiting_payment`
- `created_at`, `paid_at`, `cancelled_at`, `delivered_at` timestamptz
- индекс `(customer_id, created_at DESC)`

**`stripe_webhook_events`**
- `id` PK
- `event_id` varchar(255) UNIQUE NOT NULL
- `event_type` varchar(100) NOT NULL
- `payment_id` varchar(36) NULL
- `payload` JSON NOT NULL
- `processed_at` timestamptz NOT NULL DEFAULT now()
- `created_at` timestamptz NOT NULL DEFAULT now()

Запись события и применение эффекта — в одной транзакции. Если обработка упала, транзакция откатилась, событие не сохранено, Stripe повторит доставку. Дубликат `event_id` → 200 без повторного эффекта.

### 4.2 Изменения существующих таблиц

**`payments`** (пополнения через Stripe):
- добавить `customer_id` varchar(64) NOT NULL (при миграции для существующих строк server_default `'legacy'`, затем убрать default);
- добавить `stripe_payment_intent_id` varchar(255) NULL UNIQUE;
- добавить `stripe_client_secret` varchar(500) NULL;
- добавить `failure_code` varchar(100) NULL, `failure_message` varchar(500) NULL;
- `webhook_url` varchar(500) сделать NULL (необязательный исходящий webhook покупателю);
- убрать глобальный уникальный индекс по `idempotency_key`, добавить `UNIQUE (customer_id, idempotency_key)` — `uq_payments_customer_idempotency`;
- `amount` привести к numeric(14,2);
- статус оставить существующим enum `paymentstatus` (`PENDING`, `SUCCEEDED`, `FAILED`).

**`outbox`**: добавить `next_attempt_at` timestamptz NULL и `last_error` text NULL; индекс по `(processed_at, next_attempt_at, id)`. Остальные колонки сохранить.

### 4.3 Машины состояний

**Пополнение (`payments.status`):**
- `pending` → `succeeded`: успешное подтверждение Stripe; начислить ровно один `topup` в `wallet_transactions`; `processed_at=now()`;
- `pending` → `failed`: отказ/отмена; баланс не меняется; заполнить `failure_code/message`, `processed_at`;
- `failed` → `succeeded`: возможен, если покупатель повторил подтверждение того же PaymentIntent и оно прошло; начислить один раз (уникальность `wallet_transactions`);
- `succeeded` — терминальный: успех всегда выигрывает; повторные/запоздавшие `failed`/`canceled` игнорируются;
- событие `failed` не понижает `succeeded`; повторный `failed` не меняет уже `failed`.

**Заказ (`orders.status`):**
- `awaiting_payment` → `paid` (списание с кошелька, транзакция `order_payment`) или → `cancelled` (без проводки, если заказ ещё не оплачен);
- `paid` → `delivered` (без проводки) или → `cancelled` (возврат в кошелёк, транзакция `order_refund`);
- `cancelled`, `delivered` — терминальные.

Правила API:
- оплата: если заказ уже `paid` → 200 идемпотентно (без второго списания); если `cancelled`/`delivered` → 409; если денег не хватает → 402, заказ остаётся `awaiting_payment`, проводки нет;
- отмена: если уже `cancelled` → 200 идемпотентно (повторного возврата нет); если `delivered` → 409; если `awaiting_payment` → `cancelled` без возврата; если `paid` → возврат один раз и `cancelled`;
- доставка: только из `paid` → `delivered`; повторный `deliver` на `delivered` → 200; иначе 409.

## 5. API

Общие правила:

- Все `/api/v1/*`, кроме `/api/v1/webhooks/stripe`, требуют `X-API-Key` (существующая проверка).
- Покупательские эндпоинты дополнительно требуют `X-Customer-Id`; отсутствие/невалидный формат → 400/422.
- Ошибки в едином формате: `HTTPException(status_code=..., detail={"code": "...", "message": "..."})`. Коды: `insufficient_funds`, `order_cancelled`, `order_delivered`, `order_not_paid`, `idempotency_conflict`, `invalid_signature`, `stripe_error`.
- Денежные поля в JSON — строки/числа с 2 знаками (`"100.00"`), при валидации использовать `Decimal`.

### 5.1 Пополнения (эволюция существующих `/payments`)

**`POST /api/v1/payments`** — создать пополнение.
Заголовки: `X-API-Key`, `X-Customer-Id`, `Idempotency-Key` (обязателен).
Тело:
```json
{"amount": "100.00", "currency": "USD", "description": "Top up", "payment_metadata": {}, "webhook_url": "https://..."}
```
`webhook_url` необязателен. Ответ `201` (или `202`) — как в текущем коде, но с `client_secret`:
```json
{"payment_id": "uuid", "status": "pending", "amount": "100.00", "currency": "USD",
 "client_secret": "pi_..._secret_...", "created_at": "..."}
```
Логика:
1. Валидировать сумму/валюту (>0, 2 знака, валюта из разрешённых).
2. Найти существующий платёж по `(customer_id, idempotency_key)`. Если есть и сумма/валюта/описание совпадают — вернуть его (тот же `client_secret`), если payload другой → 409 `idempotency_conflict`.
3. Иначе вставить `payments` со статусом `pending` и `payment_id=uuid4`; при гонке по уникальному ключу откатиться, прочитать существующую запись и идти по п.2.
4. Вызвать Stripe: создать PaymentIntent (minor units, currency в lower case, `automatic_payment_methods[enabled]=true`, `metadata={"payment_id": ..., "customer_id": ...}`, `description`, `Idempotency-Key = "topup:{payment_id}"`). Сохранить `stripe_payment_intent_id`, `stripe_client_secret` в `payments`.
5. Если Stripe вернул ошибку — не менять баланс; вернуть 502/400 `stripe_error` (запись можно оставить `pending` без intent id; повтор с тем же ключом повторит создание с тем же Stripe idempotency key).

**`GET /api/v1/payments/{payment_id}`** — состояние пополнения (в т.ч. после возврата на страницу позже).
- Возвращает `payment_id`, `status`, `amount`, `currency`, `description`, `created_at`, `processed_at`, `failure_code`, `failure_message`.
- Чужая запись → 404.
- Для `status != succeeded` при наличии `stripe_payment_intent_id` и настроенном Stripe: retrieve PaymentIntent и применить статус (`succeeded` → начислить один раз; `canceled` → failed `canceled`; при `last_payment_error` → failed с кодом/сообщением). Ошибку сети Stripe при GET не ронять запрос: залогировать и вернуть текущее состояние из БД.
- До подтверждения: `pending`; после успеха: `succeeded` и деньги в кошельке; при отказе: `failed`, баланс не увеличен.

**`GET /api/v1/payments`** — список пополнений покупателя (пагинация `limit`/`offset` или `before_id`), чтобы видеть историю; дополнительно история пополнений есть в истории транзакций кошелька.

**`POST /api/v1/webhooks/stripe`** — приём событий Stripe.
- Без `X-API-Key`. Сырое тело запроса (`await request.body()`) + заголовок `Stripe-Signature`; проверка подписи и timestamp tolerance (стандарт Stripe; через `stripe.Webhook.construct_event` или HMAC-SHA256 `t.payload` с `hmac.compare_digest`). Невалидная подпись → 400 `invalid_signature`.
- Обрабатываемые типы: `payment_intent.succeeded`, `payment_intent.payment_failed`, `payment_intent.canceled`. Остальные → 200 ignored.
- Найти `Payment` по `stripe_payment_intent_id` (fallback `metadata.payment_id`). Если не найден — 200 + warning в лог (чтобы Stripe не ретраил чужие события бесконечно).
- Алгоритм и транзакция — см. раздел 6.
- Дубликат `event_id` или повтор того же статуса → 200 без изменения баланса.
- При ошибке БД/обработки — 500, транзакция откатилась, Stripe повторит доставку.

### 5.2 Кошелёк

**`GET /api/v1/wallet`** — текущий остаток.
- Заголовки `X-API-Key`, `X-Customer-Id`.
- Опциональный query `currency` (если не задан — вернуть список всех кошельков покупателя).
- Ответ: `{"customer_id": "...", "currency": "USD", "balance": "100.00"}` или `{"balances": [...]}`. GET не создаёт кошелёк; отсутствующий кошелёк = баланс `0.00` (можно вернуть объект с нулём).

**`GET /api/v1/wallet/transactions`** — история пополнений/списаний/возвратов.
- Фильтр `currency` (опционально), пагинация (`limit` по умолчанию 50, max 200; `before_id`).
- Элемент: `id`, `kind` (`topup`/`order_payment`/`order_refund`), `amount`, `balance_after`, `reference_id`, `description`, `created_at`, `currency`.
- Сортировка по `id DESC`. Сумма/знак согласованы с балансом.

### 5.3 Заказы

**`POST /api/v1/orders`** — создать заказ (ожидает оплаты).
Заголовки `X-API-Key`, `X-Customer-Id`.
Тело: `{"amount": "80.00", "currency": "USD", "description": "Order 1"}`.
Ответ `201`: `{"order_id": "uuid", "status": "awaiting_payment", "amount": "80.00", "currency": "USD", "created_at": "..."}`.

**`GET /api/v1/orders/{order_id}`** — статус заказа (чужой → 404), поля включая `paid_at`, `cancelled_at`, `delivered_at`.

**`GET /api/v1/orders`** — список заказов покупателя (опционально, с пагинацией).

**`POST /api/v1/orders/{order_id}/pay`** — оплата с кошелька.
Ответ 200:
```json
{"order_id": "...", "status": "paid", "amount": "80.00", "currency": "USD",
 "wallet_balance": "20.00"}
```
Ошибки: 402 `insufficient_funds` (с `balance` и `required`), 409 `order_cancelled`/`order_delivered`, 404. Повторный запрос по уже `paid` заказу → 200 без второго списания.

**`POST /api/v1/orders/{order_id}/cancel`** — отмена до выдачи.
Ответ 200:
```json
{"order_id": "...", "status": "cancelled", "refunded_amount": "80.00",
 "currency": "USD", "wallet_balance": "100.00"}
```
- `awaiting_payment` → `cancelled`, `refunded_amount: "0.00"`;
- `paid` → возврат, `refunded_amount == amount`;
- повторный запрос по `cancelled` → 200 с тем же результатом, без второго возврата (если заказ был оплачен — `refunded_amount == amount`, если не был — `0.00`);
- `delivered` → 409 `order_delivered`.

**`POST /api/v1/orders/{order_id}/deliver`** — выдать товар (сервисный эндпоинт, `X-API-Key`; покупательский `X-Customer-Id` не обязателен, но заказ ищется по `order_id`).
- `paid` → `delivered` (200); `delivered` → 200 идемпотентно; иначе 409 `order_not_paid`/`order_cancelled`.

## 6. Транзакции, блокировки и конкурентные сценарии

Общие правила реализации:

- Каждый изменяющий метод сервиса открывает одну транзакцию: `async with self.session.begin():` (или `session.begin_nested()` не нужен). Убрать `@managed_db_session` с роутов; middleware сессии можно оставить, но закрытие/rollback — стандартными средствами SQLAlchemy.
- Для блокирующих выборок: `select(...).with_for_update().execution_options(populate_existing=True)`.
- Единый порядок блокировок, чтобы исключить deadlock:
  - операции с заказом: сначала `orders` `FOR UPDATE`, затем `wallets` `FOR UPDATE`;
  - пополнение (webhook): сначала `payments` `FOR UPDATE`, затем `wallets` `FOR UPDATE`;
  - заказ и платёж никогда не блокируются в одной транзакции.
- Кошелёк создаётся лениво в той же транзакции: `INSERT INTO wallets(customer_id, currency, balance) VALUES (...0) ON CONFLICT DO NOTHING`, затем `SELECT ... FOR UPDATE`.
- Все проверки статусов и баланса выполняются после захвата блокировки. Уникальные индексы — дополнительная защита; при `IntegrityError` по `wallet_transactions`/идемпотентности транзакция откатывается, внешний код может вернуть текущее состояние/409.
- Никаких сетевых вызовов внутри транзакции с блокировками (кроме Stripe webhook retrieve на GET — его выполнять до захвата блокировки, а применять результат в короткой транзакции).

### 6.1 Оплата заказа (`pay`)

Псевдо-алгоритм:
1. Начать транзакцию.
2. `SELECT order WHERE order_id=:id AND customer_id=:cid FOR UPDATE`.
3. Нет → 404. `status == paid` → вернуть 200 текущие данные (баланс кошелька читается без изменения) — идемпотентность. `status in (cancelled, delivered)` → 409 соответствующий код.
4. `ensure_wallet(customer_id, order.currency)` + `SELECT wallet FOR UPDATE`.
5. Если `wallet.balance < order.amount` → бросить 402 `insufficient_funds` с `balance`/`required`. Транзакция откатывается, заказ остаётся `awaiting_payment`, история транзакций пуста.
6. `wallet.balance -= order.amount`; `updated_at=now()`.
7. Вставить транзакцию: `kind=order_payment`, `amount=-order.amount`, `balance_after=wallet.balance`, `reference_id=order_id`.
8. `order.status=paid`, `paid_at=now()`.
9. Опционально outbox-событие уведомления (если нужно) в этой же транзакции.
10. Commit и вернуть ответ.

**Кейс из ТЗ «$100, два заказа по $80 одновременно»:** обе транзакции берут блокировку своего заказа, затем конкурируют за строку одного кошелька. Первая списывает $80, коммитит, баланс $20. Вторая после получения блокировки перечитывает баланс (READ COMMITTED + `FOR UPDATE` даёт актуальную версию строки) и получает 402. Итог: один заказ `paid`, второй `awaiting_payment`, баланс $20, ровно одна запись `order_payment`. Никаких отрицательных балансов.

### 6.2 Отмена заказа (`cancel`)

1. Транзакция; `SELECT order WHERE order_id AND customer_id FOR UPDATE`.
2. Нет → 404.
3. `status == cancelled` → 200 идемпотентно. `refunded_amount` определять по `paid_at IS NOT NULL` (или наличию транзакция `order_refund`), баланс читать из кошелька. Второй возврат не делать.
4. `status == delivered` → 409 `order_delivered`.
5. `status == awaiting_payment`: `status=cancelled`, `cancelled_at=now()`, транзакцию не создавать, вернуть `refunded_amount: 0`.
6. `status == paid`: `ensure_wallet` + `SELECT wallet FOR UPDATE`; `wallet.balance += order.amount`; вставить транзакцию `kind=order_refund`, `amount=+order.amount`, `balance_after=wallet.balance`, `reference_id=order_id`; `status=cancelled`, `cancelled_at=now()`; вернуть `refunded_amount=order.amount`.
7. Commit.

**Повторная отмена с другого устройства:** второй запрос ждёт блокировку, видит `cancelled`, возвращает 200 без новой проводки; уникальность `(wallet_id, order_refund, order_id)` страхует.

### 6.3 Конкурентные оплата и отмена одного заказа

Оба запроса блокируют строку `orders` `FOR UPDATE`, поэтому выполняются строго последовательно. Допустимые исходы:

1. **Оплата захватила блокировку первой:**
   - pay: 200 `paid`, списание `order_payment`, баланс уменьшен;
   - cancel после коммита pay: видит `paid`, делает возврат `order_refund`, ставит `cancelled`, 200;
   - итог: заказ `cancelled`, баланс равен исходному, в `wallet_transactions` две записи (`-amount` и `+amount`), оба ответа успешны и согласованы с историей.
2. **Отмена захватила блокировку первой:**
   - cancel: `awaiting_payment` → `cancelled`, 200, `refunded_amount: 0`, история транзакций пуста;
   - pay после коммита cancel: видит `cancelled`, 409 `order_cancelled`, списания нет;
   - итог: заказ `cancelled`, баланс не менялся, в `wallet_transactions` нет записей.

Оба исхода допустимы и детерминированы порядком захвата блокировки. Недопустимые состояния (двойное списание, возврат без списания, `paid` при отмене, отрицательный баланс) невозможны. Тест должен принимать оба исхода и проверять инварианты: `balance == initial + sum(wallet_transactions.amount)`, статус `cancelled`, количество проводок 0 или 2, коды ответов согласованы.

### 6.4 Webhook пополнения (`Stripe`)

1. Проверить подпись по сырому телу **до** парсинга/бизнес-логики; ошибка → 400.
2. Извлечь `event_id`, `type`, `data.object` (PaymentIntent).
3. Открыть транзакцию:
   - `INSERT INTO stripe_webhook_events (event_id, ...) ON CONFLICT (event_id) DO NOTHING RETURNING id`. Если пусто → дубликат, commit/rollback и 200.
   - Если тип не обрабатывается → commit и 200.
   - `SELECT payment WHERE stripe_payment_intent_id=:pi_id FOR UPDATE` (fallback по metadata `payment_id`). Нет → 200 + лог.
   - Если `payment.status == succeeded` → commit и 200 (успех терминален).
   - `payment_intent.succeeded`:
     - `ensure_wallet(payment.customer_id, payment.currency)` + `SELECT wallet FOR UPDATE`;
     - `wallet.balance += payment.amount`; вставить транзакцию `kind=topup`, `amount=+payment.amount`, `balance_after`, `reference_id=payment.payment_id`;
     - `payment.status=succeeded`, `processed_at=now()`, очистить failure-поля;
     - при наличии `webhook_url` вставить outbox-событие `payment.succeeded`.
   - `payment_intent.payment_failed` / `payment_intent.canceled`:
     - только если `payment.status == pending` (не понижать `succeeded`), выставить `failed`, `processed_at`, `failure_code`/`failure_message` из `last_payment_error` или `'canceled'`;
     - баланс не менять; outbox `payment.failed` только если статус реально изменился.
4. Commit → 200 JSON `{"received": true}`. Любое исключение → rollback и 500 (Stripe повторит).

**Повторное подтверждение того же платежа** (тот же `event_id` или тот же PaymentIntent с новым событием): первое — отсекается уникальным `event_id`; второе — блокируется `payments`, видит `succeeded`, ничего не делает. Плюс уникальность записей `wallet_transactions`. На балансе всегда ровно одно пополнение.

### 6.5 Outbox (вместо RabbitMQ)

- В таблицу `outbox` пишем события в той же транзакции, что и изменение доменной сущности.
- `OutboxProcessor` (in-process asyncio task, запускается в lifespan; при необходимости отдельный процесс тем же кодом) в цикле раз в `OUTBOX_POLL_INTERVAL_SECONDS`:
  - открывает короткую транзакцию;
  - `SELECT * FROM outbox WHERE processed_at IS NULL AND (next_attempt_at IS NULL OR next_attempt_at <= now()) AND retry_count < :max ORDER BY id LIMIT :batch FOR UPDATE SKIP LOCKED`;
  - для каждого события отправляет исходящий webhook (если event type требует) с таймаутом; при успехе `processed_at=now()`, `last_error=NULL`; при ошибке `retry_count += 1`, `last_error`, `next_attempt_at = now() + min(2**retry_count, 60) seconds`;
  - commit. События с `retry_count >= max` (например 5) логируются как failed и больше не выбираются (не помечать успешными).
- Доставка webhook — at-least-once; получателю передаётся `event_id` для дедупликации. TLS-проверку не отключать (`verify=False` убрать), использовать таймаут и `follow_redirects=False`.
- In-process воркер безопасен при нескольких инстансах благодаря `SKIP LOCKED`. В тестах воркер можно отключать флагом или dependency.

## 7. Интеграция со Stripe (sandbox/test)

### 7.1 Конфигурация

Добавить в `app/config.py` (и плейсхолдеры в `.env.example`, реальные значения — только в локальный `.env`, не в git):

```
STRIPE_SECRET_KEY=sk_test_...
STRIPE_WEBHOOK_SECRET=whsec_...
STRIPE_PUBLISHABLE_KEY=pk_test_...   # опционально, только для браузерной демо-страницы
STRIPE_API_BASE=https://api.stripe.com   # опционально для тестов/прокси
OUTBOX_POLL_INTERVAL_SECONDS=1
OUTBOX_MAX_RETRIES=5
```

Для работы нужно от пользователя:
- `STRIPE_SECRET_KEY` тестового аккаунта (`sk_test_...`) — для создания/чтения PaymentIntent;
- `STRIPE_WEBHOOK_SECRET` (`whsec_...`) — из `stripe listen --forward-to localhost:8000/api/v1/webhooks/stripe` или из Dashboard → Developers → Webhooks для тестового endpoint (публичный туннель, если локально нет Stripe CLI);
- сетевой доступ к `api.stripe.com` из окружения;
- `STRIPE_PUBLISHABLE_KEY` — только если нужна браузерная demo-страница со Stripe.js. Для серверного sandbox-скрипта он не нужен.
PDF-документацию присылать не нужно: достаточно официального API reference; версии API фиксируем в коде/настройках и обрабатываем стандартные поля PaymentIntent/Event.

### 7.2 Провайдер

Сделать тонкий адаптер `app/integrations/stripe_gateway.py` с интерфейсом (protocol/ABC):
- `async create_payment_intent(amount_minor: int, currency: str, metadata: dict, idempotency_key: str, description: str) -> StripePaymentIntent` (`id`, `client_secret`, `status`, `last_payment_error`);
- `async retrieve_payment_intent(intent_id: str) -> StripePaymentIntent`;
- `verify_webhook(raw_body: bytes, signature: str) -> dict` (event).

Реализация:
- официальный `stripe` Python SDK, синхронные вызовы оборачивать `asyncio.to_thread` (не блокировать event loop); ключ передавать через `StripeClient`/request options, не через глобальную мутацию;
- либо `httpx.AsyncClient` для API + проверка подписи Stripe (HMAC-SHA256 `timestamp.payload`, сравнение `hmac.compare_digest`, tolerance 300 сек). Выбрать один вариант и покрыть тестами; предпочтителен официальный SDK для корректной проверки подписи;
- `amount_minor = int((Decimal(amount) * 100).to_integral_exact())` для USD/EUR/RUB; валюта в Stripe — lower case;
- ошибки Stripe преобразовывать в доменную `StripeProviderError(code, message, http_status)`; не логировать секреты и полные номера карт;
- в тестах подменять gateway через FastAPI dependency override на детерминированный `FakeStripeGateway` (успех/отказ/задержка, счётчик вызовов, генерация intent id).

### 7.3 Маппинг статусов PaymentIntent

- `succeeded` → `succeeded` (начислить один раз);
- `canceled` → `failed`, `failure_code='canceled'`;
- `requires_payment_method` с `last_payment_error` → `failed` с `failure_code=decline_code/code`, `failure_message`;
- `processing`/`requires_action`/`requires_confirmation` → оставить `pending` (страница покупателя показывает «обрабатывается»);
- `payment_intent.payment_failed` webhook → `failed` с данными ошибки; если позже придёт `succeeded` по тому же intent — разрешить переход `failed → succeeded` и начислить один раз.

Тестовые сценарии Stripe sandbox:
- успешная оплата: карта `4242 4242 4242 4242` / PaymentMethod `pm_card_visa`;
- отказ: `4000 0000 0000 0002` / `pm_card_visa_chargeDeclined` (ожидается `payment_failed`, баланс не меняется);
- при необходимости 3DS: `4000 0025 0000 3155` / `pm_card_threeDSecure2Required` — остаётся `pending`/`requires_action`, не начислять до `succeeded`.

### 7.4 Как проверять без браузера

Добавить `scripts/sandbox_check.py` (или `scripts/stripe_scenarios.py`), который:
1. Создаёт пополнение через API (`POST /api/v1/payments`) и проверяет `pending` + нулевой баланс.
2. Подтверждает PaymentIntent в Stripe test mode через API тестовым PaymentMethod (success/decline); это тестовый скрипт, не production-эндпоинт. В реальном приложении подтверждение делает клиент через Stripe.js по `client_secret`.
3. Ждёт/читает `GET /api/v1/payments/{id}` (с webhook и/или fallback retrieve): success → баланс увеличен ровно один раз; decline → `failed`, баланс не изменён.
4. Повторно отправляет то же событие/подтверждение (например, `stripe events resend evt_...` или подписанный POST на webhook с `STRIPE_WEBHOOK_SECRET`) и проверяет, что баланс и история транзакций не изменились.
5. Проверяет сценарии заказов: два по $80 с балансом $100 (один 200, один 402), повторную оплату, повторную отмену, конкурентные pay/cancel.

README должен содержать команды запуска, получение `whsec_` через `stripe listen`, тестовые карты и ожидаемые результаты. Для ручной проверки можно добавить минимальную страницу с Stripe.js (если передан `STRIPE_PUBLISHABLE_KEY`), но она не обязательна для выполнения ТЗ.

## 8. Удаление RabbitMQ

Удалить/заменить:
- `app/consumers/payment_consumer.py`, `app/consumers/__init__.py` — удалить;
- `app/run_consumer.py` — удалить;
- `app/utils/payment_emulator.py` — удалить;
- зависимость `aio-pika` из `pyproject.toml` (и `certifi`, если не используется напрямую);
- настройки RabbitMQ и `RABBITMQ_QUEUE_ARGUMENTS` из `app/config.py`;
- сервис `rabbitmq` и `consumer` из `docker-compose.yml`, volume `rabbitmq_data`, зависимости `condition: service_healthy` от RabbitMQ;
- `RABBITMQ_*` из `.env.example`, `README.md`, `Makefile` (`rabbit-shell`), упоминания в документации;
- переписать `app/services/outbox_service.py` в PostgreSQL-воркер (см. 6.5), запускать его из lifespan `app/main.py`; добавить аккуратную отмену task при shutdown;
- в `app/main.py` убрать `Base.metadata.create_all` (схемой управляет Alembic; в docker команда уже выполняет `alembic upgrade head`).

## 9. Карта изменений по файлам

**Новые:**
- `app/integrations/stripe_gateway.py` — адаптер Stripe (интерфейс + реальная реализация);
- `app/repositories/wallet_repository.py` — `wallets` + `wallet_transactions` (lock, транзакции, история);
- `app/repositories/order_repository.py` — `orders` (lock, выборки);
- `app/repositories/webhook_event_repository.py` — `stripe_webhook_events` (`ON CONFLICT DO NOTHING`);
- `app/services/wallet_service.py` — баланс, история, `ensure_wallet`/начисление/списание (внутренние методы для транзакций);
- `app/services/order_service.py` — создание/получение/оплата/отмена/выдача;
- `app/services/stripe_webhook_service.py` — обработка событий Stripe (или методы в `PaymentService`);
- `app/api/v1/orders.py`, `app/api/v1/wallets.py`, `app/api/v1/webhooks.py` — роутеры (webhook без `verify_api_key`);
- `alembic/versions/<new>_wallet_orders_stripe.py` — миграция;
- `tests/` — pytest-тесты и фикстуры;
- `scripts/sandbox_check.py` — проверка Stripe sandbox и сценариев;
- при необходимости `app/static/demo.html` (опционально).

**Изменяемые:**
- `app/db/models.py` — новые модели/статусы/ограничения, изменения `Payment` и `OutboxEvent`;
- `app/schemas.py` — схемы пополнений/заказов/кошелька/истории/ошибок;
- `app/config.py` — Stripe/outbox настройки, удаление RabbitMQ;
- `app/dependencies.py` — `get_customer_id`, `get_stripe_gateway`, сервисы;
- `app/api/v1/payments.py` — новая логика пополнений, убрать `@managed_db_session`;
- `app/services/payment_service.py` — идемпотентное создание PaymentIntent, синхронизация статуса, применение успеха;
- `app/services/outbox_service.py` — PostgreSQL воркер;
- `app/utils/webhook.py` — одна попытка отправки без `verify=False`, ретраи через outbox;
- `app/main.py` — роутеры, outbox task, без create_all;
- `app/db/session.py` — при необходимости упростить, убрать/переписать `managed_db_session`;
- `alembic/env.py` — импортировать все модели;
- `docker-compose.yml`, `.env.example`, `Makefile`, `README.md`, `Dockerfile`, `pyproject.toml` (и `uv.lock` или убрать `--frozen`);
- `test_api.sh` — заменить/обновить на демонстрацию полного цикла (или использовать `scripts/sandbox_check.py`).

**Удаляемые:** `app/consumers/`, `app/run_consumer.py`, `app/utils/payment_emulator.py`.

## 10. Миграции и запуск

- Одна новая Alembic-ревизия после `9146283d37c1`; не редактировать начальную миграцию.
- В миграции: создать `wallets`, `wallet_transactions`, `orders`, `stripe_webhook_events`; изменить `payments` (колонки, nullable `webhook_url`, снять старый unique index `ix_payments_idempotency_key`, создать `uq_payments_customer_idempotency`, unique `stripe_payment_intent_id`, numeric(14,2)); добавить `outbox.next_attempt_at`, `outbox.last_error`, индекс.
- Для существующих строк `payments` при необходимости backfill `customer_id='legacy'`; в тестовой среде проще пересоздать volume.
- `alembic/env.py`: `from app.db import models  # noqa` чтобы autogenerate видел все таблицы.
- Docker: `api` зависит только от `postgres` healthy; `DATABASE_URL` внутри контейнера собирать на `postgres:5432` (переопределять в `environment`), не тащить `localhost` из `.env`. Проверить, что `alembic upgrade head` проходит при старте. Исправить `uv sync --frozen` (закоммитить `uv.lock` или использовать `uv sync --no-dev`).
- Убрать `print('return')` и отладочные логи; логи структурированные, без секретов.

## 11. Тесты и проверки

Тесты обязательны против реального PostgreSQL (row locks/`FOR UPDATE SKIP LOCKED`/unique constraints), SQLite не подходит. Поднять тестовую БД (отдельный database в том же Postgres), применять миграции; сессионный fixture чистит таблицы между тестами. HTTP-тесты через `httpx.AsyncClient`/`ASGITransport` с `FakeStripeGateway`; тесты подписи webhook — с тестовым `whsec` и собственным вычислением HMAC/подписью.

Минимальный набор тестов:

1. **Пополнение, успех:** создать `POST /payments` → `pending`, баланс 0; отправить `payment_intent.succeeded` → `succeeded`, баланс +amount, ровно одна запись в `wallet_transactions`; `GET /payments/{id}` возвращает `succeeded`.
2. **Пополнение, отказ:** `payment_intent.payment_failed` → `failed`, баланс не изменился, история транзакций пуста; `GET` показывает причину. Затем (опционально) `failed → succeeded` начисляет один раз.
3. **Повторное подтверждение:** два POST webhook с одинаковым `event_id` и/или два разных `event_id` для того же `payment_intent.succeeded` → баланс увеличен ровно один раз, одна запись в `wallet_transactions`, оба ответа 200.
4. **Идемпотентность создания пополнения:** два параллельных POST `/payments` с одинаковым `Idempotency-Key` → одна строка `payments`, один PaymentIntent, одинаковый ответ; с другим телом и тем же ключом → 409.
5. **Конкурентное списание:** баланс $100, два заказа по $80, два параллельных `POST /pay` (разные сессии/запросы через `asyncio.gather`) → ровно один 200 `paid`, один 402 `insufficient_funds`, баланс $20, одна запись `order_payment`, статусы заказов `paid` и `awaiting_payment`. Повторить тест несколько раз для стабильности.
6. **Повторная оплата:** после успешной оплаты заказа повторный `pay` (в т.ч. параллельный) → 200, второго списания нет.
7. **Повторная отмена:** оплата $80, затем два параллельных `cancel` (эмуляция двух устройств) → оба/успешный 200, баланс увеличен ровно на $80 один раз, одна запись `order_refund`, повторные вызовы не меняют баланс. Возвращённые деньги можно потратить на другой заказ.
8. **Гонка pay/cancel:** для одного заказа одновременно `pay` и `cancel`; принять оба допустимых исхода из 6.3, проверить инварианты: итог `cancelled`, `balance == initial + sum(wallet_transactions.amount)`, список транзакций либо пуст (cancel первым, pay 409), либо содержит `-amount` и `+amount` (pay первым, оба 200); статусы в ответах согласованы. Повторить 20–50 итераций (несколько с задержкой/точкой синхронизации).
9. **Отмена доставленного:** `paid → deliver` → `cancel` 409, баланс не меняется; `deliver` из `awaiting_payment`/`cancelled` → 409.
10. **Недостаток средств:** заказ больше баланса → 402, история транзакций пуста, заказ `awaiting_payment`; после пополнения оплата проходит.
11. **Webhook безопасность:** невалидная подпись → 400; неизвестный тип события → 200 и ничего не меняет; чужой `X-Customer-Id` не видит заказ/платёж (404).
12. **Outbox:** успешная обработка помечает `processed_at`; ошибка отправки увеличивает `retry_count` и назначает `next_attempt_at`; два воркера не обрабатывают одно событие дважды (`SKIP LOCKED`).

Дополнительно sandbox-проверка (`scripts/sandbox_check.py`) с реальным Stripe test key: success card, decline card, повтор webhook/подтверждения и полный цикл заказов; результат/инструкции зафиксировать в README.

В README после реализации описать:
- запуск (`cp .env.example .env`, заполнить ключи, `make up`, миграции, проверки);
- архитектурные решения (транзакции, блокировки, идемпотентность, outbox вместо RabbitMQ, удаление consumer);
- проведённые проверки и их результаты;
- ограничения (at-least-once webhook, нет конвертации валют, выдача товара отдельным действием, sandbox-ключи только для тестового режима, demo-подтверждение через тестовый PaymentMethod — не production-путь).

## 12. Порядок реализации для агента

1. Прочитать текущие файлы и `docs/service_requrements.pdf` (key requirements: wallet topup via Stripe, order pay from balance, cancel before delivery/refund, history, duplicate payment/cancel/webhook, concurrent $100/$80×2, concurrent pay/cancel).
2. Убрать RabbitMQ: почистить зависимости/конфиг/docker/Makefile/файлы consumer/emulator; переписать `outbox_service.py` на PostgreSQL `FOR UPDATE SKIP LOCKED`; запуск в lifespan; убрать `create_all`.
3. Обновить модели/SQLAlchemy + новую Alembic-миграцию (раздел 4/10); обновить `alembic/env.py`.
4. Ввести `X-Customer-Id`, `WalletService`/репозитории с блокировками и историей транзакций; реализовать `POST/GET /payments` с идемпотентностью и Stripe gateway + `/webhooks/stripe` (разделы 5–7).
5. Реализовать `OrderService` и эндпоинты заказов/кошелька; проверить транзакционные алгоритмы 6.1–6.4.
6. Прописать настройки Stripe/outbox в `config.py`, `.env.example`, docker-compose (только postgres+api, корректный `DATABASE_URL`).
7. Написать тесты (раздел 11) и sandbox-скрипт; обновить `test_api.sh`, README, Makefile; проверить `alembic upgrade head`, запуск в Docker, полный сценарий.
8. Убедиться, что секреты не попали в git, а `docs/coding_plan.md` соответствует финальной реализации (при отклонениях — обновить).

## 13. Открытые вопросы / что нужно от пользователя

- Для интеграции и проверки Stripe: положить в локальный `.env` значения `STRIPE_SECRET_KEY` (sandbox `sk_test_...`) и `STRIPE_WEBHOOK_SECRET` (`whsec_...` из `stripe listen` или Dashboard webhook). `STRIPE_PUBLISHABLE_KEY` нужен только при добавлении браузерной demo-страницы.
- Нужно подтвердить, подходит ли схема идентификации покупателя через `X-Customer-Id` (сейчас в репозитории нет пользователей/аутентификации). Если нужна другая идентификация (JWT/таблица покупателей) — заменить до реализации.
- Нужно ли делать браузерную demo-страницу со Stripe.js или достаточно API + автоматических тестов + sandbox-скрипта (план по умолчанию: API + скрипт; страница опциональна).
- PDF-документацию по Stripe присылать не нужно; используется публичный API reference и test cards. Если тестовый аккаунт Stripe не поддерживает RUB или какие-то методы — ограничим валюты конфигурацией (по умолчанию USD для демо).

## 14. Ответы пользователя и фактический статус реализации

- Браузерную demo-страницу сейчас не делаем; страница — следующим шагом. На этом шаге
  реализованы API, PostgreSQL-хранилище, Stripe-интеграция, pytest-тесты.
- Валюта ограничена `USD` (кошельки и заказы только USD, без конвертации).
- Ключи Stripe лежат в локальном `.env`; `STRIPE_WEBHOOK_SECRET` нужно заполнить из
  `stripe listen` или Dashboard. Официальный API reference:
  `https://docs.stripe.com/api/payment_intents`,
  `https://docs.stripe.com/api/events/types`; тестовые карты — `docs/stripe_cards.txt`.
- Исправление `Base.metadata.create_all`: удалён из `lifespan` `app/main.py`; схема
  создаётся только Alembic (`alembic upgrade head`, в Docker — перед запуском API).
  Тестовая БД в `tests/conftest.py` создаётся и мигрирует командой Alembic, затем
  таблицы очищаются между тестами; metadata schema не используется.
- `DATABASE_URL` в `.env` исправлен на `localhost` с реальными `POSTGRES_*`; в
  `docker-compose.yml` для контейнера `api` переопределяется на хост `postgres`.
- Тесты переведены на pytest (`tests/`, 13 тестов): базовые API-кейсы, пополнение
  success/decline/повтор webhook, идемпотентность создания пополнения, `$100` и два
  заказа по `$80`, повторная оплата/отмена, конкурентные pay/cancel, доставка,
  изоляция покупателей, outbox. Дополнительно вручную проверена реальная Stripe
  sandbox-интеграция (успех `pm_card_visa`, отказ `pm_card_visa_chargeDeclined`).


## 15. Рефакторинг сессий и удаление старой логики (актуально)

- Транзакции: `app/db/session.py` содержит `managed_db_session`; endpoint-хендлеры и
  методы сервисов обёрнуты в него, вложенные вызовы присоединяются к внешней
  транзакции. `PaymentRepository` инкапсулирует `insert`/блокировки; единичные
  операторы не оборачиваются в отдельные `begin()`.
- Удалены не относящиеся к ТЗ сущности: `OutboxEvent`/таблица `outbox`, `outbox`-
  репозиторий и сервис, `app/utils/webhook.py` и `payment_emulator.py`, consumer,
  поля `payments.webhook_url` и `payments.payment_metadata`, соответствующие поля
  схем/настроек/compose; в БД их нет, схема создаётся единственной initial-миграцией.
- В `.env` пользователь добавил `STRIPE_WEBHOOK_SECRET` (`whsec_...`), поэтому
  `POST /api/v1/webhooks/stripe` проверяет подпись реальным секретом.
- `tests/conftest.py` очищает таблицы без удалённого `outbox`.
- Все промежуточные миграции удалены: осталась одна initial-миграция
  `9146283d37c1` с актуальной схемой; `payments`/`wallets`/`wallet_transactions`/
  `orders`/`stripe_webhook_events`, без старого `outbox`.
- `pg_insert` переименован в `insert` во всех репозиториях; `db_session` убран из
  хендлеров — декоратор находит сессию через сервис-зависимость.
- Термин `ledger` заменён на `transaction`: `LedgerKind` → `TransactionType`,
  ограничения/индексы сразу названы в терминах `wallet_transactions`.


## 16. Demo-страница, Stripe CLI и обновление `.env`

- Добавлена `app/static/demo.html` и роуты `/`, `/demo`, `/api/v1/demo/config`.
  Страница через Stripe.js/Elements подтверждает пополнения тестовыми картами,
  показывает баланс, историю и позволяет создавать/оплачивать/отменять/выдавать заказы.
- В `Makefile` добавлены `make stripe-listen` (`stripe listen --all-snapshot --forward-to
  localhost:8000/api/v1/webhooks/stripe`) и `make restart-api`.
- `.env` примонтирован в контейнер `api` read-only; `STRIPE_*`/`API_KEY` читаются
  приложением при старте, поэтому после изменения `STRIPE_WEBHOOK_SECRET` достаточно
  `make restart`/`make restart-api` без пересоздания контейнера.
- Ручной сценарий проверки основного флоу через `curl` вынесен в `docs/curl_testing.md`.

## 17. Демонстрация идемпотентности и конкурентных сценариев

- `OrderCancelResponse` получил `idempotent: bool`: повторная отмена возвращает
  `200` с `idempotent: true`, чтобы клиенту было понятно, что второй возврат не
  выполнялся.
- В demo-странице добавлены кнопки «Повторить оплату» (для `paid`), «Повторить
  отмену» (для `cancelled`) и «Pay + Cancel» (для `awaiting_payment`, два запроса
  параллельно через `Promise.allSettled`).
- В `docs/curl_testing.md` добавлен раздел 7 с пошаговым показом через Swagger,
  demo-страницу и Stripe CLI (`stripe events resend` для повторного webhook).
- Автотесты дополнены проверками `idempotent` у повторной оплаты и отмены.

## 18. Нагрузочные тесты k6

- Добавлен каталог `loadtests/`: `k6/` со сценариями `smoke`, `read`, `order_flow`,
  `hot_wallet`, `payments`, `webhook`, `race`; `seed.py`, `verify.py`,
  `mock_stripe.py`.
- Весь нагрузочный контур вынесен в отдельный `docker-compose.load.yml`
  (проект `payment_loadtest`): собственные PostgreSQL с отдельным volume,
  mock Stripe, load-test API с `STRIPE_API_BASE` на mock и k6.
- Основной `docker-compose.yml` / `payment_api` и реальный Stripe не нужны и не
  затрагиваются; отдельная сеть и БД создаются самим compose.
- k6 запускается Docker-образом `grafana/k6:latest` через `docker compose run`;
  в `Makefile` остались только короткие цели-обёртки.
- В `Makefile` добавлены `load-up/down/seed/clean/verify/smoke/read/flow/hot-wallet/
  payments/webhook/race`; документация — `docs/load_testing.md`.
