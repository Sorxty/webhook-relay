# Webhook Relay

Webhook yakalama, canlı izleme ve imzalı iletme (relay) servisi.

Bir kutu (inbox) oluşturursunuz; o kutunun hook adresine gelen **her HTTP isteği**
kaydedilir ve panelde WebSocket üzerinden canlı görünür. İsterseniz kutuya bir
`destination_url` tanımlarsınız: gelen her istek HMAC-SHA256 imzasıyla hedefe
iletilir, başarısız iletimler kademeli olarak yeniden denenir ve kalıcı hatalar
dead-letter kuyruğuna düşer.

## Özellikler

- **Kutu yönetimi**: 8 karakterlik benzersiz slug, opsiyonel hedef URL, imza
  anahtarı (`secret`), son kullanma tarihi (`expires_at`).
- **Yakalama**: `ANY /hook/{slug}` — method, header, query, gövde (1 MB limit,
  aşarsa `413`), içerik tipi ve kaynak IP kaydedilir.
- **Canlı panel**: tek sayfa vanilla HTML/CSS/JS. Sol kutu listesi, sağ istek
  listesi + detay (method, header, renklendirilmiş JSON gövde, kaynak IP, curl
  örneği, kopyala butonları), iletim durumu rozetleri, Dead Letter sekmesi.
- **İmzalı iletim**: `X-Relay-Signature: t={zaman},v1={imza}`;
  imzalanan veri `"{zaman}.{gövde}"`, algoritma HMAC-SHA256.
- **Retry politikası**: 5s, 30s, 2m, 10m, 1h, 6h, 24h (toplam 8 deneme).
  - `2xx` → `succeeded`
  - `4xx` → kalıcı hata, retry yok → `dead_letter`
  - `5xx` / timeout / ağ hatası → geçici hata, retry planlanır; son denemede
    yine başarısızsa `dead_letter`
- **Postgres kuyruğu**: Redis yok. İşçi ayrı process (`python -m app.worker`),
  `SELECT ... FOR UPDATE SKIP LOCKED` ile iş sahiplenir.
- **Worker bakımı**: saatlik olarak `expires_at` geçmiş kutuları siler ve
  çökmüş işçiden kalan eski `processing` iletimlerini yeniden kuyruğa alır.
- **Rate limit**: IP başına saniyede 20 istek (bellek içi kayan pencere, `429`).
- **Yapılandırılmış log**: `structlog` JSON çıktısı; her iletim denemesinde
  `correlation_id` üretilir, loglara ve `delivery_attempt` kaydına yazılır.
- **Health endpoint**: `GET /health` (veritabanı erişilemiyorsa `503`).

## Mimari

```
app/
  main.py          FastAPI uygulaması, /health, statik panel
  config.py        .env / ortam ayarları (pydantic-settings)
  db.py            async SQLAlchemy motoru ve oturum
  models.py        Inbox, CapturedRequest, Delivery, DeliveryAttempt
  schemas.py       Pydantic giriş/çıkış şemaları
  signatures.py    HMAC-SHA256 imzalama / doğrulama
  live.py          WebSocket abonelik hub'ı (bellek içi)
  rate_limit.py    IP başına kayan pencere sayacı
  worker.py        Ayrı process: kuyruk döngüsü + saatlik temizlik
  eventloop.py     Windows'ta psycopg async için Selector döngüsü
  routers/         HTTP ve WebSocket endpointleri (ince katman)
  services/        İş mantığı: inboxes, capture, deliveries
  static/          Panel (index.html, styles.css, app.js)
alembic/           Migration'lar (0001_initial, 0002_delivery)
tests/             pytest — servis katmanı testleri
```

## Kurulum ve Çalıştırma

### 1. PostgreSQL

```bash
docker compose up -d
```

`docker-compose.yml` Postgres 17'yi `localhost:5432` üzerinde başlatır
(kullanıcı/şifre/veritabanı: `relay` / `relay` / `webhook_relay`).

### 2. Ortam ve bağımlılıklar

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate
# Linux/macOS: source .venv/bin/activate
pip install -r requirements-dev.txt
cp .env.example .env
```

Test veritabanını oluşturun (bir kez):

```bash
docker compose exec postgres createdb -U relay webhook_relay_test
```

### 3. Migration

```bash
alembic upgrade head
```

### 4. API (web + panel)

```bash
uvicorn app.main:app --reload --port 8000
```

- Panel: http://localhost:8000/
- Health: http://localhost:8000/health
- OpenAPI: http://localhost:8000/docs

> Windows'ta psycopg async `ProactorEventLoop` ile çalışmadığı için uvicorn'u
> Selector döngüsüyle başlatın:
> `uvicorn app.main:app --port 8000 --loop app.eventloop:loop_factory`

### 5. Worker (ayrı process)

```bash
python -m app.worker
```

Worker kuyruğu yoklar, iletimleri gönderir ve saatlik temizliği çalıştırır.
API ile aynı `.env` değerlerini kullanır.

### Testler

```bash
pytest
```

Testler `TEST_DATABASE_URL` (yoksa `DATABASE_URL`) veritabanını kullanır ve
tabloları kendisi oluşturur/siler.

## Hızlı Deneme

```bash
# Kutu oluştur
curl -X POST http://localhost:8000/api/inboxes \
  -H "Content-Type: application/json" \
  -d '{"name":"Sipariş Webhook","destination_url":"https://example.com/webhook"}'

