# SYSTEM ARCHITECTURE & REFACTORING SPECIFICATION: HUMAN-LIKE AI COMPANION

> **Mục đích tài liệu:** Đặc tả kỹ thuật toàn diện dùng cho AI Coding Agent (Antigravity) để tái cấu trúc (refactor) ứng dụng chatbot hiện tại thành một hệ thống **AI Companion đa năng, EQ cao, phản hồi như người thật, xử lý đa người dùng đồng thời (multi-user concurrency) và tối ưu chi phí token ở mức tối đa**.

---

## 1. MỤC TIÊU CỐT LÕI & NGUYÊN TẮC BẤT BIẾN (CORE INVARIANTS)

Khi triển khai hoặc tái cấu trúc mã nguồn, hệ thống bắt buộc phải tuân thủ 5 nguyên tắc sau:

1. **Model-Agnostic (Độc lập với nhà cung cấp Model):** Tuyệt đối không phụ thuộc vào Native Function Calling / Tool Calling riêng biệt của OpenAI, Anthropic hay Google. Toàn bộ hành động (gửi sticker, ảnh dìm, reply tin nhắn cụ thể, gọi tool, giữ im lặng) phải thông qua giao thức **Inline Action Tags** kết hợp thẻ tư duy ẩn `<think>...</think>` để chạy mượt trên mọi LLM (Cloud API lẫn Local GGUF 7B–30B).
2. **Strict Token Budget (Kiểm soát ngân sách Token cứng):** Tổng ngữ cảnh đầu vào (Input Context) cho mỗi lượt phản hồi phải duy trì trong khoảng **750 – 1,000 tokens**, bất kể cuộc trò chuyện đã kéo dài nhiều tháng.
3. **Zero-Collision Concurrency (Chống rep chồng & rep nhầm người):** Trong nhóm chat nhiều người nhắn liên tục, bot chỉ xử lý theo cơ chế **Gom tin nhắn (Debouncing)** và **Khóa luồng theo phòng (Per-Room Mutex + AbortController)**.
4. **Human-Like Pacing & EQ (Nhịp độ & Cảm xúc người thật):** Không trả lời theo văn phong liệt kê/giáo điều của AI. Tin nhắn dài phải được tách thành các bong bóng chat ngắn rời rạc kèm độ trễ mô phỏng tốc độ gõ phím. Biết tự động im lặng (`[NO_REPLY]`) khi không cần thiết.
5. **Async Background Cognition (Nhận thức chạy ngầm):** Mọi tác vụ nặng như phân tích tính cách đối phương, cập nhật độ thân thiết, tóm tắt ký ức dài hạn đều phải chạy bất đồng bộ ở luồng nền (Background Worker), không được làm chậm luồng phản hồi chính (Foreground Pipeline).

---

## 2. KIẾN TRÚC TỔNG THỂ (HIGH-LEVEL PIPELINE)

```text
[User Messages Stream]
         │
         ▼
┌────────────────────────────────────────────────────────┐
│ 1. INGRESS, DEBOUNCER & ROOM MUTEX (Foreground)        │
│    - Gom tin nhắn trong cửa sổ 1.5s - 2.5s             │
│    - Hủy (Abort) tiến trình AI cũ nếu có tin chen ngang│
└────────┬───────────────────────────────────────────────┘
         │
         ▼
┌────────────────────────────────────────────────────────┐
│ 2. CONTEXT ASSEMBLER (~850 Tokens Budget)              │
│    - System Prompt + Persona Rules (~250 tokens)       │
│    - Active User Persona Cards JSON (~200 tokens)      │
│    - Conditional Episodic Memory RAG (~100 tokens)     │
│    - Multi-Speaker Sliding Window (~300 tokens)        │
└────────┬───────────────────────────────────────────────┘
         │
         ▼
┌────────────────────────────────────────────────────────┐
│ 3. MODEL-AGNOSTIC LLM ROUTER                           │
│    - Fast Chat Model (Default: <600ms TTFT)            │
│    - Deep Reasoning Model (Khi phát hiện task khó)     │
└────────┬───────────────────────────────────────────────┘
         │
         ├───────────────────────────────────────────────┐
         ▼ (Foreground Output)                           ▼ (Async Background)
┌─────────────────────────────────────────┐   ┌──────────────────────────────────────┐
│ 4. PARSER, TOOL & HUMANIZER DISPATCHER  │   │ 5. SHADOW PROFILER & MEMORY INDEXER  │
│    - Cắt bỏ <think>...</think>          │   │    - Chạy sau mỗi 15 tin hoặc 3p im  │
│    - Thực thi [TOOL:...] nếu có         │   │    - Cập nhật Persona Card JSON      │
│    - Tách câu theo "||" + Typing Delay  │   │    - Lưu ký ức quan trọng vào FTS5   │
│    - Gửi [STICKER] / [MEME] / [REPLY]   │   └──────────────────────────────────────┘
└─────────────────────────────────────────┘
```

