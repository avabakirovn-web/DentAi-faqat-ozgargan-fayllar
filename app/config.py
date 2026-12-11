import logging
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

# Ensure logs/clinic.log directory and file handler exist
LOG_DIR = Path(__file__).resolve().parent.parent / "logs"
LOG_DIR.mkdir(parents=True, exist_ok=True)
LOG_FILE = LOG_DIR / "clinic.log"

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    handlers=[
        logging.FileHandler(LOG_FILE, encoding="utf-8"),
        logging.StreamHandler(),
    ],
)
logger = logging.getLogger("dentai_enterprise_v3")

TASHKENT_TZ = timezone(timedelta(hours=5))


def get_tashkent_now() -> datetime:
    """Returns the current local datetime in Asia/Tashkent (UTC+5)."""
    return datetime.now(TASHKENT_TZ)


def get_tashkent_iso() -> str:
    """Returns formatted Asia/Tashkent timestamp e.g. '2026-11-09 19:35'."""
    return get_tashkent_now().strftime("%Y-%m-%d %H:%M")


class Config:
    GEMINI_API_KEY: str = os.getenv("GEMINI_API_KEY", "")
    # 1-bot: Faqat bemorlar uchun mijoz boti
    TELEGRAM_BOT_TOKEN: str = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    # 2-bot: Faqat klinika egalari va shifokorlar uchun alohida B2B boshqaruv boti
    TELEGRAM_ADMIN_BOT_TOKEN: str = (
        os.getenv("TELEGRAM_ADMIN_BOT_TOKEN")
        or os.getenv("ADMIN_BOT_TOKEN")
        or ""
    ).strip()
    ADMIN_BOT_TOKEN: str = TELEGRAM_ADMIN_BOT_TOKEN
    ADMIN_TELEGRAM_ID: str = (
        os.getenv("ADMIN_TELEGRAM_ID")
        or os.getenv("ADMIN_CHAT_ID")
        or ""
    ).strip()
    ADMIN_CHAT_ID: str = ADMIN_TELEGRAM_ID
    # Administratorning shaxsiy Telegram akkaunti (yangi bot yaratilmaydi — mijoz bevosita yozishi yoki AI adminga yuborishi uchun)
    ADMIN_TELEGRAM_USERNAME: str = os.getenv("ADMIN_TELEGRAM_USERNAME", "@orzu_admin").strip()
    WEBAPP_URL: str = (
        os.getenv("WEBAPP_URL")
        or os.getenv("RENDER_EXTERNAL_URL")
        or os.getenv("APP_URL")
        or "https://ais-pre-4mfpuvaupyl4eyn4mmbhz7-70554884992.europe-west2.run.app"
    ).rstrip("/")
    DATABASE_PATH: str = os.getenv("DATABASE_PATH", "dentai.db")
    AMOCRM_WEBHOOK_URL: str = os.getenv("AMOCRM_WEBHOOK_URL", "")
    GOOGLE_SHEETS_WEBHOOK_URL: str = os.getenv("GOOGLE_SHEETS_WEBHOOK_URL", "")
    TIMEZONE: str = "Asia/Tashkent"

    # Uzbekistan SMS Aggregator (Eskiz.uz / PlayMobile)
    ESKIZ_EMAIL: str = os.getenv("ESKIZ_EMAIL", "").strip()
    ESKIZ_PASSWORD: str = os.getenv("ESKIZ_PASSWORD", "").strip()
    ESKIZ_FROM: str = os.getenv("ESKIZ_FROM", "4546").strip()
    PLAYMOBILE_LOGIN: str = os.getenv("PLAYMOBILE_LOGIN", "").strip()
    PLAYMOBILE_PASSWORD: str = os.getenv("PLAYMOBILE_PASSWORD", "").strip()
    VERIFY_TOKEN: str = os.getenv("VERIFY_TOKEN", "dentai_verify_token")
    CLINIC_LATITUDE: float = float(os.getenv("CLINIC_LATITUDE", "41.3385"))
    CLINIC_LONGITUDE: float = float(os.getenv("CLINIC_LONGITUDE", "69.2845"))
    CLINIC_GOOGLE_MAPS_URL: str = os.getenv(
        "CLINIC_GOOGLE_MAPS_URL",
        "https://maps.google.com/?q=41.3385,69.2845",
    )
    CLINIC_YANDEX_MAPS_URL: str = os.getenv(
        "CLINIC_YANDEX_MAPS_URL",
        "https://yandex.uz/maps/?pt=69.2845,41.3385&z=17&l=map",
    )
    CLINIC_REVIEW_URL: str = os.getenv(
        "CLINIC_REVIEW_URL",
        "https://maps.google.com/?q=Orzu+Stom+Clinic+Tashkent",
    )
    PORT: int = int(os.getenv("PORT", "10000"))


config = Config()
