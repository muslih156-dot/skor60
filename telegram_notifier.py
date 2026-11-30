import os
import requests


def send_telegram_message(message: str, parse_mode: str = "HTML") -> bool:
    """
    Mengirim pesan teks ke Telegram menggunakan Bot API.
    Default menggunakan parse_mode="HTML" agar karakter '_' atau '*' pada nama tim
    tidak memicu HTTP 400 Bad Request.
    """
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    chat_id = os.environ.get("TELEGRAM_CHAT_ID")

    if not token or not chat_id:
        print("⚠️ Telegram Token atau Chat ID belum dikonfigurasi.")
        return False

    url = f"https://api.telegram.org/bot{token}/sendMessage"
    payload = {
        "chat_id": chat_id,
        "text": message,
        "parse_mode": parse_mode,
    }

    try:
        response = requests.post(url, json=payload, timeout=10)
        if response.status_code == 200:
            print("✅ Pesan Telegram berhasil dikirim.")
            return True
        else:
            print(f"❌ Gagal mengirim pesan Telegram: {response.text}")
            return False
    except Exception as e:
        print(f"❌ Error koneksi ke Telegram API: {e}")
        return False
