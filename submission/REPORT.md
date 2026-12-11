# Báo cáo Day 25: SRE cho dịch vụ LLM

Họ tên: Nguyễn Thanh Tùng · MSSV: 2A202603807 · Máy đo (CPU, số lõi, OS, Python): Intel64 Family 6 Model 140 Stepping 1, 8 lõi, Windows 11, Python 3.15.2

Mọi số liệu dẫn kèm đường dẫn tệp trong `results/`.

## Phần A: SLI, SLO và baseline

**A1.** SLI đã chọn và lý do tách TTFT/TPOT:
- Với dịch vụ CSKH streaming, mình giữ nguyên SLO trong `submission/slo.json`:
  - Availability: tỉ lệ request trả HTTP `200` trên tổng request (`success_rate`), mục tiêu ≥ 99% trong 30 ngày.
  - Latency: `TTFT` (thời gian từ lúc gateway nhận request đến token đầu tiên) đạt p95 ≤ 800 ms. Gộp hai điều kiện này lại cho ra `good_rate` (HTTP 200 và `ttft_ms ≤ 800 ms`). Ngoài ra theo dõi riêng `TPOT` (trong `results/baseline.json`: p50 = 8,68 ms/token, p95 = 9,06 ms/token).
- Không gộp TTFT và TPOT thành một con số "total latency" vì:
  - Người dùng chat streaming cảm nhận độ nhanh chủ yếu qua TTFT (bao lâu chữ đầu hiện ra), còn TPOT chỉ quyết định tốc độ chữ chạy tiếp theo (~8–9 ms/token đã nhanh hơn tốc độ đọc bình thường).
  - Tổng thời gian `total_ms ≈ TTFT + (output_tokens - 1) × TPOT` phụ thuộc trực tiếp vào độ dài câu trả lời. Nếu câu trả lời dài thì `total_ms` sẽ cao dù TTFT rất nhanh, dễ gây đánh giá sai SLO.
  - Hai chỉ số có nút thắt khác nhau: TTFT chịu ảnh hưởng của hàng đợi chờ slot, retry/backoff và pha prefill (phụ thuộc độ dài prompt), còn TPOT phụ thuộc pha decode. Tách riêng mới biết cần tối ưu khâu nào.

**A2.** p95 TTFT tự tính và so với `results/baseline.json`:
- Đọc 137 dòng log trong `results/baseline.requests.jsonl` (137/137 đều trả HTTP 200), sắp xếp tăng dần trường `ttft_ms`:
  - Theo cách lấy phân vị `min(n - 1, int(q * n))` (giống hàm `pct()` trong `vlab/gateway.py`): với `n = 137`, p95 nằm ở index `int(0.95 * 137) = 130` → **196,7 ms** (cách nearest-rank `ceil(0.95 * 137) - 1 = 130` cũng cho đúng 196,7 ms).
  - Tương tự: p50 = 131,1 ms (index 68), p99 = 278,5 ms (index 135).
- So với `results/baseline.json` (`ttft_ms`: p50 = 131,1 ms, p95 = 196,7 ms, p99 = 278,5 ms; `success_rate` = 1,0; `good_rate` = 1,0; `meets_slo` = `true`): khớp hoàn toàn. Nếu dùng thư viện nội suy tuyến tính như `numpy.percentile` thì số có thể lệch nhẹ vài phần mười ms do khác cách tính phân vị.

**A3.** Error budget 30 ngày (phút, số request lỗi ở 300 req/phút):
- SLO availability 99% trong 30 ngày → error budget là 1% (`0,01`).
- Theo thời gian: `30 × 24 × 60 = 43.200` phút → budget = `43.200 × 1%` = **432 phút** (7 giờ 12 phút).
- Ở lưu lượng 300 req/phút: tổng 30 ngày có `43.200 × 300 = 12.960.000` request → budget là `12.960.000 × 1%` = **129.600 request lỗi** (trung bình tối đa 3 request lỗi/phút).

