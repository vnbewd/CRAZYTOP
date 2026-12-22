# -*- coding: utf-8 -*-
"""Entry point bot Telegram (pyTelegramBotAPI / telebot).

Chạy:
    cd /opt/crazytop
    . .venv/bin/activate
    python3 -m bot.main

Cần: .env có BOT_TOKEN, AI_URL (server FastAPI), và server đã chạy với Ollama.
"""
from __future__ import annotations

import logging
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def load_env(path: Path) -> None:
    """Đọc .env không cần python-dotenv. Không ghi đè biến đã có trong môi trường."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k, v = k.strip(), v.strip().strip('"').strip("'")
        if k and k not in os.environ:
            os.environ[k] = v


load_env(ROOT / ".env")

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO"),
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
log = logging.getLogger("crazytop.bot")

from telebot import TeleBot                      # noqa: E402
from telebot.apihelper import ApiTelegramException  # noqa: E402

from bot import ai, config, handlers, repo       # noqa: E402
from bot.i18n import startup_check               # noqa: E402


def main() -> None:
    if not config.BOT_TOKEN:
        log.error("Thiếu BOT_TOKEN trong .env — không chạy được.")
        sys.exit(1)

    startup_check()
    repo.con()
    log.info("DB: %s", config.DB_PATH)

    h = ai.health()
    if h.get("ok"):
        log.info("Bộ não OK — models: %s", ", ".join(h.get("models", [])[:6]))
    else:
        log.warning("Bộ não chưa sẵn sàng (%s). Bot vẫn chạy, sẽ báo lỗi khi gọi.", h.get("error"))

    bot = TeleBot(config.BOT_TOKEN, threaded=True, num_threads=4)
    handlers.register(bot)

    # Vòng gửi nền: não xếp tin vào outbox (hẹn giờ / sự kiện), bot nhặt và gửi.
    # Chạy song song với polling nên bot trả lời người dùng không bị chặn.
    from . import outbox

    outbox.start(bot)

    from telebot.types import BotCommand

    try:
        bot.set_my_commands(
            [
                BotCommand("start", "Bắt đầu / mở menu"),
                BotCommand("menu", "Mở menu chính"),
                BotCommand("help", "Ta làm được gì"),
                BotCommand("lang", "Đổi ngôn ngữ"),
                BotCommand("cancel", "Huỷ thao tác đang chờ"),
                BotCommand("teach", "Dạy bot thông tin một người"),
                BotCommand("who", "Tra hồ sơ đã dạy"),
                BotCommand("policy", "Chính sách dữ liệu (chủ bot)"),
                BotCommand("txt", "Xuất nội dung ra file .txt"),
                BotCommand("nhac", "Đặt nhắc việc (nhac 20h30 hop)"),
                BotCommand("hen", "Xem việc đang hẹn giờ"),
                BotCommand("huyhen", "Huỷ việc hẹn giờ"),
                BotCommand("mailhub", "MailHub — trạng thái & lệnh"),
                BotCommand("gmail", "Mở Gmail trong profile"),
                BotCommand("inbox", "Xem hộp thư Gmail"),
                BotCommand("fb", "Facebook autolike / auto kết bạn"),
            ]
        )
    except ApiTelegramException as e:
        log.warning("set_my_commands lỗi: %s", e)

    log.info("Bot @%s đã sẵn sàng.", bot.get_me().username)

    while True:
        try:
            bot.infinity_polling(
                timeout=60, long_polling_timeout=60, skip_pending=True,
                allowed_updates=["message", "callback_query"],
            )
        except KeyboardInterrupt:
            log.info("Dừng theo yêu cầu.")
            break
        except Exception as e:  # noqa: BLE001 — mạng rớt thì chờ rồi poll lại
            log.error("Polling lỗi: %s — thử lại sau 5s", e)
            import time

            time.sleep(5)


if __name__ == "__main__":
    main()
