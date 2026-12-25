# Wallet Service

Асинхронный сервис кошелька покупателя: пополнение через Stripe (test mode), оплата
заказов с баланса, отмена до выдачи с возвратом, история операций и идемпотентность
повторных/конкурентных запросов.

## Запуск

1. Создайте `.env` из примера и заполните значения:

```bash
cp .env.example .env
```

Для локального запуска API вне Docker `DATABASE_URL` должен указывать на `localhost`
(как в `.env.example`). В `docker compose` адрес БД для контейнера `api`
переопределяется автоматически на `postgres:5432`.

Для Stripe:

- `STRIPE_PUBLISHABLE_KEY` — тестовый `pk_test_...` для demo-страницы;
- `STRIPE_SECRET_KEY` — тестовый ключ `sk_test_...` (или ограниченный `rk_test_...`);
- `STRIPE_API_BASE` — базовый URL Stripe API (по умолчанию `https://api.stripe.com`;
  в нагрузочных тестах подменяется на mock);
- `STRIPE_WEBHOOK_SECRET` — `whsec_...`. Локально удобно получить через Stripe CLI:
  ```bash
  make stripe-listen
  # эквивалентно: stripe listen --all-snapshot --forward-to localhost:8000/api/v1/webhooks/stripe
  ```
  и скопировать выведенный `whsec_...` в `.env`. После изменения `.env` достаточно
  `make restart` или `make restart-api` — контейнер пересоздавать не нужно: `.env`
  примонтирован в `api` read-only и читается приложением при старте. Без webhook-секрета
  подтверждение всё равно подтягивается при `GET /api/v1/payments/{id}` через синхронизацию
  со Stripe.
- `API_KEY` — ключ для заголовка `X-API-Key`.
- `X-Customer-Id` — идентификатор покупателя (`[A-Za-z0-9_-]{1,64}`), один и тот же
  на всех устройствах.

2. Запустите PostgreSQL и API:

```bash
docker compose up -d
# или
make up
```

Demo-страница доступна в браузере: **http://localhost:8000/** (или `/demo`).
Полный сценарий проверки через `curl` описан в [`docs/curl_testing.md`](docs/curl_testing.md).

При старте контейнера `api` выполняется `alembic upgrade head`. Для запуска без Docker:

```bash
uv sync
uv run alembic upgrade head
uv run uvicorn app.main:app --port 8000
```

3. Проверки:

```bash
docker compose up -d postgres   # если Postgres ещё не запущен
uv run pytest -q
```

Тесты используют отдельную БД `payment_test` (создаётся и мигрирует автоматически,
URL можно переопределить через `TEST_DATABASE_URL`) и подменяют Stripe на
детерминированный fake gateway.

Нагрузочные тесты на k6 запускаются из `Makefile` в отдельном изолированном
контуре `docker-compose.load.yml` (свой PostgreSQL, mock Stripe, load-test API и
Docker-образ `grafana/k6`); описание и команды — в
[`docs/load_testing.md`](docs/load_testing.md).

## API

`X-API-Key` обязателен для всех эндпоинтов `/api/v1/*`, кроме
`POST /api/v1/webhooks/stripe` (проверяется `Stripe-Signature`) и
`GET /api/v1/demo/config` (публичная конфигурация локального демо).
Покупательские эндпоинты дополнительно требуют `X-Customer-Id`; исключение —
`POST /api/v1/orders/{order_id}/deliver` (только `X-API-Key`). Валюта — только `USD`.
Денежные значения — `Decimal`/`Numeric(14,2)`.

- `POST /api/v1/payments` (`Idempotency-Key` обязателен) — создать пополнение Stripe
  PaymentIntent: `{amount, currency:"USD", description?}`.
  Возвращает `payment_id`, `status:"pending"`, `amount`, `currency`,
  `client_secret`, `created_at`. Повтор с тем же `Idempotency-Key` и тем же телом
  возвращает существующий платёж; тот же ключ с другим телом → `409 idempotency_conflict`.
- `GET /api/v1/payments/{payment_id}` — статус пополнения, включая `description`,
  `failure_code`, `failure_message`, `processed_at`. Пока платёж не `succeeded`,
  синхронизирует статус из Stripe (`succeeded`, `failed` с причиной отказа).
- `GET /api/v1/payments` — список пополнений покупателя (`limit` 1..200 по умолчанию 50,
  `offset` по умолчанию 0).
- `POST /api/v1/webhooks/stripe` — webhook Stripe с проверкой `Stripe-Signature`;
  идемпотентен по `event_id`. Обрабатывает `payment_intent.succeeded`,
  `payment_intent.payment_failed`, `payment_intent.canceled`; остальные типы
  сохраняются и игнорируются.
- `GET /` и `GET /demo` — demo-страница со Stripe Elements: баланс, пополнения/платежи,
  заказы (`pay`/`cancel`/`deliver`, повторные запросы и `Pay + Cancel`) и история.