## Phần B: Resilience dưới chaos

**B1.** Bảng trước/sau theo từng hook:

| Thay đổi | errors: success / p95 / amp | outage: success / p95 / amp | ratelimit: success / p95 / amp |
|---|---|---|---|
| starter (`results/before/chaos.json`) | 0,7681 / 157,6 ms / 1,000 | 0,0000 / null / 1,000 | 0,8519 / 190,5 ms / 1,000 |
| + Retry (`max_attempts=3`, `is_retryable`, `backoff_delay` full jitter + tôn trọng `retry-after`) | 1,0000 / 234,4 ms / 1,290 | 0,0000 / null / 3,000 | 0,9136 / 2155,9 ms / 1,321 |
| + Fallback (`fallback_model="fallback-small"`) | 1,0000 / 212,1 ms / 1,290 | 1,0000 / 218,7 ms / 4,000 | 0,9753 / 3156,5 ms / 1,580 |
| + CircuitBreaker (`threshold=5`, `reset_s=2.0`, `results/chaos.json`) | 1,0000 / 216,2 ms / 1,290 | 1,0000 / 157,8 ms / 1,304 | 0,9383 / 2215,6 ms / 1,420 |

Ghi chú từ số đo cuối (`results/chaos.json`):
- Ở `errors` (20% trả 503): retry tối đa 3 lần với backoff mũ (base 50 ms, cap 400 ms, full jitter) đưa `success_rate` từ 0,7681 lên 1,0, p95 TTFT là 216,2 ms (vẫn dưới 800 ms) và `amplification` = 1,29 (89 provider calls / 69 req, gần mức lý thuyết `1 / 0,8 = 1,25`).
- Ở `outage` (`main-large` sập hẳn): chỉ bật retry làm `amplification` vọt lên 3,0 mà vẫn 0% thành công; bật thêm `fallback-small` thì `success_rate` lên 1,0 nhưng mỗi request vẫn gọi chết 3 lần vào `main-large` rồi mới chuyển fallback (`amplification` = 4,0). Khi thêm `CircuitBreaker` 3 trạng thái (`closed → open → half-open`), sau 5 lỗi liên tiếp breaker mở và chuyển thẳng sang `fallback-small` (`fallback_share = 1,0`), chỉ thả 1 probe sau mỗi 2 giây → `amplification` giảm từ 4,0 xuống còn 1,304 (90 calls / 69 req) và p95 TTFT hạ xuống 157,8 ms.

**B2.** Status được retry và lý do:
- Chỉ retry các mã lỗi tạm thời: `429` (hết hạn mức tạm thời), `502`, `503` (provider quá tải/chập chờn), `504` (timeout). Các lỗi này có khả năng thành công khi thử lại sau một khoảng chờ có jitter.
- Không retry các lỗi 4xx phía client như `400`, `401`, `403`, `404`, `422`.
- Nếu retry `400` hoặc `401` sẽ vô ích vì request sai cấu trúc hoặc sai key gửi lại bao nhiêu lần vẫn lỗi; nó chỉ làm tăng `amplification` vô ích, giữ thread ở gateway, kéo dài độ trễ cho người dùng và tốn quota. Riêng retry `401` liên tục còn dễ bị provider hiểu nhầm là brute-force key và gây rác log bảo mật.

