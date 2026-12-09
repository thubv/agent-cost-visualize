# agent-cost

Plugin Claude Code đo tiền Claude Code đã tiêu, đọc từ transcript local (`~/.claude/projects`). Chia theo dự án → vai trò → session → subagent, có thống kê và gợi ý tối ưu. Không gửi dữ liệu đi đâu.

## Cài

Cần Claude Code và Python ≥ 3.10.

### Cách 1: qua marketplace GitHub (tự cập nhật bằng `claude plugin update`)

```bash
claude plugin marketplace add thubv/agent-cost-visualize
claude plugin install agent-cost@agent-cost
```

### Cách 2: từ file release (không cần git)

1. Tải `agent-cost.zip` ở trang [Releases](https://github.com/thubv/agent-cost-visualize/releases/latest). Kiểm tra (không bắt buộc): `shasum -a 256 agent-cost.zip` khớp dòng trong `SHA256SUMS.txt`.
2. Giải nén vào thư mục cố định, VD `~/claude-plugins/`. Được thư mục `~/claude-plugins/agent-cost/`.
3. Cài:

   ```bash
   claude plugin marketplace add ~/claude-plugins/agent-cost
   claude plugin install agent-cost@agent-cost
   ```

4. Mở Claude Code mới (hoặc gõ `/reload-plugins`), gõ `/cost-report`.

Plugin cài kiểu này đọc thẳng từ thư mục đã giải nén, nên đừng xóa hay di chuyển thư mục đó. Bản mới: giải nén đè vào cùng chỗ rồi `/reload-plugins`. Gỡ: `claude plugin uninstall agent-cost@agent-cost` và `claude plugin marketplace remove agent-cost`.

### Chạy thử một session, không cài

```bash
claude --plugin-dir ~/Downloads/agent-cost.zip
claude --plugin-url https://github.com/thubv/agent-cost-visualize/releases/latest/download/agent-cost.zip
```

### Phát hành bản mới (người bảo trì)

1. Tăng `version` trong `.claude-plugin/plugin.json`, commit.
2. `git tag v<version>` rồi `git push origin v<version>`. Tag phải khớp `version`, sai thì workflow dừng.
3. Workflow `.github/workflows/release.yml` chạy unittest, đóng gói bằng `scripts/package_plugin.py`, `claude plugin validate --strict` bản đã giải nén, rồi đính `agent-cost.zip` + `SHA256SUMS.txt` vào GitHub Release.
4. Đóng gói thử ở máy: `python3 scripts/package_plugin.py` (ra `dist/agent-cost.zip`).

## Dùng

1. Trong Claude Code gõ `/cost-report`, có thể thêm `--project tên`, `--since 2026-11-01`, `--until ...`.
2. Hoặc hỏi tự nhiên ("tháng này tốn bao nhiêu, giảm thế nào?"). Skill `cost-report` sẽ tự chạy.
3. Chạy bằng terminal:
   1. macOS/Linux: `PYTHONPATH=<thư mục plugin> python3 -m agent_cost`.
   2. Windows cmd: `set PYTHONUTF8=1&& set PYTHONPATH=<thư mục plugin>&& py -3 -m agent_cost`.
   3. Windows PowerShell: `$env:PYTHONUTF8="1"; $env:PYTHONPATH="<thư mục plugin>"; py -3 -m agent_cost`.
4. Report HTML lưu ở `~/agent-cost-report/`, tên tự đặt theo bộ lọc: `<dự án|all>_<từ>_<đến>.html` (VD `shop_2026-12-01_2026-12-09.html`; không lọc ngày thì là ngày chạy, VD `all_2026-12-09.html`; `--anonymize` thay tên dự án bằng `anon`), kèm file `.json` cùng tên. Chạy lại cùng bộ lọc trong ngày thì ghi đè bản đó; muốn tên khác dùng `--out`. Xem qua trình duyệt: `python3 -m agent_cost.serve` rồi mở `http://127.0.0.1:8765/` (chỉ nghe trên máy mình).
5. Sau bảng và `gợi ý tối ưu`, Claude đọc `report.json` và thêm mục "Nhận định của Claude": tối đa 5 ý, mỗi ý có số và trường json nguồn, không lặp gợi ý của tool. Mục này do Claude viết, không phải số tool tính sẵn.
6. Muốn gửi report cho người khác thì thêm `--anonymize` để ẩn tên dự án, session, subagent, loại agent tự đặt và đường dẫn model local.

## Yêu cầu hệ điều hành

Python 3.10 trở lên, chỉ dùng thư viện chuẩn. Chạy trên macOS, Linux, Windows.

| # | Hệ điều hành | Cấu hình | Cache | Trạng thái kiểm |
|---|---|---|---|---|
| 1 | macOS | `$XDG_CONFIG_HOME` hoặc `~/.config/agent-cost-visualize/config.json` | `$XDG_CACHE_HOME` hoặc `~/.cache/agent-cost-visualize` | chạy thật |
| 2 | Linux | như macOS | như macOS | chạy thật trong docker `python:3.12` |
| 3 | Windows | `%APPDATA%\agent-cost-visualize\config.json` | `%LOCALAPPDATA%\agent-cost-visualize\cache` | chưa kiểm thật; chỉ giả lập đường dẫn và chạy scan bằng `spawn` |

Config cũ ở `~/.config/agent-cost-visualize/config.json` vẫn được đọc trên macOS/Linux. Output luôn UTF-8, không phụ thuộc code page của console (kể cả cp932 tiếng Nhật). `PYTHONUTF8=1` để script Python tự viết đọc `report.json` cũng dùng UTF-8.

## Cấu hình riêng (không bắt buộc)

File cấu hình nằm ở đường dẫn theo hệ điều hành (xem bảng ở mục Yêu cầu hệ điều hành; macOS/Linux là `~/.config/agent-cost-visualize/config.json`). Luật trong file này được ưu tiên trước mặc định.

```json
{
  "workspace_root": "~/workspace",
  "roles": {"rules": [{"pattern": "(?i)^team-dev-(\\d+)", "role": "Dev \\1"}]},
  "dispatch": {"markers": ["dispatch.sh"], "brief_patterns": ["PM giao #\\d+: (.*)"]},
  "billing": {"plan": "usage", "discount": 0.15},
  "model_aliases": {"arn:aws:bedrock:us-east-1:111:application-inference-profile/abc": "us.anthropic.claude-sonnet-4-6"}
}
```

1. `workspace_root`: tên dự án là tên thư mục cấp 1 nằm dưới đường dẫn này. Bỏ trống thì tool lấy tên thư mục gốc git.
2. `roles.rules`: regex khớp tên session để gán vai trò. Mặc định đã nhận PM, Dev N, Worker N, Merge train.
3. `dispatch.markers`: lệnh Bash dùng để gửi việc sang session khác. Mặc định là `tmux send-keys`.
4. `billing.plan`: cách trả tiền, quyết định nhãn ở đầu report.

   | # | Giá trị | Dùng khi | Ý nghĩa số tiền |
   |---|---|---|---|
   | 1 | `api` (mặc định) | trả bằng API key | đúng hóa đơn |
   | 2 | `usage` | Enterprise usage-based, extra usage | đúng hóa đơn (giá API) |
   | 3 | `seat` | Pro/Max, Team/Enterprise theo seat | chỉ để so sánh |
5. `billing.discount`: chiết khấu hợp đồng, từ 0 đến dưới 1 (0.15 = giảm 15%), trừ vào mọi lượt gọi.
6. `model_aliases`: ánh xạ model id lạ (ARN inference profile của Bedrock) sang model id có giá. Giữ prefix vùng (`us.`, `eu.`…) để tính đúng phụ phí 10%.

## Giới hạn

1. Tiền tính theo giá API công khai (`pricing.json`). Gói seat (Pro/Max, Team/Enterprise seat) không trả theo con số này; khai báo `billing` để report ghi rõ.
2. Bedrock/Vertex: model id quy về model gốc, endpoint vùng cộng 10%. Giá thật do AWS/Google đặt, có thể khác.
3. Định dạng transcript là định dạng nội bộ của Claude Code, có thể đổi giữa các phiên bản.
4. Số lần giao việc giữa các session là cận dưới, vì brief gửi qua file thì không nối được.

Phương châm và kiến trúc: xem `CLAUDE.md`.
