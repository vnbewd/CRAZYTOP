-- tools/log_schema.sql — schema TURN LOG v2 (CRAZYTOP)
--
-- Cùng nội dung với DDL nhúng trong core/turnlog.py. File này để:
--   1. Soi / review schema mà không cần đọc code Python.
--   2. Tự tạo DB bằng tay:   sqlite3 data/turnlog.sqlite3 < tools/log_schema.sql
--   3. So sánh khi nâng cấp:  sqlite3 data/turnlog.sqlite3 ".schema turns"
--
-- KHÔNG đụng data/bot.sqlite3 (hội thoại của bot vẫn ở đó, nguyên vẹn).

CREATE TABLE IF NOT EXISTS turns (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,

    -- định danh
    turn_id       TEXT NOT NULL UNIQUE,       -- uuid4: gắn nhãn, xoá, trích dẫn 1 lượt
    ts            REAL NOT NULL,              -- epoch
    ts_iso        TEXT NOT NULL,              -- giờ máy chủ, đọc bằng mắt
    schema        TEXT NOT NULL,              -- "ct-turn/2"
    session_id    TEXT NOT NULL DEFAULT '',   -- phiên: <chat_hash>:<yyyymmdd>
    chat_hash     TEXT NOT NULL DEFAULT '',   -- sha256(salt+user_id)[:16], KHÔNG lưu id thật
    role_src      TEXT NOT NULL DEFAULT 'api',-- api | telegram | group | cli

    -- phân loại
    lang          TEXT NOT NULL DEFAULT '',   -- vi | en | zh
    task          TEXT NOT NULL DEFAULT '',   -- video_script | caption_social | ...
    route         TEXT NOT NULL DEFAULT '',   -- local | cloud:<provider> | skill:<name>
    provider      TEXT NOT NULL DEFAULT '',
    model         TEXT NOT NULL DEFAULT '',
    model_fp      TEXT NOT NULL DEFAULT '',   -- provider:model (để train router)
    skills        TEXT NOT NULL DEFAULT '[]', -- json array tên skill đã chọn

    -- template / prompt
    ring0_sha     TEXT NOT NULL DEFAULT '',   -- vân tay Ring 0 lúc sinh mẫu
    ring0_len     INTEGER NOT NULL DEFAULT 0,
    prompt_sha    TEXT NOT NULL DEFAULT '',   -- vân tay prompt ghép đầy đủ
    prompt_text   TEXT NOT NULL DEFAULT '',   -- đã che PII, cắt 8000 ký tự
    answer_text   TEXT NOT NULL DEFAULT '',   -- đã che PII, cắt 12000 ký tự
    prompt_chars  INTEGER NOT NULL DEFAULT 0,
    answer_chars  INTEGER NOT NULL DEFAULT 0,
    answer_words  INTEGER NOT NULL DEFAULT 0,
    tok_prompt    INTEGER NOT NULL DEFAULT 0, -- ước lượng, để tính chi phí
    tok_answer    INTEGER NOT NULL DEFAULT 0,

    -- hiệu năng / tool
    ttft_ms       REAL,
    total_ms      REAL,
    tools         TEXT NOT NULL DEFAULT '[]', -- json: [{name, ok, ms, err}]
    tool_ok       INTEGER NOT NULL DEFAULT 0,
    tool_err      INTEGER NOT NULL DEFAULT 0,

    -- chất lượng
    quality       REAL NOT NULL DEFAULT 0,    -- điểm thô 0..1, export mới phán quyết
    q_reasons     TEXT NOT NULL DEFAULT '[]',
    simhash       TEXT NOT NULL DEFAULT '',   -- hex 16 ký tự (không dùng số âm)
    pii_masked    INTEGER NOT NULL DEFAULT 0, -- số chỗ đã che
    text_stored   INTEGER NOT NULL DEFAULT 1, -- 0 = chỉ lưu hash/độ dài

    -- tín hiệu từ lượt sau + nhãn offline
    signals       TEXT NOT NULL DEFAULT '{}', -- {reask, corrected, thanked, confused, thumbs, edited...}
    label         TEXT NOT NULL DEFAULT '',
    label_score   REAL,
    label_source  TEXT NOT NULL DEFAULT '',   -- human | auto-strong | eval
    label_model   TEXT NOT NULL DEFAULT '',
    labeled_at    TEXT NOT NULL DEFAULT '',

    -- vòng đời dataset
    split         TEXT NOT NULL DEFAULT 'none',  -- none | train | val | holdout
    status        TEXT NOT NULL DEFAULT 'open',  -- open | closed | dropped
    drop_reason   TEXT NOT NULL DEFAULT '',
    export_batch  TEXT NOT NULL DEFAULT '',      -- tên lô xuất (vd 2026-12-20T15-30)
    exported_at   TEXT NOT NULL DEFAULT '',
    meta          TEXT NOT NULL DEFAULT '{}'
);

CREATE INDEX IF NOT EXISTS idx_turn_ts      ON turns(ts);
CREATE INDEX IF NOT EXISTS idx_turn_session ON turns(session_id, ts);
CREATE INDEX IF NOT EXISTS idx_turn_chat    ON turns(chat_hash, ts);
CREATE INDEX IF NOT EXISTS idx_turn_status  ON turns(status, ts);
CREATE INDEX IF NOT EXISTS idx_turn_task    ON turns(task);
CREATE INDEX IF NOT EXISTS idx_turn_lang    ON turns(lang);
CREATE INDEX IF NOT EXISTS idx_turn_batch   ON turns(export_batch);
CREATE INDEX IF NOT EXISTS idx_turn_hash    ON turns(simhash);

-- Vài truy vấn hay dùng (để tham khảo, không chạy khi tạo bảng):
--   Lượt tệ do người dùng sửa lại:
--     SELECT turn_id, task, substr(prompt_text,1,60) FROM turns
--      WHERE signals LIKE '%"corrected":true%' ORDER BY ts DESC LIMIT 20;
--   Mẫu sạch để distill (chưa xuất, chất lượng cao):
--     SELECT * FROM turns WHERE status='closed' AND export_batch=''
--       AND quality >= 0.7 AND signals NOT LIKE '%"reask":true%';
--   Đếm theo mảng việc:
--     SELECT task, lang, COUNT(*) FROM turns WHERE status='closed' GROUP BY task, lang;