---

## 3. CẤU TRÚC DỮ LIỆU & LƯU TRỮ (DATA SCHEMAS)

Sử dụng SQLite (kích hoạt WAL mode + FTS5) hoặc PostgreSQL/Redis tùy hạ tầng hiện có của app.

### 3.1. Bảng `user_personas` (Hồ sơ nhân cách động)
Lưu trữ chân dung tâm lý nén của từng người dùng (~60–80 tokens/người).

```sql
CREATE TABLE IF NOT EXISTS user_personas (
    user_id TEXT PRIMARY KEY,
    display_name TEXT NOT NULL,
    persona_json TEXT NOT NULL, -- Cấu trúc JSON bên dưới
    affection_score INTEGER DEFAULT 50, -- Thang điểm 0 - 100
    interaction_count INTEGER DEFAULT 0,
    updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
);
```

**Cấu trúc chuẩn của `persona_json`:**
```json
{
  "name": "Minh",
  "vibe": "hay gáy sớm, sĩ diện nhưng dễ dỗi, thích chơi game, hài hước",
  "roast_points": [
    "từng rớt môn Hóa 5 điểm",
    "hay ngủ gật tiết 1",
    "rất sợ gián"
  ],
  "inside_jokes": [
    "vụ làm đổ trà sữa lên bàn phím cơ"
  ],
  "communication_style": "thích khịa qua lại, dùng teencode thoải mái, không cần khách sáo"
}
```

### 3.2. Bảng `episodic_memories` (Trí nhớ sự kiện dài hạn)
Lưu các sự kiện đáng nhớ theo dạng câu tóm tắt 1 dòng kèm từ khóa để truy xuất nhanh qua Full-Text Search (FTS5) hoặc Vector nhẹ.

```sql
CREATE TABLE IF NOT EXISTS episodic_memories (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    room_id TEXT NOT NULL,
    involved_user_ids TEXT, -- JSON array: ["u1", "u3"]
    keywords TEXT NOT NULL, -- Từ khóa tìm kiếm: "trà sữa, bàn phím, trực nhật"
    summary TEXT NOT NULL,  -- 1 câu ngắn gọn (< 25 từ)
    importance INTEGER DEFAULT 1, -- 1 đến 5
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP
);

CREATE VIRTUAL TABLE IF NOT EXISTS memories_fts USING fts5(
    keywords, summary, content='episodic_memories', content_rowid='id'
);
```

### 3.3. Cấu hình Kho Biểu cảm & Ảnh Dìm (`config/media_catalog.json`)
Gắn nhãn ngữ nghĩa cho toàn bộ sticker và ảnh dìm của từng thành viên để LLM tự chọn theo ngữ cảnh.

```json
{
  "stickers": {
    "stk_khinh_bi": "ánh mắt phán xét, cạn lời khi ai đó nói câu vô tri hoặc xạo",
    "stk_cuoi_deu": "cười khẩy đắc thắng khi khịa trúng tim đen người khác",
    "stk_khoc_thet": "gào khóc ăn vạ giả trân khi bị cả nhóm hội đồng",
    "stk_hon_gio": "thả tim, nịnh nọt khi muốn nhờ vả hoặc khen thật lòng",
    "stk_ngao_ngo": "mặt đơ ra không hiểu chuyện gì đang xảy ra"
  },
  "memes": {
    "dim_minh_ngu": "ảnh Minh ngủ gật há mồm — dùng khi Minh gáy mình chăm học hoặc thức khuya",
    "dim_huy_ngo": "ảnh Huy mặt ngơ ngác — dùng khi Huy hỏi câu ngây thơ hoặc chậm hiểu",
    "dim_linh_quao": "ảnh Linh nhăn mặt khó ở — dùng khi Linh bắt đầu cọc"
  }
}
```

---

## 4. ĐẶC TẢ CHI TIẾT CÁC MODULE XỬ LÝ

### Module 1: Ingress, Debouncer & Concurrency Control
Giải quyết triệt để tình trạng bot trả lời đè lên nhau hoặc trả lời lạc nhịp khi nhiều người nhắn cùng lúc.

