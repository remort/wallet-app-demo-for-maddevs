# Нагрузочные тесты (k6)

Нагрузочные сценарии лежат в `loadtests/k6/` и запускаются Docker-образом
`grafana/k6:latest`. Весь нагрузочный контур описан в отдельном
`docker-compose.load.yml` и не зависит от основного `docker-compose.yml`:

- собственный PostgreSQL (`payment_loadtest`, отдельный volume);
- mock Stripe (`loadtests/mock_stripe.py`);
- отдельный экземпляр API с `STRIPE_API_BASE` на mock Stripe;
- k6 как одноразовый контейнер (`docker compose run --rm k6 ...`).

Основной `make up` / `payment_api` и реальный Stripe не нужны и не
затрагиваются: у нагрузочного проекта своё имя (`payment_loadtest`), своя сеть,
контейнеры и БД. Порты наружу не публикуются.

## Запуск

```bash
make load-smoke                    # поднять контур, seed и короткий smoke
make load-read LOAD_DURATION=30s   # read baseline
make load-flow LOAD_DURATION=30s   # create order -> pay -> cancel
make load-webhook LOAD_REPEAT=true # webhooks + повтор события
make load-race                     # pay + cancel одновременно
make load-verify                   # опциональная проверка инвариантов в БД
make load-down
```

Каждая цель вида `load-*` сама поднимает контур (`load-up --wait`), а цели
сценариев перед запуском вызывают `load-seed`, который очищает и создаёт данные
`loadtest-*`. `make load-verify` после сценария ничего не запускает автоматически:
это отдельная проверка БД, которую удобно выполнить один раз в конце серии
(или после конкретного сценария, если проверяются денежные инварианты).

## Сценарии

| Файл | Что делает | Проверяет |
|---|---|---|
| `k6/smoke.js` | `GET /wallet`, создать заказ → `pay` → `cancel` | базовая доступность и контракт |
| `k6/read.js` | читает `wallet`, `wallet/transactions`, `orders`, `payments` | read baseline, p95/p99 |
| `k6/order_flow.js` | создать заказ → оплатить → отменить | статусы и `idempotent`; при `LOAD_REPEAT=true` повторные `pay`/`cancel` |
| `k6/hot_wallet.js` | тот же flow, все VU на одном кошельке | сериализация `FOR UPDATE`, отсутствие ошибок/минуса |
| `k6/payments.js` | `POST /payments` + `GET /payments/{id}` через mock Stripe | создание платежа и синхронизация `pending` |
| `k6/webhook.js` | создать платёж + подписанный `payment_intent.succeeded` | HMAC-подпись, начисление topup; при `LOAD_REPEAT=true` повтор события |
| `k6/race.js` | создать заказ и одновременно `pay` + `cancel` через `http.batch` | допустимые исходы гонки и итоговый `cancelled` |

`webhook.js` подписывает события тестовым секретом `LOAD_WEBHOOK_SECRET`
(по умолчанию `whsec_loadtest`), а не реальным секретом из `.env`.

## Параметры Makefile

| Переменная | По умолчанию | Назначение |
|---|---|---|
| `LOAD_PREFIX` | `loadtest` | префикс `customer_id` для seed/clean/verify |
| `LOAD_CUSTOMERS` | `50` | число seed-покупателей `loadtest-0...N-1` |
| `LOAD_BALANCE` | `1000000.00` | стартовый баланс каждого кошелька |
| `LOAD_SAMPLE_ORDERS` | `5` | сколько delivered-заказов создать на покупателя |
| `LOAD_DURATION` | `30s` | длительность сценария |
| `LOAD_READ_RATE` | `100` | итераций/с для `load-read` |
| `LOAD_FLOW_RATE` | `10` | итераций/с для `load-flow` |
| `LOAD_HOT_RATE` | `10` | итераций/с для `load-hot-wallet` |
| `LOAD_PAYMENT_RATE` | `20` | итераций/с для `load-payments` |
| `LOAD_WEBHOOK_RATE` | `20` | итераций/с для `load-webhook` |
| `LOAD_RACE_RATE` | `10` | итераций/с для `load-race` |
| `LOAD_REPEAT` | `false` | повторные `pay`/`cancel`/webhook |
| `LOAD_API_KEY` | `loadtest-api-key` | ключ load-test API |
| `LOAD_WEBHOOK_SECRET` | `whsec_loadtest` | секрет подписи webhook |

Параметры контейнеров (образы, порты, БД) меняются в `docker-compose.load.yml`;
k6-переменные `PRE_VUS`, `MAX_VUS`, `P95_MS`, `ORDER_AMOUNT`, `PAYMENT_AMOUNT`
можно передать вручную:

```bash
docker compose -f docker-compose.load.yml --profile tools \
  run --rm --no-deps -e RATE=200 -e DURATION=1m k6 run /scripts/read.js
```

## Seed / verify / clean

- `loadtests/seed.py` — очищает данные `loadtest-*` и создаёт покупателей,
  кошельки с seed-topup и sample-заказы.
- `loadtests/verify.py` — проверяет инварианты в БД:
  - `balance >= 0`;
  - `balance == SUM(wallet_transactions.amount)`;
  - нет дублей `(wallet_id, kind, reference_id)`;
  - у каждого `SUCCEEDED` load-test платежа ровно одна `topup`-транзакция;
  - печатает распределение заказов/платежей по статусам.
  Возвращает код `1` при нарушении.
- `make load-clean` — удаляет только load-test данные с выбранным префиксом.

## Mock Stripe

`loadtests/mock_stripe.py` — HTTP-сервер на стандартной библиотеке Python:
`POST /v1/payment_intents`, `GET /v1/payment_intents/{id}`, `GET /health`.
Поддерживает `Idempotency-Key` и возвращает intent в статусе
`requires_payment_method`. `HttpStripeGateway` уже умеет `STRIPE_API_BASE`,
поэтому приложение переключается на mock без изменений кода.

## Что смотреть в результате

- `checks` и `http_req_failed` — ошибки/несоответствия контракту;
- `http_req_duration` p95/p99 и пороги `thresholds` (по умолчанию
  `p(95) < 1000ms`, error rate `< 1%`, checks `> 99%`);
- теги `endpoint` (read) и `step` (flow: `create_order`, `pay`, `cancel`,
  повторы);
- логи load-контура: `docker compose -f docker-compose.load.yml logs -f api`;
- после прогона при необходимости — `make load-verify`.

Абсолютные цифры зависят от машины: k6, API, Postgres и mock делят CPU. Для
сравнения «до/после» оптимизаций используйте одинаковые параметры seed/rate/duration.
