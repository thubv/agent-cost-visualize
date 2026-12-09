# agent-cost-visualize

Tool đo tiền Claude Code đã tiêu, chia theo dự án, vai trò, session và subagent. Dùng khi chạy nhiều session cùng lúc (1 PM điều phối + các Dev) và mỗi session lại mở thêm subagent.

## Phương châm

1. **Số thật, không ước lượng.** Chỉ đọc transcript local `~/.claude/projects/**/*.jsonl`. Không gọi API, không đoán token.
2. **Tiền = token × giá của đúng model gọi lượt đó.** Tách 4 phần: input, cache ghi (5m ×1,25, 1h ×2 giá input), cache đọc (giá riêng từng model), output. Fast mode nhân thêm theo `pricing.json`. Endpoint vùng Bedrock/Vertex (`us.`, `eu.`…) ×1,1. Chiết khấu hợp đồng (`billing.discount`) và alias ARN (`model_aliases`) chỉ ở config người dùng.
3. **Lọc trùng trước khi cộng.** Một response bị ghi thành nhiều dòng (mỗi content block một dòng), nên chỉ tính một lần theo `message.id`. Việc lọc làm trên toàn bộ file, không chỉ trong từng file.
4. **Thấy được quan hệ, không chỉ tổng.** Cây chi phí gồm các tầng: dự án → vai trò → session → subagent (có thể lồng nhiều tầng). Số ở mỗi nút cha bằng tổng các nút con.
5. **So sánh phải cùng điều kiện.** So có/không subagent thì cùng model (≥80% chi phí cả cây), cùng tổng lần gọi (gồm subagent), có khoảng tin cậy 95% và đủ mẫu (≥10 mỗi nhóm) mới kết luận. Đây vẫn là tương quan, không phải nhân quả.
6. **Phân biệt tự tiêu và giao việc.** Mỗi vai trò tách hai phần: tiền session tự dùng và tiền subagent tiêu. Kèm số lần gọi, số lần gọi/agent, $/agent và tỉ lệ cache hit, để biết chi phí phụ thuộc vào việc chia agent ra sao.
7. **Liên kết phải có bằng chứng trong transcript.**
   1. Subagent → cha: `meta.json.toolUseId` khớp `tool_use.id`; thiếu thì dùng `parentAgentId`.
   2. Session → session (PM giao Dev, Dev báo PM): câu gửi trong lệnh giao việc (`dispatch.markers` trong config, mặc định `tmux send-keys`) khớp 80 ký tự đầu với prompt của session nhận trong 30 phút. Brief gửi qua file không nối được, nên số này là cận dưới.
   3. Vai trò lấy từ tên session theo `roles` trong config. Session sau `/clear` chưa đặt tên thừa hưởng vai trò của session cùng `bridgeSessionId`. Session chưa đặt tên trao đổi với từ 2 Dev trở lên được gán "PM (suy ra)". Ngoài ba cách này không tự suy luận thêm.
   4. Session fork chép lịch sử: lượt gọi trùng thuộc về session có `sessionId` khớp, không thuộc bản chép.
8. **Gợi ý tối ưu phải có số.** Mỗi gợi ý trong `optimize.py` kèm bằng chứng đo được, tiền tiết kiệm ghi rõ "tối đa" (trần) hay "ước tính" (nêu giả định), và cách làm cụ thể. Không có số thì không đưa gợi ý.
9. **Dùng được trên máy người khác.** Mặc định trong `agent_cost/defaults.json` không gắn với cách đặt tên của ai; cấu hình riêng ở `~/.config/agent-cost-visualize/config.json` (Windows: `%APPDATA%`; đường dẫn xử lý trong `agent_cost/paths.py`). Chạy được trên macOS, Linux, Windows: mọi file đọc/ghi dùng UTF-8, worker `multiprocessing` ở mức module. `--anonymize` ẩn tên trước khi chia sẻ.
10. **Thiếu thì nói thiếu.** Model chưa có trong `pricing.json` được tính $0 và ghi tên ở đầu report.
11. **Nhẹ và nhanh.** Chỉ dùng Python stdlib. Quét song song, cache kết quả từng file theo size và mtime. Toàn bộ 13 GB transcript chạy khoảng 5 giây khi đã có cache.

## Luồng

```
~/.claude/projects/<dự án>/<session>.jsonl ─────────┐
<session>/subagents/agent-*.jsonl + .meta.json ─────┤
                                                    ▼
scan.py (song song, cache theo OS qua paths.py: ~/.cache/agent-cost-visualize)
   │  lấy usage, title, tool_use Agent
   ▼
model.py ──> lọc trùng message.id ──> pricing.py ──> leaves (session | agent, parent)
   │              config (defaults.json + ~/.config) ──> vai trò, lệnh giao việc
   ▼
__main__.py ──> optimize.py (gợi ý) ──> ~/agent-cost-report/<dự án|all>_<từ>_<đến>.html (template.html + dữ liệu) + .json cùng tên + bảng tóm tắt ra terminal
                                                       │
                                  /cost-report (plugin): Claude đọc report.json ──> mục "Nhận định của Claude" (không sửa code)
```

## Lệnh

```bash
python3 -m agent_cost
python3 -m agent_cost --project demo --since 2026-11-28
python3 -m unittest discover -s tests -t .
```

## Khi sửa

1. Bảng giá đổi: chỉ sửa `pricing.json`. Lấy giá từ trang pricing chính thức, không lấy từ trí nhớ.
2. Vai trò mặc định cho mọi người: `agent_cost/defaults.json`. Vai trò riêng của mình: `~/.config/agent-cost-visualize/config.json`.
3. Tên dự án = thư mục cấp 1 dưới `workspace_root` (không đặt thì lấy thư mục gốc git), bỏ đuôi worktree (`-wt`, `.claude/worktrees`).
4. Biểu đồ: giữ thứ tự màu categorical đã kiểm bằng validator của skill dataviz. Màu đi theo thành phần (input/cache/output), không đi theo thứ hạng.
5. Thêm luật tối ưu: một hàm trong `optimize.py`, thêm vào `RULES`, kèm test trong `OptimizeTest`.
6. Plugin: `.claude-plugin/`, `commands/cost-report.md`, `skills/cost-report/SKILL.md`. Kiểm bằng `claude plugin validate .`.
7. Phát hành: tăng `version` trong `.claude-plugin/plugin.json`, đẩy tag `v<version>`; `.github/workflows/release.yml` test, đóng gói bằng `scripts/package_plugin.py` (chỉ file plugin cần để chạy) và đính `agent-cost.zip` vào GitHub Release. Thêm file runtime mới ngoài `agent_cost/`, `commands/`, `skills/`, `.claude-plugin/` thì thêm vào `INCLUDED_FILES`/`INCLUDED_DIRS`.