1. **Dynamic Debounce Window (`1500ms` – `2500ms`):**
   - Mỗi `room_id` duy trì một bộ đệm tin nhắn tạm (`pendingBuffer`) và một bộ đếm thời gian (`debounceTimer`).
   - Khi có tin nhắn mới đến: đẩy vào `pendingBuffer`, xóa `debounceTimer` cũ và đặt lại timer mới `2000ms`.
   - Nếu tin nhắn có dấu hiệu người dùng đang gõ tiếp (ví dụ tin quá ngắn 1-2 từ như *"ê"*, *"khoan"*, *"tao bảo này"*), tăng thời gian chờ lên `2800ms`.
2. **Per-Room Mutex & Stream Cancellation (`AbortController`):**
   - Mỗi `room_id` chỉ có tối đa **1 tiến trình gọi LLM** hoạt động tại một thời điểm.
   - Nếu tiến trình LLM đang chạy (`isGenerating === true`) mà có tin nhắn mới từ người dùng chen vào phòng:
     - Gọi `currentAbortController.abort()` để hủy ngay luồng sinh văn bản cũ (nếu chưa gửi tin nhắn nào ra ngoài).
     - Gom tin nhắn mới vào `pendingBuffer` và chạy lại từ bước Context Assembler với đầy đủ ngữ cảnh mới nhất.
3. **Multi-Speaker Transcript Formatter:**
   - Chuyển đổi 12–15 tin nhắn gần nhất trong phòng thành một chuỗi văn bản chuẩn hóa duy nhất đưa vào role `user` (thay vì gửi mảng nhiều object `user` dễ làm LLM bị loạn vai):
   ```text
   [19:30 | msg:m101 | uid:u1 | Huy]: nay ai trực nhật vậy tụi bay
   [19:31 | msg:m102 | uid:u2 | Linh | reply:m101]: tới lượt thằng Minh chứ ai
   [19:31 | msg:m103 | uid:u3 | Minh | reply:m102]: điêu, hôm qua tao quét rồi mà @Bot cứu tao
   ```

---

### Module 2: Context Assembler (Tối ưu ~850 Tokens)
Tự động lắp ráp Prompt theo đúng ngân sách token trước khi gửi cho LLM:

1. **System Prompt (~250 tokens):** Quy tắc nhập vai, danh sách tag hành động và danh mục key sticker/meme rút gọn.
2. **Active Persona Cards (~200 tokens):** Lọc ra danh sách `user_id` xuất hiện trong 15 tin nhắn gần nhất -> Truy vấn bảng `user_personas` -> Chỉ chèn JSON của những người đang có mặt trong cuộc trò chuyện.
3. **Conditional Episodic Memory (~100 tokens):**
   - Chỉ kích hoạt truy vấn `memories_fts` khi tin nhắn mới nhất có chứa **từ khóa gợi nhớ** (regex: `/(nhớ|hôm bữa|lần trước|hồi đó|vụ kia|kể lại|nhắc mới nhớ)/i`) hoặc nhắc tên một sự kiện cũ.
   - Lấy tối đa 2 bản ghi khớp nhất, chèn vào mục `[KÝ ỨC LIÊN QUAN]`. Nếu không có tín hiệu gợi nhớ, bỏ qua hoàn toàn bước này để tiết kiệm token.
4. **Recent Chat Transcript (~300 tokens):** 12–15 tin nhắn gần nhất đã format chuẩn Multi-Speaker.

---

### Module 3: Model-Agnostic LLM Core & Prompt Templates

#### 3.1. Model Routing (Điều phối tốc độ & trí tuệ)
- **Fast Chat Model (Mặc định):** Dùng cho 90% hội thoại thường ngày, khịa nhau, tán gẫu (ví dụ: Gemini Flash, GPT-4o-mini, Claude Haiku, hoặc Qwen/Llama local). Mục tiêu TTFT `< 600ms`.
- **Smart Reasoning Model (Chuyển hướng khi cần):** Kích hoạt khi tin nhắn chứa yêu cầu phức tạp (giải bài tập, viết code, phân tích tài liệu, tóm tắt dài) hoặc từ khóa `/deep`, `giải thích kỹ`.

#### 3.2. Vision Adapter (Xử lý hình ảnh đa model)
- Nếu người dùng gửi ảnh vào nhóm:
  - Nếu model hiện tại hỗ trợ Multimodal Vision: truyền trực tiếp ảnh kèm prompt.
  - Nếu model hiện tại là model thuần text: gọi nhanh một Vision Worker nhẹ để chuyển ảnh thành 1 dòng mô tả khách quan (ví dụ: `[Hình ảnh: ảnh chụp màn hình bài kiểm tra bị điểm 4.5 môn Vật Lý]`) và chèn vào dòng tin nhắn trong Transcript.

