---
description: Báo cáo chi phí Claude Code (dự án → vai trò → session → subagent) kèm gợi ý tối ưu
argument-hint: "[--project tên] [--since YYYY-MM-DD] [--until YYYY-MM-DD] [--anonymize]"
allowed-tools: Bash(PYTHONPATH=*), Bash(py:*), Bash(python:*), Bash(set PYTHONPATH=*), Bash(set PYTHONUTF8=*), Bash($env:PYTHONPATH=*), Bash($env:PYTHONUTF8=*), Bash(open:*), Bash(xdg-open:*), Bash(start:*), Read(~/agent-cost-report/*)
---

Chạy đúng lệnh sau bằng Bash (cần Python ≥ 3.10, không cần cài thêm gói). Lệnh dưới là bản macOS/Linux; shell khác dùng bản tương đương:

```bash
PYTHONPATH="${CLAUDE_PLUGIN_ROOT}" python3 -m agent_cost $ARGUMENTS
```

1. Windows cmd: `set PYTHONUTF8=1&& set PYTHONPATH=${CLAUDE_PLUGIN_ROOT}&& py -3 -m agent_cost $ARGUMENTS` (không có dấu cách trước `&&`).
2. Windows PowerShell: `$env:PYTHONUTF8="1"; $env:PYTHONPATH="${CLAUDE_PLUGIN_ROOT}"; py -3 -m agent_cost $ARGUMENTS`. Máy không có `py` thì thay bằng `python`.

Sau đó trả lời người dùng, ngắn gọn:

1. Tổng tiền, số lần gọi, cache hit (lấy từ dòng `tổng` của output).
2. Ba gợi ý tối ưu đầu tiên trong phần `gợi ý tối ưu`, giữ nguyên số tiền và bằng chứng; không tự thêm gợi ý không có trong output.
3. Mục "Nhận định của Claude" theo luật bên dưới.
4. Đường dẫn file `report:` để mở báo cáo HTML; nếu người dùng muốn thì mở bằng `open <đường dẫn>` (macOS), `xdg-open <đường dẫn>` (Linux) hoặc `start "" "<đường dẫn>"` (Windows cmd).
5. Nhắc nguyên văn nhãn `billing.label` trong `report.json` (cách trả tiền và chiết khấu nếu có).

Sau phần `gợi ý tối ưu`, đọc file `.json` cạnh đường dẫn `report:` bằng Read (file lớn thì đọc từng phần hoặc lọc bằng Python). Đọc `report.json` bằng Python thì luôn `open(..., encoding="utf-8")` hoặc `python -X utf8`: Windows tiếng Nhật/Trung mặc định cp932/cp936 sẽ lỗi giải mã. Sau đó thêm mục riêng "Nhận định của Claude". Mục này tách khỏi `gợi ý tối ưu` (phần của 7 luật trong `optimize.py`, giữ nguyên số, không sửa).

Trường dùng được: `leaves` (mỗi nút: `kind`, `project`, `role`, `parent`, `calls`, `cost`, `tokens`, `by_model`, `model_calls`, `daily` (ngày → `[input, cache_write, cache_read, output]` $), `fast`/`regional` (`[số lượt, $]`, chỉ có khi khác 0), `curve` chỉ có ở `kind=session`), `model_ids` (id thô → id chuẩn), `links` (`from`, `to`, `count`), `role_model` (mỗi dòng: `project`, `role`, `model` id chuẩn, `part` self|subagent, `cost`, `calls`, `cost_per_call`, `cache_hit`, `sessions`, `agents`, `priced`), `recommendations`, `stats`, `call_buckets` (mốc lượt gọi; `curve[i]` = `[số lượt, tiền, token]` của khoảng thứ i).

Luật:

1. Mỗi ý phải trích số cụ thể và ghi trường json lấy số, VD `(leaves[].cost, kind=agent)`. Không có số thì không nói. Cách làm cũng vậy: chỉ khuyên đổi model, đổi cách chia agent hay cách làm khác khi có số trong report cho thấy cách đó rẻ hơn; không có số thì bỏ ý đó.
2. Tiền tiết kiệm ghi rõ "tối đa" (trần) hoặc "ước tính" (nêu giả định). Không ghi số tiền trơn.
3. Không lặp lại ý đã có trong `recommendations` (so theo `id` và nội dung).
4. Khi so sánh hai nhóm, ghi rõ đây là tương quan, không phải nhân quả. Chỉ so khi mỗi nhóm có ít nhất 10 mẫu.
5. Tối đa 5 ý. Mỗi ý kèm một cách làm cụ thể (lệnh, cài đặt hoặc thao tác).
6. Không gọi API, không đoán token. Model nằm trong `unpriced_models` (bị tính $0) thì nhắc, đừng đưa vào so sánh. Không khuyên thêm giá vào `pricing.json` ngoài giá trang pricing chính thức của Anthropic. Model trông như chạy local (đường dẫn file, `.gguf`, Ollama, LM Studio…) thì nói đó là model local, không có giá API, $0 là đúng.
