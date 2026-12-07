"""Path dan konstanta bersama. Semua nilai datang dari env yang di-set Electron."""
import os
from pathlib import Path

EXE = ".exe" if os.name == "nt" else ""
ENGINE = Path(os.environ.get("KLIPKU_ENGINE", Path(__file__).resolve().parent.parent))
DATA = Path(os.environ.get("KLIPKU_DATA", Path.home() / ".klipku"))
DEFAULT_OUTPUT = Path(os.environ.get(
    "KLIPKU_OUTPUT",
    r"E:\!!!Clipper\CRAZY UPLOAD" if os.name == "nt" else Path.home() / "Videos" / "Crazy Upload"))
TOKEN = os.environ.get("KLIPKU_TOKEN", "")
WEB = os.environ.get("KLIPKU_WEB") == "1"

BIN = ENGINE / "bin"
FFMPEG = BIN / f"ffmpeg{EXE}"
FFPROBE = BIN / f"ffprobe{EXE}"
DENO = BIN / f"deno{EXE}"
YUNET = ENGINE / "models" / "face_detection_yunet_2023mar.onnx"
FONTS = ENGINE / "fonts"
CUSTOM_FONTS = DATA / "custom_fonts"   # font .ttf/.otf buatan user (Font Manager)
DB_PATH = DATA / "klipku.db"
COOKIES_FILE = DATA / "cookies.txt"
SCHEMA = Path(__file__).resolve().parent / "schema.sql"

NO_WINDOW = 0x08000000 if os.name == "nt" else 0  # CREATE_NO_WINDOW

# yt-dlp mencari deno & ffmpeg di PATH: taruh folder bin app paling depan.
os.environ["PATH"] = str(BIN) + os.pathsep + os.environ.get("PATH", "")

# Provider AI: semuanya punya endpoint kompatibel OpenAI (chat completions).
PROVIDERS = {
    "groq": {
        "label": "Groq",
        "base": "https://api.groq.com/openai/v1",
        "models": ["openai/gpt-oss-120b", "llama-3.3-70b-versatile", "openai/gpt-oss-20b"],
        "key_url": "https://console.groq.com/keys",
    },
    "gemini": {
        "label": "Gemini",
        "base": "https://generativelanguage.googleapis.com/v1beta/openai",
        "models": ["gemini-3.5-flash-lite"],
        "key_url": "https://aistudio.google.com/apikey",
    },
    "openrouter": {
        "label": "OpenRouter",
        "base": "https://openrouter.ai/api/v1",
        "models": ["openrouter/free"],
        "key_url": "https://openrouter.ai/keys",
    },
}
GROQ_STT_MODEL = "whisper-large-v3"
API_USER_AGENT = "CrazyUpload/2.2 (Custom Edition)"


def api_headers(provider: str, key: str) -> dict[str, str]:
    """Header standar untuk API AI (hindari blokir Cloudflare 1010 pada default python-httpx)."""
    h = {
        "Authorization": f"Bearer {key}",
        "User-Agent": API_USER_AGENT,
        "Accept": "application/json",
    }
    if provider == "openrouter":
        h["X-Title"] = "Crazy Upload"
    return h


def explain_auth_error(label: str, status_code: int, text: str = "") -> str:
    """Pesan error ramah untuk HTTP 401/403 (termasuk blokir Cloudflare/VPN/wilayah)."""
    low = (text or "").lower()
    if status_code == 401:
        return f"API key {label} salah atau kedaluwarsa (HTTP 401). Cek ulang key di Pengaturan."
    if status_code == 403:
        if any(k in low for k in ("1010", "cloudflare", "<html", "<!doctype", "access denied", "blocked", "country", "region", "unsupported_region")):
            return (
                f"{label} diblokir oleh Cloudflare/jaringan (HTTP 403). "
                "Coba matikan VPN/WARP, ganti jaringan/hotspot HP, atau pakai Gemini gratis."
            )
        detail = ""
        try:
            import json as _json
            err = _json.loads(text).get("error")
            detail = (err.get("message") if isinstance(err, dict) else str(err or "")).strip()[:160]
        except Exception:  # noqa: BLE001
            detail = (text or "").strip()[:140]
        return f"Ditolak {label} (HTTP 403){': ' + detail if detail else ' — cek izin API key / status akun atau coba Gemini gratis.'}"
    return f"Ditolak (HTTP {status_code})"