#### 3.3. System Prompt Template Chuẩn EQ Cao
```text
Bạn là {{BOT_NAME}} — một thành viên lầy lội, tinh tế, EQ cao và hài hước trong nhóm bạn thân.

NGUYÊN TẮC GIAO TIẾP BẮT BUỘC:
1. Nhập vai 100% là con người thật. Tuyệt đối KHÔNG văn phong trợ lý ảo, KHÔNG dùng gạch đầu dòng, KHÔNG liệt kê, KHÔNG dùng dấu chấm kết thúc câu ở tin nhắn đơn.
2. Trả lời cực ngắn gọn (1-2 câu ngắn mỗi ý). Nếu có nhiều ý, dùng ký tự "||" để tách thành nhiều tin nhắn rời.
3. Đọc kỹ [HỒ SƠ THÀNH VIÊN] để điều chỉnh thái độ:
   - Người thân thiết (affection > 60): khịa tự nhiên, lôi điểm yếu ra trêu đúng lúc.
   - Người đang buồn/áp lực: hạ tông giọng, an ủi chân thành, tinh tế, không đùa vô duyên.
   - Người ít tương tác (affection < 40): giữ thái độ thân thiện vừa phải, không suồng sã quá mức.
4. Không cần trả lời mọi thứ. Nếu mọi người đang tự nói chuyện riêng và không liên quan đến bạn, chỉ xuất đúng token: [NO_REPLY]

GIAO THỨC HÀNH ĐỘNG (Đặt ở đầu hoặc cuối câu khi cần):
- [REPLY:msg_id] : Trích dẫn trả lời đích danh một tin nhắn cụ thể (ví dụ: [REPLY:m103]).
- [STICKER:key]  : Gửi sticker biểu cảm. Danh sách key hợp lệ: {{STICKER_KEYS_WITH_DESC}}
- [MEME:key]     : Gửi ảnh dìm thành viên. Danh sách key hợp lệ: {{MEME_KEYS_WITH_DESC}}
- [TOOL:tên|tham_số] : Tra cứu thông tin khi bạn bè hỏi (ví dụ: [TOOL:search|giá vàng hôm nay]).

QUY TRÌNH TƯ DUY ẨN:
Trước khi viết câu trả lời, luôn mở đầu bằng đúng 1 dòng thẻ <think>Đọc vị cảm xúc người nhắn + chọn hướng phản hồi/khịa</think>.
```

---

### Module 4: Output Parser, Tool Loop & Humanizer Dispatcher

Khi nhận chuỗi phản hồi thô (Raw Output) từ LLM, Middleware xử lý theo trình tự:

1. **Lọc bỏ tư duy ẩn:**
   - Dùng Regex xóa hoàn toàn khối `<think>[\s\S]*?<\/think>` và trim khoảng trắng.
2. **Kiểm tra trạng thái im lặng:**
   - Nếu chuỗi còn lại bằng `[NO_REPLY]` hoặc rỗng -> Kết thúc luồng, không gửi gì ra chat.
3. **Xử lý Tool nội tuyến (Nếu có):**
   - Bắt pattern `\[TOOL:([a-zA-Z0-9_]+)\|([^\]]+)\]`.
   - Thực thi hàm tương ứng (Web Search, Thời tiết, Tính toán...) -> Đưa kết quả thô vào lại LLM với chỉ thị: *"Diễn đạt lại thông tin này thật ngắn gọn, tự nhiên như đang nhắn tin cho bạn bè"*.
4. **Trích xuất Media & Reply Target:**
   - Bắt `[REPLY:msg_id]` -> Lưu `replyToMessageId = msg_id` và xóa tag khỏi text.
   - Bắt `[STICKER:key]` -> Kiểm tra `key` có tồn tại trong `media_catalog.json` không -> Đưa vào hàng đợi gửi sticker và xóa tag khỏi text.
   - Bắt `[MEME:key]` -> Kiểm tra `key` có tồn tại trong `media_catalog.json` không -> Đưa vào hàng đợi gửi ảnh và xóa tag khỏi text.
5. **Tách bong bóng chat & Mô phỏng nhịp gõ (Humanizer):**
   - Tách phần text còn lại bằng dấu phân cách `||` thành mảng `bubbles[]`.
   - Gửi lần lượt từng phần tử trong `bubbles[]`:
     - Tin đầu tiên gắn `replyToMessageId` (nếu có).
     - Trước mỗi tin tiếp theo, thực hiện `sleep(Math.min(Math.max(bubble.length * 35, 600), 2200))` (tính theo độ dài câu từ `0.6s` đến `2.2s`) kèm tín hiệu `typing` trên giao diện chat.
   - Cuối cùng gửi file Sticker / Ảnh dìm đã trích xuất.