**B3.** Đánh đổi `retry-after` với TTFT ở `ratelimit`:
- Khi provider cắt ITPM xuống 15.000 token/phút (~250 token/s) trong khi `shop` gửi 8 req/s (~576 token/s), provider trả `429` kèm `retry-after ≥ 1 s`.
- Ở starter (`results/before/chaos.json`, không retry): `success_rate = 0,8519` (12/81 request dính 429), p95 TTFT rất thấp là 190,5 ms nên `good_rate = 0,8519`.
- Khi bật retry tôn trọng `retry-after` (trần 1,5 s + jitter 0–50 ms, `results/chaos.json`): `success_rate` tăng lên 0,9383 (76/81 thành công, còn 3 lỗi 429 và 2 lỗi 503, `amplification = 1,420`), nhưng vì phải ngủ theo `retry-after` nên p95 TTFT tăng vọt lên 2215,6 ms (p99 = 3203,0 ms), vượt SLO 800 ms làm `good_rate` giảm nhẹ còn 0,8025.
- Mình chọn tôn trọng `retry-after` để ưu tiên availability và tránh bắn retry sớm khi bucket phía provider chưa kịp nạp (nếu ép cap dưới 400 ms thì thử lại vẫn dính 429 và tạo retry storm). Với chat CSKH, chờ thêm 1–2 giây vẫn ổn hơn báo lỗi ngay; còn muốn vừa giữ availability vừa giữ TTFT ≤ 800 ms thì phải chặn từ tầng rate limit ở gateway (Phần C) hoặc nâng hạn mức ITPM.

## Phần C: Công bằng giữa tenant và load shedding

**C1.** Cách chọn `tenant_rate_per_s`, `tenant_burst`:
- `main-large` có 6 decode slot, mỗi request tốn khoảng `0,12 s (TTFT) + 31 × 0,0086 s (decode) ≈ 0,39 s`. Theo định luật Little, công suất tối đa của provider khoảng `6 / 0,39 ≈ 15,4 req/s`.
- Chọn `tenant_rate_per_s = 9.5`: lớn hơn tải bình thường của một tenant cao điểm (`baseline` chạy Poisson 8 req/s nhưng thực tế 137 req/15 s ≈ 9,1 req/s nên không bị cắt nhầm), đồng thời kìm `noisy` từ 30 req/s xuống còn 9,5 req/s. Khi `noisy` (9,5) chạy cùng `shop` (5), tổng tải xuống provider khoảng 14,5 req/s, vẫn dưới ngưỡng 15,4 req/s.
- Chọn `tenant_burst = 14`: đủ để hấp thụ các cụm đến ngẫu nhiên (Poisson burst) của `baseline` mà không bị dính `429` (`success_rate = 1,0`), còn với `noisy` (30 req/s) thì burst hết chỉ sau ~0,5 giây đầu rồi bị hãm về 9,5 req/s.
- Chọn `max_inflight = 12` (và shed sớm khi `recent_p95_ttft_ms > 650 ms` và `inflight >= 7`): gồm 6 slot đang chạy + tối đa 6 request xếp hàng. Mỗi ~65 ms có 1 slot trống nên chờ tối đa 6 request chỉ cộng khoảng 390 ms + 120 ms TTFT nền ≈ 510 ms (vẫn dưới 800 ms), đồng thời 6 slot luôn có việc để chạy hết công suất.

**C2.** 503 sớm so với xếp hàng, số `shop`/`noisy` trước và sau:
- Nếu không giới hạn hàng đợi (starter), khi tổng tải vượt ~15,4 req/s thì hàng đợi kéo dài liên tục. Kết quả là cả request của `shop` cũng phải chờ hàng giây, quá hạn SLO 800 ms hoặc timeout `504` — provider tốn tài nguyên xử lý những request mà người dùng đã coi là hỏng. Ngược lại, chặn `429` bằng `TokenBucket` và trả `503` sớm bằng `should_shed` giúp giữ hàng đợi ngắn để các request được nhận vào đều hoàn thành trong SLO.
- Số liệu trước và sau (`results/before/fairness.json` → `results/fairness.json`):
  - `shop` (5 req/s, 36 req): `good_rate` tăng từ **0,1111** (p95 TTFT = 9958,2 ms, 2 lỗi `504`) lên **0,9444** (34/36 đạt SLO, chỉ 2 request bị `503` sớm lúc burst đầu, p95 TTFT giảm xuống **365,5 ms**).
  - `noisy` (30 req/s, 305 req): 197 request bị chặn sớm `429` và 7 request bị `503`, nhưng 101 request lọt qua đều có p95 TTFT = 473,1 ms → `good_rate` của chính `noisy` cũng tăng từ **0,0459** (p95 = 9930,6 ms) lên **0,3311**.
  - Toàn hệ thống (`all`, 341 req): `good_rate` tăng từ **0,0528** lên **0,3959**, p95 TTFT giảm từ **9938,3 ms** xuống **470,6 ms**.

