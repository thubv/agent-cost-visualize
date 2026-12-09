---
name: cost-report
description: Đo chi phí Claude Code đã tiêu từ transcript local (~/.claude/projects) theo dự án, vai trò, session, subagent, kèm gợi ý tối ưu. Dùng khi người dùng hỏi đã tốn bao nhiêu tiền/token, session hay subagent nào tốn nhất, cache hit, hay cách giảm chi phí Claude Code.
---

# Báo cáo chi phí Claude Code

Chạy:

```bash
PYTHONPATH="${CLAUDE_PLUGIN_ROOT}" python3 -m agent_cost [--project tên] [--since YYYY-MM-DD] [--until YYYY-MM-DD] [--anonymize]
```

Windows cmd: `set PYTHONUTF8=1&& set PYTHONPATH=${CLAUDE_PLUGIN_ROOT}&& py -3 -m agent_cost ...`. PowerShell: `$env:PYTHONUTF8="1"; $env:PYTHONPATH="${CLAUDE_PLUGIN_ROOT}"; py -3 -m agent_cost ...`. Không có `py` thì dùng `python`. Mở report: `open` (macOS), `xdg-open` (Linux), `start "" "<đường dẫn>"` (Windows cmd).

1. Output terminal: bảng top dự án/vai trò, dòng `tổng`, danh sách `gợi ý tối ưu`, đường dẫn `report:` (HTML) và file `.json` cạnh nó.
2. Trả lời bằng số trong output; muốn chi tiết hơn thì đọc file `.json` (trường `leaves`, `links`, `recommendations`).
3. Khi báo cáo đầy đủ, thêm mục "Nhận định của Claude" theo phần cuối file này.
4. Tiền tính theo giá API công khai trong `pricing.json` của plugin; nhãn `billing.label` trong `report.json` nói số này có khớp hóa đơn không (gói seat thì không).
5. Cấu hình riêng (vai trò theo tên session, lệnh giao việc giữa các session, thư mục gốc dự án, cách trả tiền `billing`, `model_aliases` cho ARN Bedrock): file config theo hệ điều hành (macOS/Linux `~/.config/agent-cost-visualize/config.json`, Windows `%APPDATA%\agent-cost-visualize\config.json`), xem README của plugin.

## Nhận định của Claude

Sau phần `gợi ý tối ưu`, đọc file `.json` cạnh đường dẫn `report:` bằng Read (file lớn thì đọc từng phần hoặc lọc bằng Python). Đọc `report.json` bằng Python thì luôn `open(..., encoding="utf-8")` hoặc `python -X utf8`: Windows tiếng Nhật/Trung mặc định cp932/cp936 sẽ lỗi giải mã. Sau đó thêm mục riêng "Nhận định của Claude". Mục này tách khỏi `gợi ý tối ưu` (phần của 7 luật trong `optimize.py`, giữ nguyên số, không sửa).

Trường dùng được: `leaves` (mỗi nút: `kind`, `project`, `role`, `parent`, `calls`, `cost`, `tokens`, `by_model`, `model_calls`, `daily` (ngày → `[input, cache_write, cache_read, output]` $), `fast`/`regional` (`[số lượt, $]`, chỉ có khi khác 0), `curve` chỉ có ở `kind=session`), `model_ids` (id thô → id chuẩn), `links` (`from`, `to`, `count`), `role_model` (mỗi dòng: `project`, `role`, `model` id chuẩn, `part` self|subagent, `cost`, `calls`, `cost_per_call`, `cache_hit`, `sessions`, `agents`, `priced`), `recommendations`, `stats`, `call_buckets` (mốc lượt gọi; `curve[i]` = `[số lượt, tiền, token]` của khoảng thứ i).

Luật:

1. Mỗi ý phải trích số cụ thể và ghi trường json lấy số, VD `(leaves[].cost, kind=agent)`. Không có số thì không nói. Cách làm cũng vậy: chỉ khuyên đổi model, đổi cách chia agent hay cách làm khác khi có số trong report cho thấy cách đó rẻ hơn; không có số thì bỏ ý đó.
2. Tiền tiết kiệm ghi rõ "tối đa" (trần) hoặc "ước tính" (nêu giả định). Không ghi số tiền trơn.
3. Không lặp lại ý đã có trong `recommendations` (so theo `id` và nội dung).
4. Khi so sánh hai nhóm, ghi rõ đây là tương quan, không phải nhân quả. Chỉ so khi mỗi nhóm có ít nhất 10 mẫu.
5. Tối đa 5 ý. Mỗi ý kèm một cách làm cụ thể (lệnh, cài đặt hoặc thao tác).
6. Không gọi API, không đoán token. Model nằm trong `unpriced_models` (bị tính $0) thì nhắc, đừng đưa vào so sánh. Không khuyên thêm giá vào `pricing.json` ngoài giá trang pricing chính thức của Anthropic. Model trông như chạy local (đường dẫn file, `.gguf`, Ollama, LM Studio…) thì nói đó là model local, không có giá API, $0 là đúng.
