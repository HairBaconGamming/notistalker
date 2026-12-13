# Notistalker

Ứng dụng desktop giúp lưu trữ tin nhắn và tệp phương tiện Zalo trên máy cá nhân, quản lý hội thoại, tìm kiếm dữ liệu và mở rộng trải nghiệm bằng AI.

![Phiên bản](https://img.shields.io/badge/phi%C3%AAn_b%E1%BA%A3n-0.1.0-blue)
![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)
![Node.js](https://img.shields.io/badge/Node.js-22.5%2B-339933?logo=nodedotjs&logoColor=white)
![Nền tảng chính](https://img.shields.io/badge/n%E1%BB%81n_t%E1%BA%A3ng_ch%C3%ADnh-Windows-0078D4?logo=windows)

> **Lưu ý:** Notistalker sử dụng tích hợp Zalo không chính thức thông qua `zca-js`. Dự án không thuộc về, không được Zalo hoặc VNG tài trợ và xác nhận. Hãy chỉ sử dụng với tài khoản và dữ liệu mà bạn được phép quản lý.

## Tính năng chính

### Quản lý hội thoại Zalo

- Đăng nhập bằng mã QR và khôi phục phiên trên máy cục bộ.
- Tự động kết nối lại và lưu tin nhắn, ảnh, video, âm thanh, tệp và sticker.
- Gửi và chuyển tiếp tin nhắn; thả cảm xúc, thu hồi hoặc xóa tin nhắn.
- Quản lý trạng thái đã đọc, ghim, tắt thông báo, lưu trữ và nhãn hội thoại.
- Xem thành viên nhóm và bảng tin nhóm.
- Tìm kiếm hội thoại, tin nhắn và nội dung đã trích xuất từ tệp phương tiện.
- Xuất hội thoại ở định dạng JSON, CSV hoặc TXT.

### Trợ lý AI

- Hỗ trợ Google Gemini, DeepSeek, Z.AI, Groq, OpenAI, OpenRouter, Ollama và endpoint tương thích OpenAI.
- Trả lời theo ngữ cảnh hội thoại với lệnh mặc định `/hỏi` hoặc `/ask`.
- Cấu hình nhân cách, phạm vi hoạt động, mô hình dự phòng và giới hạn ngữ cảnh.
- Lưu ký ức dài hạn, hồ sơ thành viên và thông tin có nguồn tham chiếu.
- Tìm kiếm trong lịch sử hội thoại, bảng tin và dữ liệu đã được AI xử lý.
- Hỗ trợ tìm kiếm Google, phản hồi bằng sticker và phân tích nội dung phương tiện.
- Cho phép dùng Ollama hoặc endpoint cục bộ khi không muốn gửi ngữ cảnh tới dịch vụ AI đám mây.

### Phương tiện và tiện ích

- Tự động tải và quản lý vòng đời tệp phương tiện theo cài đặt.
- Trích xuất nội dung tài liệu, OCR và nhận diện khuôn mặt qua các gói mở rộng.
- Truy cập dữ liệu từ trình duyệt điện thoại hoặc ứng dụng Android qua ghép thiết bị bằng QR.
- Tạo sticker động Zalo từ video bằng Sticker Studio đi kèm.

## Kiến trúc

```mermaid
flowchart LR
    Zalo[Zalo] <--> Sidecar[Node.js Sidecar]
    Sidecar <-- WebSocket cục bộ + AES-GCM --> Desktop[Ứng dụng PySide6]
    Desktop --> Storage[(SQLite + Media cục bộ)]
    Desktop --> AI[Dịch vụ AI hoặc Ollama]
    Desktop --> Remote[Remote Access Service]
    Remote --> Browser[Trình duyệt điện thoại]
    Remote --> Android[Ứng dụng Android]
    Cloudflare[Cloudflare Tunnel] -. tùy chọn .-> Remote
```

| Thành phần | Vai trò |
| --- | --- |
| `src/notistalker/` | Ứng dụng desktop Python/PySide6, lưu trữ, AI và giao diện người dùng |
| `sidecar/` | Tiến trình Node.js kết nối Zalo và giao tiếp với desktop qua IPC đã mã hóa |
| `android/` | Ứng dụng Android dùng Kotlin và Jetpack Compose |
| `src/notistalker/mobile/` | Giao diện web di động được desktop phục vụ cục bộ |
| `sticker-maker/` | Công cụ web cục bộ để tạo sticker động Zalo |
| `tests/`, `sidecar/test/` | Kiểm thử Python và Node.js |

Desktop tự khởi động và quản lý sidecar. Bạn không cần chạy `npm start` trong `sidecar/` khi dùng ứng dụng thông thường.

## Yêu cầu hệ thống

| Thành phần | Yêu cầu |
| --- | --- |
| Hệ điều hành | Windows là nền tảng chính của desktop và bản đóng gói |
| Python | 3.11 trở lên |
| Node.js | 22.5 trở lên cho sidecar |
| Git | Để tải mã nguồn và cập nhật dự án |
| Cloudflared | Tùy chọn; cần khi mở truy cập điện thoại qua Cloudflare Tunnel |
| Android | JDK 17 và Android SDK 35 khi xây dựng ứng dụng Android |
| Sticker Studio | Node.js 20 trở lên; Python và pip nếu cần cài FFmpeg tự động |

## Cài đặt nhanh

Các lệnh dưới đây dành cho PowerShell trên Windows.

```powershell
git clone https://github.com/HairBaconGamming/notistalker.git
Set-Location notistalker

py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -e .

npm --prefix sidecar ci
```

Nếu PowerShell chặn kích hoạt môi trường ảo, bạn có thể gọi trực tiếp Python trong `.venv` mà không thay đổi chính sách hệ thống:

```powershell
.\.venv\Scripts\python.exe run.py
```

### Gói mở rộng tùy chọn

Cài các tính năng đọc tài liệu, OCR và nhận diện khuôn mặt khi cần:

```powershell
python -m pip install -e ".[documents,ocr,faces]"
```

Các gói này có dung lượng lớn và có thể cần thêm thời gian khi cài đặt.

## Khởi chạy và đăng nhập

Từ thư mục gốc của dự án:

```powershell
python run.py
```

Bạn cũng có thể chạy ứng dụng đã cài bằng:

```powershell
notistalker
```

Trong lần chạy đầu tiên:

1. Chọn chức năng thêm hoặc kết nối tài khoản Zalo.
2. Tạo mã QR trong Notistalker.
3. Quét mã bằng ứng dụng Zalo trên điện thoại và xác nhận đăng nhập.
4. Giữ desktop và sidecar hoạt động để tiếp tục thu tin nhắn.
5. Chọn một hội thoại để xem dữ liệu, tìm kiếm hoặc cấu hình AI riêng.

Phiên đăng nhập và dữ liệu ứng dụng được lưu trên máy. Không chia sẻ mã QR, tệp phiên hoặc khóa trong thư mục dữ liệu.

## Cấu hình AI

1. Mở **Trợ lý AI** trong thanh điều hướng.
2. Chọn nhà cung cấp và mô hình.
3. Nhập API key nếu nhà cung cấp yêu cầu. Ollama và một số endpoint cục bộ không cần khóa.
4. Lưu cấu hình và bật AI toàn cục.
5. Bật AI cho từng hội thoại cần sử dụng.
6. Gửi tin nhắn bắt đầu bằng `/hỏi` hoặc `/ask`, hoặc dùng cú pháp tùy chỉnh đã cấu hình.

Khi dùng dịch vụ AI đám mây, nội dung được đưa vào yêu cầu có thể rồi khỏi máy và được xử lý bởi nhà cung cấp đó. Hãy kiểm tra chính sách dữ liệu của nhà cung cấp trước khi bật tính năng.

## Truy cập từ điện thoại

Notistalker cung cấp giao diện web di động và ứng dụng Android. Dịch vụ truy cập chỉ lắng nghe trên `127.0.0.1`; Cloudflare Tunnel là thành phần tùy chọn để tạo liên kết HTTPS từ bên ngoài.

1. Cài `cloudflared`, đưa lệnh này vào `PATH` hoặc đặt biến `NOTISTALKER_CLOUDFLARED`.
2. Mở phần truy cập điện thoại trong Notistalker.
3. Bật liên kết Cloudflare và đợi ứng dụng xác minh kết nối.
4. Quét QR ghép thiết bị bằng điện thoại.
5. Thu hồi thiết bị cũ trong desktop khi không còn sử dụng.

Không chia sẻ QR ghép thiết bị. QR này khác với QR đăng nhập Zalo.

### Xây dựng ứng dụng Android

Ứng dụng hỗ trợ Android 8.0/API 26 trở lên.

```powershell
Set-Location android
.\gradlew.bat assembleDebug
```

APK debug được tạo tại `android/app/build/outputs/apk/debug/app-debug.apk`.

## Sticker Studio

Sticker Studio là một ứng dụng web cục bộ độc lập để cắt video, tạo WebP động, lưu dự án và gửi sticker theo lệnh tùy chỉnh.

```powershell
Set-Location sticker-maker\zalo-sticker-animated-studio
npm run setup
npm start
```

Mở `http://127.0.0.1:4317` sau khi khởi động. Không mở dịch vụ này ra Internet công cộng.

Xem [tài liệu Sticker Studio](sticker-maker/zalo-sticker-animated-studio/README.md) để biết hướng dẫn đầy đủ.

## Dữ liệu cục bộ

Theo mặc định, dữ liệu được lưu tại:

```text
%LOCALAPPDATA%\Notistalker
```

Nếu không có biến `LOCALAPPDATA`, ứng dụng dùng `~/.local/share/Notistalker`. Bạn có thể đổi vị trí bằng `NOTISTALKER_DATA_DIR`.

| Đường dẫn | Nội dung |
| --- | --- |
| `archive/notistalker.sqlite3` | Cơ sở dữ liệu hội thoại và tin nhắn |
| `media/` | Ảnh, video, tệp, sticker, avatar và dữ liệu khuôn mặt |
| `sessions/` | Phiên đăng nhập, khóa và trạng thái thiết bị truy cập |
| `spool/` | Hàng đợi sự kiện được mã hóa |
| `logs/notistalker.log` | Nhật ký chạy ứng dụng |
| `settings.json` | Cấu hình cục bộ |

Kênh IPC giữa desktop và sidecar dùng AES-GCM. Phiên và hàng đợi cũng được mã hóa. Điều này không có nghĩa toàn bộ cơ sở dữ liệu và tệp phương tiện đều được mã hóa trên đĩa. Hãy bảo vệ thư mục dữ liệu và bản sao lưu như dữ liệu cá nhân.

## Biến môi trường

| Biến | Công dụng |
| --- | --- |
| `NOTISTALKER_DATA_DIR` | Thay đổi thư mục dữ liệu của desktop |
| `NOTISTALKER_SIDECAR_DIR` | Chỉ định thư mục sidecar tùy chỉnh |
| `NOTISTALKER_NODE` | Chỉ định tệp thực thi Node.js |
| `NOTISTALKER_CLOUDFLARED` | Chỉ định tệp thực thi Cloudflared |
| `NOTISTALKER_LIVE_TEST=1` | Cho phép kiểm thử QR Zalo thật; không bật trong CI thông thường |

Sticker Studio có các biến riêng: `PORT`, `FFMPEG_PATH` và `DATA_DIR`.

## Phát triển và kiểm thử

Cài công cụ phát triển Python:

```powershell
python -m pip install -e ".[dev]"
```

Chạy kiểm thử theo từng thành phần:

```powershell
# Desktop Python
pytest

# Sidecar Node.js
npm --prefix sidecar test

# Android
Set-Location android
.\gradlew.bat test
Set-Location ..

# Sticker Studio
Set-Location sticker-maker\zalo-sticker-animated-studio
npm run setup
npm test
Set-Location ..\..
```

Kiểm thử tự động không thay thế kiểm tra đăng nhập và gửi tin nhắn trên tài khoản Zalo thật. Không dùng tài khoản chính cho kiểm thử trực tiếp nếu bạn chưa đánh giá rủi ro.

## Xử lý sự cố

- **Không tìm thấy Node.js:** cài Node.js 22.5 trở lên, mở lại terminal hoặc đặt `NOTISTALKER_NODE`.
- **Sidecar không khởi động:** chạy `npm --prefix sidecar ci`, sau đó kiểm tra `logs/notistalker.log`.
- **QR Zalo hết hạn:** tạo QR mới và xác nhận ngay trên điện thoại. Không đăng QR lên issue.
- **Mất kết nối Zalo:** kiểm tra mạng và các công cụ đăng nhập Zalo khác đang chạy cùng tài khoản.
- **Điện thoại không mở được liên kết:** kiểm tra Cloudflared, tường lửa và trạng thái xác minh tunnel trong desktop.
- **Thiếu OCR hoặc đọc tài liệu:** cài các gói mở rộng tương ứng rồi khởi động lại ứng dụng.
- **Ứng dụng báo đang chạy ở phiên khác:** đóng tiến trình Notistalker hiện có trước khi mở lại.

Khi báo lỗi, hãy cung cấp phiên bản, hệ điều hành và phần nhật ký liên quan. Xóa token, cookie, đường dẫn riêng tư và nội dung hội thoại trước khi chia sẻ.

## Đóng góp

1. Tạo nhánh riêng cho thay đổi.
2. Giữ phạm vi thay đổi nhỏ và rõ ràng.
3. Chạy kiểm thử của thành phần bạn sửa.
4. Không commit API key, QR, phiên Zalo, cơ sở dữ liệu, nhật ký hoặc dữ liệu cá nhân.
5. Mô tả cách kiểm tra và các giới hạn còn lại trong pull request.

## Giấy phép và ghi công

Thư mục gốc hiện chưa có tệp `LICENSE` cho toàn bộ dự án. Không mặc định rằng mã nguồn được phép phát hành lại hoặc sử dụng thương mại.

Phần **Zalo Sticker Animated Studio** có giấy phép và quy tắc ghi công riêng. Xem [LICENSE](sticker-maker/zalo-sticker-animated-studio/LICENSE), [NOTICE](sticker-maker/zalo-sticker-animated-studio/NOTICE) và [THIRD_PARTY_NOTICES](sticker-maker/zalo-sticker-animated-studio/THIRD_PARTY_NOTICES.md). Giấy phép này không tự động áp dụng cho toàn bộ Notistalker.

Tích hợp Zalo dựa trên `zca-js`. Zalo và VNG giữ quyền đối với tên và sản phẩm của họ. Người dùng chịu trách nhiệm tuân thủ điều khoản dịch vụ, quyền riêng tư và quy định hiện hành khi sử dụng dự án.