**C3.** Token bucket khi có nhiều replica và bản production:
- Nếu chạy 3 replica gateway mà vẫn dùng `TokenBucket` trong bộ nhớ từng process, mỗi replica đếm riêng nên một tenant gửi qua load balancer có thể dùng gấp 3 lần hạn mức (`28,5 req/s`, `burst = 42`), làm quá tải provider. Còn nếu chia cứng hạn mức cho 3 thì khi traffic đổ lệch về 1 replica, tenant hợp lệ lại bị trả `429` oan.
- Để chạy production cần:
  - Đưa trạng thái bucket lên **Redis** và cập nhật bằng **Lua script nguyên tử** (đọc, nạp token và trừ token trong một thao tác duy nhất để tránh race condition giữa các replica).
  - Giới hạn theo **token (TPM — input/output tokens per minute)** thay vì chỉ đếm số request, vì với LLM một prompt dài 10.000 token tốn gấp rất nhiều lần prompt 100 token (trừ trước theo ước lượng đầu vào rồi đối soát lại theo `gen_ai.usage.input_tokens` và `output_tokens`).

## Phần D: Capacity, đầu gối, Little's law

**D1.** Đầu gối trước và sau, goodput theo offered:

| Offered (req/s) | Starter goodput (`before/ramp.csv`) | Starter p95 TTFT | Policy goodput (`ramp.csv`) | Policy p95 TTFT | Policy `good_rate` |
|---:|---:|---:|---:|---:|---:|
| 4 | 3,50 | 153,1 ms | 3,50 | 159,6 ms | 1,0000 |
| 8 | 6,33 | 197,4 ms | 6,33 | 187,6 ms | 1,0000 |
| 12 | 11,83 | 368,3 ms | 11,83 | 409,0 ms | 1,0000 |
| 16 | 15,17 | 861,6 ms | 16,17 | 503,5 ms | 0,9238 |
| 20 | 7,00 | 1563,9 ms | 16,33 | 499,0 ms | 0,8448 |
| 24 | 7,50 | 3142,9 ms | 16,17 | 527,8 ms | 0,6690 |
| 28 | 3,17 (20,9% max) | 5202,8 ms | 14,83 (90,8% max) | 545,4 ms | 0,5028 |

- Trước khi sửa (`results/before/ramp_meta.json`, `results/before/ramp.csv`): đầu gối nằm quanh 12–16 req/s (`first_step_below_slo_rps = 16`, `max_goodput_rps = 15,17`). Qua ngưỡng này hàng đợi phình lớn làm p95 TTFT vọt lên 5202,8 ms và goodput tụt thảm xuống 3,17 req/s ở mức 28 req/s.
- Sau khi sửa (`results/ramp_meta.json`, `results/ramp.csv`): đầu gối vẫn ở 16 req/s (`first_step_below_slo_rps = 16`, `max_goodput_rps = 16,33`), nhưng từ 16 đến 28 req/s `should_shed` chặn tải dư bằng `503` nên p95 TTFT giữ ổn định trong khoảng 499–545 ms (< 800 ms) và goodput ở 28 req/s vẫn đạt **14,83 req/s (= 90,8% `max_goodput_rps`, vượt ngưỡng ≥ 80%)**.