# Dönen slug ile istek gönder
curl -X POST "http://localhost:8000/hook/ab12cd34?source=test" \
  -H "Content-Type: application/json" \
  -d '{"event":"order.created","id":42}'
```

## İmza Doğrulama

Her iletimde `X-Relay-Signature` header'ı `t={unix_zaman},v1={hex_imza}` biçiminde
gönderilir. İmza şu veri üzerinden hesaplanır:

```
"{t}.{ham_gövde}"
```

`secret` kutu oluşturulurken verilmediyse üretilir ve kutu detayında görünür.
Öneri: zaman damgası ile mevcut saat arasındaki farkı (ör. 5 dakika) kontrol edin.

### Python (FastAPI/Flask vb. — yalnızca standart kütüphane)

```python
import hashlib
import hmac
import time


def verify_signature(secret: str, header_value: str, body: bytes, tolerance: int = 300) -> bool:
    """X-Relay-Signature header'ını doğrular."""
    parts = dict(part.split("=", 1) for part in header_value.split(",") if "=" in part)
    timestamp = int(parts["t"])
    provided = parts["v1"]

    if abs(time.time() - timestamp) > tolerance:
        return False

    expected = hmac.new(
        secret.encode("utf-8"),
        f"{timestamp}.".encode("utf-8") + body,
        hashlib.sha256,
    ).hexdigest()
    return hmac.compare_digest(expected, provided)


# Kullanım (FastAPI):
# body = await request.body()
# ok = verify_signature(SECRET, request.headers["X-Relay-Signature"], body)
```

### Node.js (Express — yalnızca standart kütüphane)

```js
const crypto = require("node:crypto");

function verifySignature(secret, headerValue, body, toleranceSeconds = 300) {
  const parts = Object.fromEntries(
    headerValue.split(",").map((part) => {
      const idx = part.indexOf("=");
      return [part.slice(0, idx).trim(), part.slice(idx + 1).trim()];
    })
  );
  const timestamp = Number(parts.t);
  if (!Number.isInteger(timestamp) || Math.abs(Date.now() / 1000 - timestamp) > toleranceSeconds) {
    return false;
  }
  const expected = crypto
    .createHmac("sha256", secret)
    .update(`${timestamp}.`)
    .update(body) // ham Buffer kullanın
    .digest("hex");
  const a = Buffer.from(expected, "utf8");
  const b = Buffer.from(parts.v1 || "", "utf8");
  return a.length === b.length && crypto.timingSafeEqual(a, b);
}

// Kullanım (Express, ham gövde için express.raw({ type: "*/*" }) gerekir):
// const ok = verifySignature(SECRET, req.get("X-Relay-Signature"), req.body);
```

## API

| Method | Yol | Açıklama |
| --- | --- | --- |
| `GET` | `/health` | Sağlık kontrolü (`200` / `503`) |
| `POST` | `/api/inboxes` | Kutu oluşturur. Gövde: `name`, opsiyonel `destination_url`, `secret`, `expires_at`. `201` döner. |
| `GET` | `/api/inboxes` | Kutuları listeler. |
| `GET` | `/api/inboxes/{slug}` | Kutu detayını (secret dahil) döndürür. |
| `PATCH` | `/api/inboxes/id/{id}` | `name`, `destination_url`, `secret`, `active`, `expires_at` alanlarını günceller. |
| `DELETE` | `/api/inboxes/id/{id}` | Kutuyu ve bağlı istek/iletimlerini siler. `204` döner. |
| `ANY` | `/hook/{slug}` | İsteği kaydeder, `200` döner. Gövde > 1 MB → `413`, pasif/bilinmeyen kutu → `404`, rate limit → `429`. |
| `GET` | `/api/inboxes/{slug}/requests?limit=&offset=` | Kutudaki istekleri sayfalı listeler (en güncel iletim özetiyle). |
| `DELETE` | `/api/inboxes/{slug}/requests` | Kutudaki tüm istekleri temizler. |
| `WS` | `/ws/inboxes/{slug}` | Yeni istekleri `{"type":"request","request":{...}}` olarak canlı gönderir. |
| `POST` | `/api/requests/{id}/replay` | Yakalanan isteği yeniden iletmek üzere kuyruğa ekler. Hedef yoksa `400`. |
| `GET` | `/api/deliveries?status=&inbox_slug=&limit=&offset=` | İletimleri listeler. Durumlar: `pending`, `processing`, `succeeded`, `dead_letter`. |
| `POST` | `/api/deliveries/{id}/retry-now` | `dead_letter` iletimi sıfır sayaçla hemen kuyruğa alır. Diğer durumlarda `409`. |

### Veri Modeli

- **inbox**: `id`, `slug` (benzersiz, 8 karakter), `name`, `active`,
  `destination_url`, `secret`, `created_at`, `expires_at`
- **captured_request**: `id`, `inbox_id`, `method`, `headers` (jsonb), `query`,
  `body`, `body_size`, `content_type`, `source_ip`, `received_at`
- **delivery**: `id`, `request_id`, `inbox_id`, `destination_url`, `status`,
  `attempts`, `last_status_code`, `last_error`, `duration_ms`,
  `next_attempt_at`, `created_at`, `updated_at`
- **delivery_attempt**: `id`, `delivery_id`, `attempt_number`, `correlation_id`,
  `status_code`, `error`, `duration_ms`, `success`, `attempted_at`

## Ekran Görüntüsü

![Webhook Relay paneli](docs/screenshot.png)

> `docs/screenshot.png` dosyasına panelin ekran görüntüsünü ekleyin.

## Lisans

[MIT](LICENSE)