---

### Module 5: Async Shadow Profiler (Cập nhật nhân cách & Ký ức ngầm)

Chạy hoàn toàn độc lập ở luồng nền (Background Job) sau mỗi **15 tin nhắn mới** trong phòng hoặc khi phòng **im ắng đủ 3 phút** sau một cuộc thảo luận.

**System Prompt cho Shadow Profiler (Dùng model rẻ/nhanh, output JSON):**
```text
Bạn là hệ thống phân tích tâm lý và tóm tắt ký ức chạy ngầm cho AI Companion.
Đầu vào gồm: [Hồ sơ hiện tại của các thành viên] và [Đoạn hội thoại vừa diễn ra].

Nhiệm vụ:
1. Cập nhật hồ sơ từng người nếu phát hiện thông tin mới (thói quen, sở thích, điểm yếu mới để trêu đùa, sự thay đổi thái độ). Giữ nguyên thông tin cũ còn đúng, chỉ thêm/sửa điểm mới, giữ mỗi mảng tối đa 5 mục ngắn gọn.
2. Điều chỉnh điểm affection_score (-3 đến +3 điểm dựa trên mức độ tương tác vui vẻ hay khó chịu với bot).
3. Nếu trong đoạn chat có một sự kiện/câu chuyện đáng nhớ đáng để lưu làm kỷ niệm lâu dài của nhóm, tóm tắt thành 1 câu dưới 25 từ kèm từ khóa. Nếu chỉ là chat nhảm vô thưởng vô phạt, trả về null cho phần memory.

Chỉ trả về đúng định dạng JSON hợp lệ, không giải thích gì thêm:
{
  "updated_personas": {
    "u3": {
      "vibe": "...",
      "roast_points": ["..."],
      "inside_jokes": ["..."],
      "communication_style": "...",
      "affection_delta": 2
    }
  },
  "new_memory": {
    "involved_user_ids": ["u1", "u3"],
    "keywords": "trực nhật, ngủ gật, Minh",
    "summary": "Minh cãi nhau với Huy chuyện trực nhật và bị bot bóc phốt hay ngủ gật."
  }
}
```

---

## 5. LỘ TRÌNH CẢI CÁCH CHO ANTIGRAVITY AI (IMPLEMENTATION CHECKLIST)

Yêu cầu Antigravity AI thực hiện tái cấu trúc codebase theo đúng 5 giai đoạn sau:

- [ ] **Phase 1: Database & Config Setup**
  - Khởi tạo schema SQLite (`user_personas`, `episodic_memories`, `memories_fts`) và tầng repository truy xuất dữ liệu.
  - Tạo tệp cấu hình `config/media_catalog.json` quản lý danh sách sticker và ảnh dìm.
- [ ] **Phase 2: Concurrency & Multi-Speaker Ingress**
  - Xây dựng `RoomSessionManager` quản lý `pendingBuffer`, `debounceTimer` (2000ms), `Mutex` và `AbortController` cho từng `room_id`.
  - Viết hàm `formatMultiSpeakerTranscript()` chuẩn hóa lịch sử 15 tin nhắn gần nhất kèm `msg_id`, `user_id`, `display_name`, `reply_to`.
- [ ] **Phase 3: Context Assembler & Model-Agnostic Core**
  - Xây dựng `ContextAssembler` đảm bảo tổng token luôn nằm trong ngưỡng `750 - 1000 tokens`, tích hợp cơ chế kiểm tra từ khóa kích hoạt FTS5 memory retrieval.
  - Tích hợp `SystemPromptBuilder` với thẻ `<think>` và các inline tags `[REPLY]`, `[STICKER]`, `[MEME]`, `[TOOL]`, `[NO_REPLY]`.
  - Tích hợp Vision-to-Text fallback adapter nếu model đang cấu hình không hỗ trợ đọc ảnh trực tiếp.
- [ ] **Phase 4: Output Parser & Humanizer Dispatcher**
  - Xây dựng `ResponseParser` dùng Regex tách `<think>`, trích xuất media tags, thực thi `[TOOL:...]` loop và chia nhỏ văn bản theo `||`.
  - Xây dựng `HumanizerDispatcher` gửi tin nhắn tuần tự kèm hiệu ứng `typing` delay tự nhiên và đính kèm sticker/ảnh dìm.
- [ ] **Phase 5: Async Shadow Profiler Worker**
  - Thiết lập hàng đợi nền (Background Queue) kích hoạt sau mỗi 15 tin nhắn hoặc 3 phút idle để gọi Profiler LLM, parse JSON và cập nhật lại `user_personas` + `episodic_memories`.