**D2.** Kiểm Little's law:
- Theo định luật Little `L = λ · W`, với `S = 6` decode slot của `main-large` thì thông lượng tối đa lý thuyết là `λ_max = S / W`.
- Đo từ `results/baseline.requests.jsonl` (`n = 137`): `mean total_ms = 405,9 ms` (`median = 399,6 ms`, gồm `mean ttft_ms = 135,1 ms` và `31 × 8,72 ms ≈ 270,3 ms` decode). Nếu tính thời gian phục vụ thuần không gồm chờ hàng đợi nhỏ thì `W_0 ≈ 120 + 31 × 8,68 = 389 ms` (`0,389 s`).
- Thay vào công thức: `6 / 0,389 ≈ 15,4 req/s` (hoặc dùng `mean total_ms`: `6 / 0,4059 ≈ 14,8 req/s`).
- So với thực đo: starter đạt `15,17 req/s` (`results/before/ramp_meta.json`), rất khớp với 15,4 req/s. Policy mới đạt `16,33 req/s` (`results/ramp_meta.json`), nhỉnh hơn lý thuyết ~6% vì mỗi bậc ramp chỉ phát tải trong 6 giây ngắn (các request đang chạy ở cuối giây thứ 6 hoàn tất ngay sau đó vẫn được tính vào tử số `requests / 6`) và `max_inflight = 12` giữ 6 slot luôn kín tải.

**D3.** Số replica cho 60 req/s và giả định:
- Dù đỉnh lý thuyết ~15,4 req/s, để chạy ổn định dưới đầu gối (đạt `good_rate ≥ 99%` và p95 TTFT ≤ 800 ms dưới tải Poisson, ~75–80% tải) thì mỗi replica provider gánh an toàn khoảng **12 req/s**.
- Số replica provider: cần tối thiểu `ceil(60 / 12) = 5` replica để gánh 60 req/s; cộng dự phòng **N+1** (chịu rớt 1 replica hoặc rolling update) → nên triển khai **6 replica provider**.
- Số replica gateway: gateway chỉ xử lý I/O nhẹ (auth, rate limit, proxy SSE), 1 instance gánh được trên 200 req/s; nên cần **2–3 replica gateway** sau load balancer để đảm bảo HA (N+1), kết hợp `/readyz` draining và Redis/Lua cho bucket dùng chung.
- Giả định: độ dài prompt/output giữ quanh mức baseline (~72 input token, `max_tokens = 32`, `W ≈ 0,39 s`); tải chia đều qua các replica theo phân phối Poisson (không có spike đột biến lớn hơn 60 req/s); hạn mức ITPM của provider được nâng tương ứng (`≥ 260.000` ITPM) hoặc chia nhiều API key.

## Phần E: Cảnh báo, runbook, postmortem

**E1.** Ngưỡng và % budget mỗi rule:
Với SLO 99% trong 30 ngày (720 giờ, budget = 1%), tỉ lệ budget tiêu trong cửa sổ dài `W_long` (giờ) ở mức burn rate `B` là `(B × W_long) / 720`. Trong `submission/alerts.json` mình cấu hình 3 luật (cửa sổ ngắn = 1/12 cửa sổ dài):

| Rule | Severity | Cửa sổ dài / ngắn | Burn rate | % Budget tiêu trong cửa sổ dài | Kết quả (`results/alerts.json`) |
|---|---|---|---:|---:|---|
| `page-fast` | `page` | 60p (1h) / 5p | 14,4× | `14,4 × 1 / 720 = 2%` | Bắt `fast_burn` sau 34 phút; không page `blip` |
| `page-slow` | `page` | 360p (6h) / 30p | 6,0× | `6 × 6 / 720 = 5%` | Bắt `slow_burn` sau 273 phút |
| `ticket-chronic` | `ticket` | 4320p (72h) / 360p (6h) | 1,0× | `1 × 72 / 720 = 10%` | Tạo ticket `chronic` sau 2200 phút, không page |