- `GET /api/v1/demo/config` — конфигурация demo-страницы (`publishable_key`, `api_key`,
  `currency`; без `X-API-Key`; только для локального демо, не отдавать в production).
- `GET /api/v1/wallet` — текущий баланс кошелька (`customer_id`, `currency`, `balance`).
- `GET /api/v1/wallet/transactions` — история (`topup`, `order_payment`, `order_refund`)
  с `amount`, `balance_after`, `reference_id`, `description`, `created_at`;
  пагинация `limit` (1..200, по умолчанию 50) и `before_id`.
- `POST /api/v1/orders` — создать заказ (`awaiting_payment`).
- `GET /api/v1/orders/{order_id}`, `GET /api/v1/orders` — статус/список заказов
  (`limit`, `offset`).
- `POST /api/v1/orders/{order_id}/pay` — оплатить заказ с баланса. Повторный запрос по
  оплаченному заказу идемпотентен (`200`, `idempotent: true`); отменённый или выданный
  заказ → `409`; недостаточно средств → `402 insufficient_funds`.
- `POST /api/v1/orders/{order_id}/cancel` — отменить до выдачи. Неоплаченный заказ
  переводится в `cancelled` без проводок; оплаченный возвращает деньги в кошелёк один
  раз; повторная отмена идемпотентна (`200`, `idempotent: true`); после выдачи → `409`.
- `POST /api/v1/orders/{order_id}/deliver` — отметить выдачу товара (`paid → delivered`,
  повторный вызов идемпотентен); неоплаченный/отменённый заказ → `409`; после выдачи
  отмена и повторная оплата возвращают `409`. Принимает только `X-API-Key`.

## Ключевые решения

- **Кошелёк и история транзакций:** баланс хранится в `wallets`, каждое изменение баланса пишется
  в append-only `wallet_transactions` с `balance_after`. Уникальность
  `(wallet_id, kind, reference_id)` исключает двойное начисление/списание.
- **Транзакции и конкурентность:** операции обёрнуты декоратором `managed_db_session`:
  endpoint и сервис делят одну транзакцию (вложенный вызов присоединяется к внешней),
  блокировки `SELECT ... FOR UPDATE` в порядке `order/payment → wallet`. Два одновременных заказа
  по `$80` при балансе `$100`: один `paid`, второй `402`, на балансе `$20`. Одновременные
  `pay` и `cancel` одного заказа сериализуются на строке заказа; допустимые исходы —
  `pay` затем `cancel` (списание + возврат, итог `cancelled`), либо `cancel` первым
  (без проводок, `pay` получает `409 order_cancelled`).
- **Идемпотентность:** уникальный `(customer_id, idempotency_key)` для пополнений,
  идемпотентность оплаты/отмены по состоянию заказа, дедупликация Stripe webhook по
  `event_id` + блокировка платежа.
- **Старая инфраструктура удалена:** RabbitMQ (`aio-pika`, consumer, эмулятор шлюза),
  outbox-таблица и `webhook_url`/`payment_metadata` платежей удалены как не относящиеся
  к ТЗ; схема создаётся одной initial-миграцией.
- **Схема БД:** `Base.metadata.create_all` удалён из `lifespan`; единственный источник
  схемы — Alembic (`alembic upgrade head`), в репозитории одна initial-миграция.
  Тесты также накатывают миграции на тестовую БД, а не создают таблицы через metadata.
- **Demo-страница:** `app/static/demo.html` использует Stripe.js/Elements и тестовые
  карты; показывает баланс, платежи (пополнения), заказы, историю транзакций и
  поддерживает `pay`/`cancel`/`deliver`, повторные `pay`/`cancel` и гонку `Pay + Cancel`.
  Для локального демо `GET /api/v1/demo/config` отдаёт `API_KEY` браузеру — это не
  production-схема.
- **Stripe:** PaymentIntent с `automatic_payment_methods` и `allow_redirects=never`,
  подпись webhook проверяется HMAC-SHA256 (`t.payload`, tolerance 300 сек).
  Тестовые карты — в `docs/stripe_cards.txt` (`4242...` успех, `4000...0002` отказ).
  Проверено на Stripe test mode: успешная оплата начисляет баланс один раз, отказ
  (`generic_decline`) переводит платёж в `failed` без изменения баланса.

## Ограничения

- Только `USD`; конвертация валют не поддерживается.
- Demo-страница подтверждает PaymentIntent через Stripe.js/Elements (`client_secret`);
  для ручной проверки API без браузера используйте `docs/curl_testing.md`.
- Доставка цифрового товара моделируется отдельным сервисным эндпоинтом `/deliver`;
  он не проверяет `X-Customer-Id`, доступ ограничен только `X-API-Key`.
- Входящий Stripe webhook обрабатывается синхронно в транзакции с дедупликацией по
  `event_id`; статус также синхронизируется при `GET /api/v1/payments/{id}`.
