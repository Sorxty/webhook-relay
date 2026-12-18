# AGENTS.md

Bu repo, webhook yakalama ve iletme (relay) servisidir. Ajanlar ve geliştiriciler
aşağıdaki kurallara uyar.

## Teknoloji Yığını

- Python 3.12
- FastAPI (REST + WebSocket)
- PostgreSQL (kuyruk dahil; Redis kullanılmaz)
- SQLAlchemy 2.x + Alembic
- Vanilla HTML/CSS/JS frontend (`app/static/`)
- Test: pytest

## Mimari Kurallar

- İş mantığı router içinde değil, `app/services/` katmanında olur. Router'lar
  yalnızca HTTP/WebSocket katmanı ve şema dönüşümü yapar.
- Veritabanı işlemleri servis fonksiyonlarına `Session` parametresi olarak geçirilir;
  servisler doğrudan test edilebilir olmalıdır.
- Gereksiz soyutlama yapma: katman, fabrika veya yardımcı fonksiyon yalnızca
  gerçek bir ihtiyaç varsa eklenir.

## Kod Kuralları

- Type hint zorunludur (fonksiyon parametreleri ve dönüş değerleri).
- API giriş/çıkışları Pydantic şemaları ile tanımlanır (`app/schemas.py`).
- Dış HTTP isteklerinde her zaman timeout verilir (webhook gönderimi: 10 saniye).
- Her yeni fonksiyona kısa bir docstring yazılır.
- Yorumlar Türkçe, tanımlayıcılar (değişken, fonksiyon, sınıf, dosya) İngilizce olur.
- Sırlar (veritabanı şifresi, webhook secret vb.) yalnızca `.env` dosyasında tutulur;
  koda ve repoya yazılmaz. `.env.example` yalnızca örnek değerler içerir.
- Yapılandırılmış log için `structlog` kullanılır. Her iletim denemesinde
  `correlation_id` üretilir, loglara ve `delivery_attempt` kaydına yazılır.
- Gövde limiti 1 MB'tır; aşan istekler 413 döner.

## İletim Kuralları

- Retry gecikmeleri: 5s, 30s, 2m, 10m, 1h, 6h, 24h (toplam 8 deneme).
- 2xx başarı, 4xx kalıcı hata (retry yok, `dead_letter`), 5xx ve timeout geçici hatadır.
- İmza: `HMAC-SHA256(secret, "{timestamp}.{body}")`, header:
  `X-Relay-Signature: t={timestamp},v1={hex}`.
- Giden istekler `captured_request` olarak kaydedilmez.
- Kuyruk Postgres'tir; işçi `SELECT ... FOR UPDATE SKIP LOCKED` kullanır ve
  `python -m app.worker` ile ayrı process olarak çalışır.

## Testler

- Test çalıştırıcısı pytest'tir: `pytest`
- Servis katmanı doğrudan test edilir (yakalama, imza doğrulama, retry zamanlaması,
  4xx/5xx davranışı, gövde limiti, temizlik, rate limit).
- Testler PostgreSQL gerektirir (`TEST_DATABASE_URL` veya `DATABASE_URL`).

## Git

- Commit mesajları Conventional Commits biçiminde olur:
  `feat: ...`, `fix: ...`, `test: ...`, `docs: ...`, `chore: ...`
- `.env`, `.venv`, derleme çıktıları ve geçici dosyalar commit edilmez.