Cửa sổ dài giúp lọc nhiễu (`blip` 3 phút 30% lỗi chỉ tạo burn trung bình ~1,5× trên cửa sổ 1 giờ nên không page, và 6 spike 1 phút có `noise_pages = 0`; trong khi starter `results/before/alerts.json` bị `blip_paged = true`, `chronic_paged = true`, `noise_pages = 5`). Cửa sổ ngắn (1/12) giúp cảnh báo tự tắt nhanh ngay khi sự cố kết thúc.

**E2.** Runbook cảnh báo page nhanh (`page-fast`):
- **Triệu chứng:** `page-fast` bắn khi burn rate > 14,4× (tỉ lệ lỗi > 14,4%) trên cả cửa sổ 1 giờ và 5 phút; người dùng agent CSKH gặp lỗi 5xx/429 hoặc không nhận được phản hồi.
- **Kiểm tra nhanh (5 phút đầu):**
  1. Kiểm tra `GET /healthz` và `GET /readyz` của gateway xem process có sống và sẵn sàng nhận tải không.
  2. Xem log JSON (`results/*.requests.jsonl`) lọc theo `status`, `reason` (`provider_503`, `provider_429`, `breaker_open`, `tenant_rate_limit`, `shed`), `tenant`, `model`, `fallback`, `attempts`, `ttft_ms`, `tpot_ms` và lần theo `correlation_id`.
  3. Kiểm tra trace OTel GenAI (`results/*.spans.jsonl` / Jaeger) với các thuộc tính `gen_ai.request.model`, `gen_ai.response.model`, `gen_ai.usage.input_tokens`, `http.response.status_code`, `app.tenant`, `app.attempts`.
  4. Kiểm tra `GET /admin/stats` của provider (hoặc trang status nhà cung cấp) để xem `e503`, `e429` và phân bổ theo model.
- **Các bước giảm thiểu theo thứ tự:**
  1. Nếu lỗi `provider_503` tập trung ở `main-large`: kiểm tra `CircuitBreaker` đã mở chưa và traffic đã sang `fallback-small` (`fallback = true`) chưa; nếu chưa thì hạ tạm `breaker_failure_threshold` hoặc chuyển thẳng sang `fallback-small`.
  2. Nếu một tenant spam gây `429` hoặc `shed`: nhóm log theo `tenant`, siết `tenant_rate_per_s` / `tenant_burst` (hoặc chặn tạm key) cho tenant ồn để giữ ổn định cho `shop` và `bank`.
  3. Nếu quá tải chung làm `ttft_ms > 800 ms`: giảm `max_inflight` để shed sớm giữ goodput, đồng thời scale thêm replica provider nếu có.
  4. Nếu dính `provider_429` toàn cục (hết ITPM): xoay sang API key dự phòng hoặc giảm tạm `max_tokens`.
- **Escalate:** Nếu sau 15 phút xử lý mà burn rate 5 phút vẫn > 14,4×, hoặc cả `main-large` lẫn `fallback-small` đều lỗi, hoặc tenant ưu tiên (`bank`, `shop`) bị ảnh hưởng nặng (> 5% budget), báo ngay Tech Lead SRE và liên hệ đầu mối hỗ trợ của provider.
- **Đóng cảnh báo:** Khi burn rate cửa sổ 5 phút duy trì < 1× liên tục ít nhất 15 phút, p95 TTFT ≤ 800 ms, `success_rate ≥ 99%`, `fallback_share` ổn định như kế hoạch và đã mở ticket viết postmortem trong 48 giờ.

**E3.** Postmortem sự cố `fast_burn` (không đổ lỗi, ≤ 1 trang):
- **Tóm tắt:** Ngày 5 lúc 10:00–11:00 (`start_min = 7800` trong `results/alerts.json`), `cskh-agent-gateway` bị tăng tỉ lệ lỗi lên 25% trong 60 phút đúng giờ cao điểm (~300 req/phút). Cảnh báo `page-fast` kích hoạt sau 34 phút; sự cố kết thúc lúc 11:00.
- **Tác động:** Tiêu **4,66%** error budget 30 ngày (`budget_consumed = 0.0466`, tương đương ~20,1 phút downtime quy đổi trên 432 phút). Khoảng 1/4 số request CSKH trong khung giờ đó bị lỗi hoặc chậm; không mất dữ liệu khách hàng.
- **Timeline (Ngày 5):**
  - `10:00` (`min 7800`): Tỉ lệ lỗi trên `main-large` tăng từ 0,1% lên 25%.
  - `10:34` (`min 7834`, +34 phút): Burn rate ở cả cửa sổ 60 phút và 5 phút cùng vượt 14,4× → `page-fast` báo SRE trực.
  - `10:37`: SRE nhận cảnh báo, kiểm tra log JSON (`reason = provider_503`, `model = main-large`), thấy lỗi 25% phân tán nên circuit breaker (đếm 5 lỗi liên tiếp) không tự mở hoàn toàn.
  - `10:42`: Chuyển một phần tải sang `fallback-small` theo runbook và mở ticket với nhà cung cấp LLM.
  - `11:00` (`min 7860`): Provider khắc phục cụm decode lỗi, tỉ lệ lỗi về lại 0,1%.
  - `11:05`: Cửa sổ ngắn 5 phút hạ dưới ngưỡng, cảnh báo tắt. `11:20`: Xác nhận ổn định và đóng sự cố.
- **Nguyên nhân gốc (giả định):** Một phần cụm decode `main-large` phía provider gặp lỗi/quá tải làm 25% request trả `503` ngẫu nhiên. Phía gateway phát hiện chậm hơn kỳ vọng vì: (1) lỗi 25% rải rác khó tạo chuỗi 5 lỗi liên tiếp để mở `CircuitBreaker`; (2) luật `page-fast` (60m/5m, 14,4×) cần ~34 phút tích lũy ở mức lỗi 25% mới vượt ngưỡng trung bình 1 giờ.
- **Điều làm tốt:** Luật `page-fast` bắt đúng sự cố mà không gây báo động giả suốt 30 ngày (`noise_pages = 0`); log có đủ `correlation_id`, `reason`, `model` giúp xác định nguyên nhân trong 3 phút; cửa sổ ngắn 5 phút giúp xác nhận hồi phục nhanh.
- **Điều cần cải thiện:** Circuit breaker chỉ đếm lỗi liên tiếp chưa hiệu quả với lỗi cục bộ 20–30%; cần phát hiện và tự động định tuyến fallback sớm hơn.
- **Action items:**
  1. Đổi `CircuitBreaker` sang tính tỉ lệ lỗi theo cửa sổ trượt (mở khi > 20% lỗi trong 50 request gần nhất) — Owner: Gateway Team (Hạn: T+7 ngày).
  2. Thêm biểu đồ theo dõi `fallback_share`, `amplification` và tỉ lệ lỗi theo từng model trên dashboard — Owner: SRE Team (Hạn: T+5 ngày).
  3. Diễn tập GameDay kịch bản lỗi 25% để rút thời gian chuyển fallback xuống dưới 10 phút — Owner: SRE On-call Lead (Hạn: T+14 ngày).

## Ghi chú dùng AI

Có dùng trợ lý AI (Antigravity) để hỏi lại các khái niệm SRE (TTFT/TPOT, full jitter, circuit breaker, token bucket, định luật Little, burn rate nhiều cửa sổ), hỗ trợ viết và chỉnh sửa code trong `submission/policy.py`, cấu hình `submission/alerts.json` và biên tập lại câu chữ trong `submission/REPORT.md`. Toàn bộ số liệu đều được mình tự chạy lại trên máy bằng `lab.py all`, đối chiếu trực tiếp từng tệp trong `results/` và kiểm tra hình thức bằng `python -m labkit`.
