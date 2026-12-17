"""Tahap deteksi momen: LLM membaca transkrip bernomor, memilih klip, memberi skor + judul hook.

Transkrip dipecah per jendela (~1800 kata) supaya muat di limit token per menit tier gratis.
Hasil semua jendela digabung, dibuang yang tumpang tindih, diambil N teratas.
"""
import json
import math
import re
import time

import httpx

from config import PROVIDERS
from proc import Cancelled, interruptible_sleep

# lo = durasi minimum yang diminta ke AI — semua mode minimal 60 dtk
# (aturan produk: klip momen tidak boleh di bawah 1 menit; "30" tetap
# dipaksa 60 dtk oleh _enforce_min_clip_dur di pipeline).
DURATIONS = {"30": (55, 75), "60": (60, 75), "90": (70, 105), "30-60": (60, 65), "60-90": (60, 95)}
WINDOW_WORDS = 1800
# Batas waktu total tahap deteksi AI + timeout per panggilan — fallback heatmap
# + transkrip dipakai otomatis bila AI lambat, sehingga tidak pernah macet.
AI_BUDGET_S = 15.0
AI_CALL_TIMEOUT_S = 10.0
PROVIDER_WINDOW_WORDS = {
    "groq": 3200,        # window besar: video 15-25 mnt cukup 1-2 panggilan API
    "openrouter": 2400,  # aman untuk beragam model gratis di OpenRouter
}

# ---------- Auto-resolve model chat Groq yang benar-benar tersedia di akun ----------
# Model default bisa di-rename/dihapus Groq -> 404. Kita cek GET /models lalu
# pilih berdasarkan prioritas, dan pakai sebagai fallback otomatis.
GROQ_CHAT_PRIORITY = (
    "llama-3.3", "llama-4", "qwen", "gemma2-9b-it", "gemma",
    "llama-3.1-8b-instant", "llama-3.1", "llama", "mixtral", "compound",
)
GROQ_MODEL_SKIP = ("whisper", "guard", "tts", "playai", "orpheus", "safeguard", "prompt-guard")
_groq_model_cache: dict = {}


def groq_chat_models(key: str, job=None) -> list[str]:
    """Daftar model chat yang tersedia di akun Groq (bukan model audio/guard)."""
    from config import api_headers
    r = httpx.get(
        PROVIDERS["groq"]["base"] + "/models",
        headers=api_headers("groq", key),
        timeout=httpx.Timeout(20, connect=10),
    )
    if r.status_code != 200:
        raise RuntimeError(f"Gagal memuat model Groq (HTTP {r.status_code})")
    ids = []
    for item in (r.json().get("data") or []):
        mid = str(item.get("id") or "").strip()
        if mid and not any(s in mid.lower() for s in GROQ_MODEL_SKIP):
            ids.append(mid)
    return ids


def pick_groq_model(ids: list[str], preferred: str | None = None) -> str | None:
    avail = [m for m in ids if not any(s in m.lower() for s in GROQ_MODEL_SKIP)]
    if preferred and preferred in avail:
        return preferred
    for token in GROQ_CHAT_PRIORITY:
        for m in avail:
            if token in m.lower():
                return m
    return avail[0] if avail else (preferred or None)


def resolve_groq_model(key: str, preferred: str | None = None, job=None) -> str | None:
    """Model chat Groq terbaik yang tersedia; cache per API key. Gagal -> preferred."""
    cache_key = (key or "")[:24]
    if cache_key in _groq_model_cache:
        return _groq_model_cache[cache_key]
    try:
        if job:
            job.check()
        ids = groq_chat_models(key, job)
        picked = pick_groq_model(ids, preferred)
    except Exception:  # noqa: BLE001
        picked = preferred
    _groq_model_cache[cache_key] = picked
    return picked

SYSTEM = """Kamu editor video pendek (TikTok, Reels, Shorts) yang sangat paham apa yang bikin orang berhenti scroll.
Tugasmu: dari transkrip bernomor, pilih momen yang paling layak jadi klip berdiri sendiri.

Aturan memilih:
- Klip harus utuh: punya awal yang langsung menarik dan akhir yang tuntas (bukan terpotong di tengah kalimat atau ide).
- Kalimat pertama klip harus kuat sebagai hook: pernyataan berani, pertanyaan, angka, konflik, atau cerita yang langsung mulai.
- Jika ada tanda [MOST REPLAYED XX%], prioritaskan momen yang mencakup bagian ramai tersebut beserta setup/konteks beberapa detik sebelumnya supaya ceritanya utuh.
- Jangan pilih bagian sponsor, iklan, ajakan subscribe, salam pembuka, atau penutup.
- Klip tidak boleh saling tumpang tindih.

Skor 0-100:
- hook: seberapa kuat 3 detik pertama menahan penonton
- flow: seberapa utuh dan enak alurnya dari awal sampai akhir
- value: seberapa berguna, lucu, mengejutkan, atau emosional isinya

peak: nomor baris di dalam klip yang paling klimaks, paling heboh/lucu, atau paling viral (akan dipakai untuk potongan teaser 5 detik di awal).
Judul hook: bahasa Indonesia SANTAI sehari-hari (bukan baku), maksimal 60 karakter, pancing penasaran dari isi yang SEBENARNYA tanpa mengarang, tanpa hashtag/emoji.

Balas HANYA JSON dengan bentuk:
{"clips":[{"start":<nomor baris awal>,"end":<nomor baris akhir>,"peak":<nomor baris klimaks>,"hook":<0-100>,"flow":<0-100>,"value":<0-100>,"title":"...","reason":"<1 kalimat alasan>"}]}"""


def _heat_max(heatmap, s, e):
    """Nilai heatmap maksimum (0..1) yang beririsan dengan rentang [s, e]."""
    best = 0.0
    for h in heatmap or ():
        if h["e"] > s and h["s"] < e and h["v"] > best:
            best = h["v"]
    return best


def _heatmap_peak_s(heatmap, s, e, hook_dur=5.0):
    """Detik awal momen paling ramai (heatmap >= 0.55) di dalam [s, e], atau None."""
    best_v, best_mid = 0.0, None
    # utamakan puncak setelah 3 detik pertama supaya teaser benar-benar menampilkan klimaks
    pref_s = s + min(3.0, max(0.0, (e - s) * 0.2))
    for h in heatmap or ():
        if h["e"] <= s or h["s"] >= e:
            continue
        mid = (max(h["s"], s) + min(h["e"], e)) / 2.0
        bonus = 0.04 if mid >= pref_s else 0.0
        if h["v"] + bonus > best_v:
            best_v = h["v"] + bonus
            best_mid = mid
    if best_mid is None or best_v < 0.55:
        return None
    hi = max(s, e - hook_dur)
    return round(max(s, min(hi, best_mid - hook_dur * 0.45)), 3)


def build_units(words):
    """Gabungkan kata jadi kalimat. Putus di tanda baca akhir, jeda > 0.8 dtk, atau 30 kata."""
    units, cur = [], []
    for i, w in enumerate(words):
        cur.append(i)
        nxt = words[i + 1] if i + 1 < len(words) else None
        end_punct = re.search(r"[.?!…]$", w["t"])
        gap = (nxt["s"] - w["e"]) if nxt else 99
        if end_punct or gap > 0.8 or len(cur) >= 30 or nxt is None:
            units.append({
                "w0": cur[0], "w1": cur[-1],
                "s": words[cur[0]]["s"], "e": words[cur[-1]]["e"],
                "text": " ".join(words[j]["t"] for j in cur),
            })
            cur = []
    return units


def fmt_time(s):
    return f"{int(s // 60)}:{int(s % 60):02d}"


def windows(units, limit=WINDOW_WORDS):
    out, cur, n = [], [], 0
    for i, u in enumerate(units):
        cur.append(i)
        n += len(u["text"].split())
        if n >= limit:
            out.append(cur)
            cur, n = [], 0
    if cur:
        out.append(cur)
    return out


def parse_json(text):
    text = re.sub(r"^```(?:json)?|```$", "", text.strip(), flags=re.M).strip()
    i = text.find("{")
    if i < 0:
        raise ValueError("tidak ada JSON")
    # Pindai kurung kurawal seimbang (ignorir '{' di dalam string)
    depth = 0
    in_str = False
    esc = False
    for j in range(i, len(text)):
        ch = text[j]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return json.loads(text[i:j + 1])
    # JSON terpotong (tidak pernah ketemu kurung penutup): coba tambal di
    # ujung '}' / ']' terakhir yang utuh
    for end in (text.rfind("}"), text.rfind("]")):
        if end <= i:
            continue
        base = text[i:end + 1].rstrip().rstrip(",")
        for suffix in ("]}", "}}", "]}", "}]", "]", "}",
        ):
            try:
                return json.loads(base + suffix)
            except Exception:  # noqa: BLE001
                continue
    raise ValueError("JSON terpotong / tidak valid")


class AuthError(RuntimeError):
    """Key ditolak: tidak ada gunanya mencoba bagian transkrip berikutnya."""


def _err_message(r):
    try:
        return r.json()["error"]["message"]
    except Exception:  # noqa: BLE001
        return r.text[:200]


# Model cadangan terakhir saat SEMUA model Groq kena limit 429.
# google/gemma-4-31b-it:free = Gemma 4 31B (skor bahasa Indonesia SEA-HELM tertinggi
# di antara model gratis OpenRouter); openrouter/free = router otomatis model gratis.
OPENROUTER_FALLBACK_MODELS = ["google/gemma-4-31b-it:free", "openrouter/free"]


def _openrouter_key():
    try:
        import keys
        return (keys.get("openrouter") or "").strip() or None
    except Exception:  # noqa: BLE001
        return None


def _note_provider_switch(msg: str, emit=None):
    """Catat perpindahan provider: ke log global + event sesi bila ada."""
    try:
        from config import DATA
        d = DATA / "logs"
        d.mkdir(parents=True, exist_ok=True)
        with open(d / "provider_fallback.log", "a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}\n")
    except Exception:  # noqa: BLE001
        pass
    if emit:
        try:
            emit("log", text=msg)
        except Exception:  # noqa: BLE001
            pass


_or_fail_until = 0.0  # cooldown: OpenRouter baru gagal -> jangan coba lagi 15 mnt


def _openrouter_fallback(system, user, job, json_mode=True, timeout_s=45, emit=None):
    """Coba OpenRouter (model gratis) sebagai cadangan terakhir. None = gagal."""
    global _or_fail_until
    key = _openrouter_key()
    if not key or time.time() < _or_fail_until:
        return None
    for m in OPENROUTER_FALLBACK_MODELS:
        try:
            content = chat("openrouter", m, key, system, user, job,
                           json_mode=json_mode, timeout_s=timeout_s, max_attempts=1)
        except (AuthError, Cancelled):
            raise
        except Exception:  # noqa: BLE001  coba model cadangan berikutnya
            continue
        _note_provider_switch(
            f"SEMUA model Groq kena limit — pindah ke OpenRouter ({m}) untuk request ini.", emit)
        return content
    _or_fail_until = time.time() + 900
    return None


def chat(provider, model, key, system, user, job, json_mode=True,
         timeout_s=45, max_attempts=3, emit=None):
    p = PROVIDERS[provider]
    body = {
        "model": model,
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        "temperature": 0.4,
    }
    if json_mode:
        body["response_format"] = {"type": "json_object"}
    if provider == "groq" and model.startswith("openai/gpt-oss"):
        # model reasoning: jatah token habis untuk berpikir -> jawaban kosong. Pendekkan.
        body["reasoning_effort"] = "low"
    from config import api_headers, explain_auth_error
    headers = api_headers(provider, key)
    empty_retry = True
    # maks `max_attempts`x percobaan dengan jeda singkat agar tidak macet lama di rate limit 429
    for attempt in range(max_attempts):
        job.check()
        r = httpx.post(p["base"] + "/chat/completions", json=body, headers=headers,
                       timeout=httpx.Timeout(timeout_s, connect=10))
        if r.status_code == 429 and attempt < max_attempts - 1:
            if emit:
                emit("log", text=f"{p['label']} · {model}: HTTP 429 — coba lagi")
            interruptible_sleep(job, 2)
            continue
        if r.status_code in (401, 403):
            raise AuthError(explain_auth_error(p["label"], r.status_code, r.text))
        if provider == "groq" and r.status_code in (400, 404):
            # Model default mungkin sudah tidak tersedia di akun -> resolve ulang
            if "does not exist" in r.text or "not have access" in r.text or "invalid_model" in r.text:
                alt = resolve_groq_model(key, model, job)
                if alt and alt != model:
                    if emit:
                        emit("log", text=f"{p['label']}: model {model} tidak tersedia "
                                         f"— pindah ke {alt}")
                    model = alt
                    body["model"] = alt
                    continue
        if r.status_code == 400 and json_mode and any(
                k in r.text for k in ("json_validate_failed", "response_format", "failed_generation")):
            # mode JSON ditolak / jawaban kosong: ulangi tanpa mode JSON, JSON dibaca manual
            return chat(provider, model, key, system, user, job, json_mode=False)
        if r.status_code >= 500 and attempt < max_attempts - 1:
            interruptible_sleep(job, 2)
            continue
        if r.status_code >= 400:
            raise RuntimeError(f"{p['label']} menolak permintaan (HTTP {r.status_code}): {_err_message(r)}")
        content = (r.json()["choices"][0]["message"].get("content") or "").strip()
        if not content and empty_retry:
            empty_retry = False
            continue
        return content
    # Semua percobaan habis karena 429 -> cadangan terakhir: OpenRouter (bila key ada)
    if provider == "groq":
        fb = _openrouter_fallback(system, user, job, json_mode=json_mode,
                                  timeout_s=timeout_s, emit=emit)
        if fb is not None:
            return fb
    raise RuntimeError(f"{p['label']} kena limit terus (HTTP 429). Coba model lain atau tunggu sebentar.")


def fit_duration(units, a, b, lo, hi, total_dur):
    """Rapikan rentang unit [a..b] agar durasi masuk lo..hi detik, tetap di batas kalimat."""
    a, b = max(0, min(a, len(units) - 1)), max(0, min(b, len(units) - 1))
    if b < a:
        a, b = b, a
    while b > a and units[b]["e"] - units[a]["s"] > hi:
        b -= 1
    while units[b]["e"] - units[a]["s"] < lo and b + 1 < len(units) and units[b + 1]["e"] - units[a]["s"] <= hi:
        b += 1
    start = max(0.0, units[a]["s"] - 0.15)
    end = min(total_dur, units[b]["e"] + 0.35)
    return a, b, start, end


COMPILE_SYSTEM = """Kamu editor video kompilasi pendek (TikTok, Reels, Shorts).
Tugasmu: dari transkrip bernomor, kumpulkan SEMUA potongan singkat (2-14 detik per potongan) yang cocok dengan permintaan pengguna untuk digabung menjadi 1 video kompilasi.

Aturan memilih potongan:
- Fokus PENUH pada permintaan pengguna. Ambil potongan-potongan yang benar-benar relevan, lucu, atau kuat.
- Jika pengguna meminta bahasa tertentu di video campur bahasa (misalnya bahasa Indonesia di livestream berbahasa Inggris), tetap deteksi kata/frasa bahasa Indonesia meski transkrip mengejanya agak fonetik atau tercampur bahasa Inggris.
- Setiap potongan harus utuh di batas ucapan (jangan terpotong di tengah kata) dan idealnya 2-14 detik.
- Potongan tidak boleh saling tumpang tindih.
- Jika tidak ada bagian yang cocok di jendela ini, balas {"snippets":[]}.

Balas HANYA JSON dengan bentuk:
{"title":"<judul kompilasi max 60 karakter, bahasa sama dengan transkrip, tanpa hashtag/emoji>","snippets":[{"start":<nomor baris awal>,"end":<nomor baris akhir>,"score":<0-100>,"note":"<ringkasan singkat 3-7 kata>"}]}"""

COMPILE_TARGETS = {"30": 35.0, "60": 65.0, "90": 90.0, "30-60": 55.0, "60-90": 85.0}


def _detect_compile(units, wins, total_dur, clip_duration, provider, model, key, job, emit, heatmap, prompt):
    target_dur = COMPILE_TARGETS.get(clip_duration, 55.0)
    max_snips = 20 if target_dur >= 75.0 else 14
    per_win = max(5, math.ceil((max_snips + 2) / len(wins)) + 2)
    focus = prompt or "Momen paling heboh, lucu, dan paling sering diputar ulang di video ini"
    cands = []
    titles = []
    failed = []
    t0 = time.time()
    for wi, idxs in enumerate(wins):
        if time.time() - t0 > AI_BUDGET_S:
            emit("log", text="Batas waktu AI tercapai — sisanya dari heatmap/transkrip.")
            break
        def fmt_line(i):
            u = units[i]
            hv = _heat_max(heatmap, u["s"], u["e"]) if heatmap else 0.0
            tag = f" [MOST REPLAYED {round(hv * 100)}%]" if hv >= 0.65 else ""
            return f"[{i}] ({fmt_time(u['s'])}){tag} {u['text']}"

        lines = "\n".join(fmt_line(i) for i in idxs)
        user = (
            f"PERMINTAAN PENGGUNA: {focus}\n"
            f"Pilih maksimal {per_win} potongan singkat terbaik (2-14 detik tiap potongan) dari bagian ini yang cocok dengan permintaan di atas.\n"
            f"Nomor baris valid: {idxs[0]} sampai {idxs[-1]}.\n\nTRANSKRIP:\n{lines}"
        )
        emit("progress", stage="detect", pct=round(wi * 100 / len(wins), 1),
             detail=f"AI mencari potongan kompilasi bagian {wi + 1} dari {len(wins)}" if len(wins) > 1
             else "AI mencari potongan kompilasi")
        try:
            raw = chat(provider, model, key, COMPILE_SYSTEM, user, job,
                       timeout_s=AI_CALL_TIMEOUT_S, max_attempts=1, emit=emit)
            data = parse_json(raw)
        except (AuthError, Cancelled):
            raise
        except Exception as e:  # noqa: BLE001
            failed.append(str(e))
            emit("log", text=f"Bagian {wi + 1} dari {len(wins)} dilewati: {e}")
            continue
        t = (data.get("title") or "").strip()[:80]
        if t:
            titles.append(t)
        for sp in data.get("snippets") or data.get("clips") or []:
            try:
                a, b = int(sp["start"]), int(sp["end"])
            except (KeyError, TypeError, ValueError):
                continue
            if a < idxs[0] or a > idxs[-1]:
                continue
            b = max(a, min(b, idxs[-1]))
            # batasi tiap potongan maksimal ~15 detik supaya kompilasi terasa padat
            while b > a and units[b]["e"] - units[a]["s"] > 15.0:
                b -= 1
            s = max(0.0, units[a]["s"] - 0.20)
            e = min(total_dur, units[b]["e"] + 0.35)
            if e - s < 1.2:
                e = min(total_dur, s + 2.0)
            if e - s < 0.8:
                continue
            raw_score = sp.get("score")
            if raw_score is None:
                raw_score = round((int(sp.get("hook", 70) or 70) + int(sp.get("value", 70) or 70)) / 2)
            score = max(0, min(100, int(raw_score or 70)))
            heat = _heat_max(heatmap, s, e) if heatmap else 0.0
            blended = min(100, round(score * 0.85 + heat * 100 * 0.15)) if heat >= 0.60 else score
            note = (sp.get("note") or sp.get("reason") or units[a]["text"])[:70].strip()
            cands.append({"s": round(s, 3), "e": round(e, 3), "score": blended, "heat": heat, "note": note})

    emit("progress", stage="detect", pct=100)
    if not cands:
        if time.time() - t0 > AI_BUDGET_S or (failed and len(failed) >= len(wins)):
            emit("log", text="AI kompilasi timeout/gagal — pakai puncak heatmap + transkrip.")
            return _compile_heat_fallback(heatmap, total_dur, target_dur, units)
        if failed and len(failed) == len(wins):
            raise RuntimeError(f"Semua bagian transkrip gagal dibaca AI. Error terakhir: {failed[-1]} "
                               "Coba lagi, atau ganti model/provider di Pengaturan.")
        raise RuntimeError("AI tidak menemukan potongan yang cocok dengan permintaanmu. Coba ubah deskripsi momennya.")

    # Pilih potongan terkuat tanpa tumpang tindih hingga mencapai target durasi
    cands.sort(key=lambda x: x["score"], reverse=True)
    picked = []
    acc_dur = 0.0
    max_dur = target_dur * 1.15
    for c in cands:
        if any(not (c["e"] <= o["s"] or c["s"] >= o["e"]) for o in picked):
            continue
        d = c["e"] - c["s"]
        if picked and acc_dur >= target_dur and acc_dur + d > max_dur:
            continue
        picked.append(c)
        acc_dur += d
        if len(picked) >= max_snips or acc_dur >= target_dur:
            break

    # Urutkan kronologis dan gabungkan potongan yang jaraknya < 1.2 detik agar transisi halus
    picked.sort(key=lambda x: x["s"])
    merged = []
    for p in picked:
        if merged and p["s"] - merged[-1]["e"] < 1.2 and (p["e"] - merged[-1]["s"]) <= 18.0:
            merged[-1]["e"] = p["e"]
            merged[-1]["score"] = max(merged[-1]["score"], p["score"])
            merged[-1]["heat"] = max(merged[-1]["heat"], p["heat"])
        else:
            merged.append(dict(p))

    best = max(merged, key=lambda x: (x["score"], x["heat"]))
    avg_sc = max(50, min(100, round(sum(x["score"] for x in merged) / len(merged))))
    max_heat = max(x["heat"] for x in merged)
    sum_dur = sum(x["e"] - x["s"] for x in merged)
    segs = [{"s": x["s"], "e": x["e"], "note": x["note"]} for x in merged]
    title = titles[0] if titles else (f"Kompilasi: {prompt[:48]}" if prompt else "Kompilasi momen terbaik")
    reason = f"Kompilasi {len(segs)} potongan ({round(sum_dur)} dtk)" + (f" · {prompt}" if prompt else "")
    if failed:
        emit("log", text=f"{len(failed)} dari {len(wins)} bagian transkrip dilewati karena error AI.")
    return [{
        "start_s": segs[0]["s"],
        "end_s": max(segs[-1]["e"], segs[0]["s"] + 1.0),
        "peak_s": best["s"],
        "heat_score": round(max_heat * 100),
        "score_hook": avg_sc,
        "score_flow": avg_sc,
        "score_value": avg_sc,
        "score_total": avg_sc,
        "hook_title": _clean_title(title),
        "reason": reason[:300],
        "segments": segs,
    }]


FAST_SYSTEM = """Kamu editor video pendek (TikTok, Reels, Shorts). Dari transkrip ringkas
(format [detik_mulai] teks per ~15 detik), pilih momen paling layak jadi klip.

Aturan:
- Klip harus utuh: awal langsung menarik, akhir tuntas.
- Kalimat pertama klip harus kuat sebagai hook.
- Lewati sponsor, iklan, ajakan subscribe, salam pembuka/penutup.
- Klip tidak boleh saling tumpang tindih.
- Durasi tiap klip sesuai permintaan user (dalam detik).

Skor 0-100: hook (kekuatan 3 detik pertama), flow (keutuhan alur), value (guna/lucu/emosi).
Judul hook: bahasa Indonesia SANTAI sehari-hari (bukan baku), maks 60 karakter, pancing penasaran sesuai isi, tanpa hashtag/emoji.

Balas HANYA JSON:
{"clips":[{"start":<detik_mulai>,"end":<detik_selesai>,"hook":<0-100>,"flow":<0-100>,"value":<0-100>,"title":"...","reason":"<1 kalimat>"}]}"""


def _compact_lines(units, max_chars=12000):
    """Satukan unit jadi baris [detik] teks per ~15 detik; perkecil interval
    otomatis bila total melebihi max_chars agar muat 1 panggilan API."""
    lines = []
    cur, cur_s = [], None
    for u in units:
        if cur_s is None:
            cur_s = u["s"]
        cur.append(u["text"])
        if u["e"] - cur_s >= 15.0:
            lines.append((cur_s, u["e"], " ".join(cur)))
            cur, cur_s = [], None
    if cur:
        lines.append((cur_s if cur_s is not None else 0.0, units[-1]["e"], " ".join(cur)))
    # padatkan: gabung pasangan baris sampai muat
    while len(lines) > 2:
        text = "\n".join(f"[{int(s)}] {t}" for s, _e, t in lines)
        if len(text) <= max_chars:
            break
        merged = []
        for i in range(0, len(lines), 2):
            a = lines[i]
            b = lines[i + 1] if i + 1 < len(lines) else (a[1], a[1], "")
            merged.append((a[0], b[1], (a[2] + " " + b[2]).strip()))
        lines = merged
    return lines


def _text_at(units, t):
    """Cuplikan teks transkrip di sekitar detik t untuk judul fallback."""
    best = ""
    for u in units:
        if u["s"] <= t <= u["e"] + 5:
            best = u["text"]
            if len(best) > 60:
                break
    return best or (units[0]["text"] if units else "")


def _local_fill(units, total_dur, lo, hi, clip_count, chosen, heatmap):
    """Isi sisa klip secara lokal (tanpa API, <1 dtk): kandidat = puncak heatmap
    YouTube (skor tertinggi dulu) lalu grid merata — tidak pernah menyentuh video."""
    import bisect
    target = (lo + hi) / 2.0
    starts = [u["s"] for u in units]

    # kandidat detik mulai: tengah segmen heatmap terpanas + grid cadangan
    slots, seen = [], set()
    hm = sorted(heatmap or [], key=lambda h: -(h.get("v") or 0))
    for h in hm[:40]:
        mid = (float(h["s"]) + float(h["e"])) / 2.0
        for tt in (mid - target * 0.45, mid - target * 0.15, mid):
            t = round(max(0.0, min(max(0.0, total_dur - target), tt)), 1)
            if t not in seen:
                seen.add(t)
                slots.append(t)
    step = max(target * 0.6, total_dur / max(clip_count * 2, 4))
    t = 0.0
    while t < total_dur - lo:
        tt = round(t, 1)
        if tt not in seen:
            seen.add(tt)
            slots.append(tt)
        t += step

    guard = 0
    for t in slots:
        if len(chosen) >= clip_count or guard > 600:
            break
        guard += 1
        i = bisect.bisect_right(starts, t) - 1
        i = max(0, min(i, len(units) - 1))
        s = max(0.0, units[i]["s"] - 0.2)
        e = min(total_dur, s + target)
        # snap akhir ke ujung unit terdekat
        j = bisect.bisect_right(starts, e) - 1
        j = max(i, min(j, len(units) - 1))
        e = min(total_dur, max(e, units[j]["e"] + 0.3))
        if e - s < lo * 0.6:
            continue
        if e - s > hi:
            e = s + hi
        if not all(e <= o["start_s"] or s >= o["end_s"] for o in chosen):
            continue
        heat = _heat_max(heatmap, s, e) if heatmap else 0.0
        total = min(100, round(50 + heat * 40))
        chosen.append({
            "start_s": round(s, 3), "end_s": round(e, 3),
            "peak_s": round(_heatmap_peak_s(heatmap, s, e) or (s + (e - s) * 0.5), 3),
            "heat_score": round(heat * 100),
            "score_hook": 50, "score_flow": 50, "score_value": 50,
            "score_total": total,
            "hook_title": _clean_title(_text_at(units, s)),
            "reason": "Pengisi otomatis — segmen heatmap YouTube (AI kurang hasil)",
            "segments": [],
        })
    return chosen


def _compile_heat_fallback(heatmap, total_dur, target_dur, units):
    """Fallback kompilasi murni heatmap+transkrip bila AI kehabisan waktu:
    pilih potongan ~2-14 dtk di sekitar puncak heatmap hingga target durasi."""
    target = max(10.0, min(60.0, target_dur))
    cands = []
    for h in sorted(heatmap or [], key=lambda x: -(x.get("v") or 0))[:30]:
        mid = (float(h["s"]) + float(h["e"])) / 2.0
        dur = max(2.0, min(14.0, float(h["e"]) - float(h["s"])))
        cands.append({"s": max(0.0, mid - dur / 2), "e": min(total_dur, mid + dur / 2),
                      "heat": float(h.get("v") or 0)})
    if not cands:  # tanpa heatmap: potongan merata
        n = max(3, int(target / 12))
        for i in range(n):
            s = total_dur * i / n
            cands.append({"s": s, "e": min(total_dur, s + 12.0), "heat": 0.0})
    picked, acc = [], 0.0
    for c in sorted(cands, key=lambda x: -x["heat"]):
        if acc >= target:
            break
        if any(not (c["e"] <= o["s"] or c["s"] >= o["e"]) for o in picked):
            continue
        picked.append(c)
        acc += c["e"] - c["s"]
    picked.sort(key=lambda x: x["s"])
    merged = []
    for p in picked:
        if merged and p["s"] - merged[-1]["e"] < 1.2:
            merged[-1]["e"] = p["e"]
            merged[-1]["heat"] = max(merged[-1]["heat"], p["heat"])
        else:
            merged.append(dict(p))
    segs = [{"s": round(x["s"], 3), "e": round(x["e"], 3), "note": "Puncak heatmap"} for x in merged]
    return [{
        "start_s": segs[0]["s"], "end_s": max(segs[-1]["e"], segs[0]["s"] + 1.0),
        "peak_s": segs[0]["s"], "heat_score": round(max(x["heat"] for x in merged) * 100),
        "score_hook": 60, "score_flow": 60, "score_value": 60, "score_total": 60,
        "hook_title": _clean_title(_text_at(units, segs[0]["s"]) or "Kompilasi momen terbaik"),
        "reason": f"Kompilasi {len(segs)} potongan dari heatmap (AI timeout)",
        "segments": segs,
    }]


CHUNK_S = 480.0          # ±8 menit per blok transkrip
CHUNK_OVERLAP_S = 30.0   # tumpang tindih antar blok
CHUNK_AI_BUDGET_S = 60.0 # total waktu AI untuk semua blok
CHUNK_CALL_TIMEOUT_S = 12.0

CHUNK_SYSTEM = FAST_SYSTEM + (
    "\n\nBagian ini hanya sebagian dari video yang lebih panjang. "
    "Berikan jumlah kandidat terbaik yang diminta pada pesan user. "
    "Jawab JSON ringkas: reason maksimal 10 kata, title santai sehari-hari maksimal 60 karakter."
)

_RL_WAIT_RE = re.compile(r"try again in\s+([\d.]+)\s*s", re.I)


def _retry_after_seconds(msg) -> float | None:
    """Ambil saran waktu tunggu dari pesan rate limit Groq ('try again in Xs')."""
    m = _RL_WAIT_RE.search(str(msg or ""))
    return float(m.group(1)) if m else None


def _is_rate_limit(msg) -> bool:
    return ("429" in str(msg) or "limit" in str(msg).lower()
            or _retry_after_seconds(msg) is not None)


# Urutan model cadangan default (sesuai limits akun Groq): utama -> cadangan 1 -> cadangan 2.
# Pengguna bisa mengubah urutannya di Pengaturan (disimpan sebagai settings.groq_model_order).
GROQ_MODEL_ORDER_DEFAULT = ["qwen/qwen3.8-27b", "openai/gpt-oss-120b",
                            "openai/gpt-oss-20b", "allam-2-7b"]  # allam = cadangan terakhir, kualitas lebih rendah


def _configured_model_order() -> list[str]:
    """Urutan model Groq untuk cari momen — dari Pengaturan, fallback ke default."""
    try:
        import db
        order = db.get_settings().get("groq_model_order")
        if isinstance(order, list):
            cleaned = [str(m).strip() for m in order if str(m).strip()]
            if cleaned:
                return cleaned
    except Exception:  # noqa: BLE001
        pass
    return list(GROQ_MODEL_ORDER_DEFAULT)


def _groq_model_chain(current: str, job=None) -> list[str]:
    """Rantai model Groq sesuai urutan Pengaturan: order[0] = utama.
    Model non-chat (guard/safeguard/dll) selalu dibuang."""
    chain = []
    for m in _configured_model_order() + ([current] if current else []):
        m = (m or "").strip()
        if m and m not in chain and not any(s in m.lower() for s in GROQ_MODEL_SKIP):
            chain.append(m)
    return chain or [current]


def _time_chunks(total_dur):
    """Pecah durasi video menjadi blok ±CHUNK_S detik + overlap di tiap sambungan."""
    out = []
    s = 0.0
    while s < total_dur - 1:
        e = min(total_dur, s + CHUNK_S + CHUNK_OVERLAP_S)
        out.append((s, e))
        if e >= total_dur:
            break
        s += CHUNK_S
    return out or [(0.0, total_dur)]


def _cand_from_ai(c, units, total_dur, lo, hi, heatmap):
    """Ubah 1 kandidat mentah dari AI menjadi dict klip (atau None bila invalid)."""
    try:
        s = float(c["start"]); e = float(c["end"])
    except (KeyError, TypeError, ValueError):
        return None
    if not (0 <= s < e <= total_dur + 1):
        return None
    d = e - s
    if d > hi:
        e = s + hi
    elif d < lo:
        e = min(total_dur, s + lo)
    if e - s < lo * 0.5:
        return None
    s = max(0.0, s); e = min(total_dur, e)
    sc = {k: max(0, min(100, int(c.get(k, 50) or 50))) for k in ("hook", "flow", "value")}
    base_total = sc["hook"] * 0.4 + sc["flow"] * 0.3 + sc["value"] * 0.3
    heat = _heat_max(heatmap, s, e) if heatmap else 0.0
    total = min(100, round(base_total * 0.80 + heat * 100 * 0.20)) if heat >= 0.60 else round(base_total)
    peak_s = _heatmap_peak_s(heatmap, s, e) if heatmap else None
    if peak_s is None:
        peak_s = round(max(s, min(max(s, e - 5.0), s + (e - s) * 0.62)), 3)
    return {
        "start_s": round(s, 3), "end_s": round(e, 3),
        "peak_s": peak_s, "heat_score": round(heat * 100),
        "score_hook": sc["hook"], "score_flow": sc["flow"], "score_value": sc["value"],
        "score_total": total,
        "hook_title": _clean_title(c.get("title") or _text_at(units, s)),
        "reason": (c.get("reason") or "")[:300],
        "segments": [],
    }


def _detect_groq_chunked(units, total_dur, clip_count, clip_duration, model, key, job, emit,
                         heatmap=None, prompt=None):
    """Deteksi per-blok waktu (±8 mnt + overlap 30 dtk): tiap blok minta 3-5
    kandidat beserta skor, lalu gabung semua kandidat, buang tumpang tindih,
    ambil skor tertinggi sampai target tercapai."""
    lo, hi = DURATIONS.get(clip_duration, DURATIONS["30-60"])
    chunks = _time_chunks(total_dur)
    emit("log", text=f"Groq chunked: {len(chunks)} blok @±{int(CHUNK_S / 60)} menit "
                     f"(tumpang tindih {int(CHUNK_OVERLAP_S)} dtk)")
    cands = []
    stats = []  # (index, ok, jumlah_kandidat_atau_error, model, catatan)
    retried_blocks = 0
    relaxed_retries = 0
    t0 = time.time()
    model_chain = _groq_model_chain(model, job)
    if model_chain:
        emit("log", text=f"Model utama: {model_chain[0]}"
                         + (f"; cadangan berurutan: {', '.join(model_chain[1:])}"
                            if len(model_chain) > 1 else ""))
    mi = 0  # indeks model aktif di model_chain (bergeser saat fallback)
    # File log jawaban mentah AI per blok — untuk audit "0 kandidat"
    raw_log_path = None
    try:
        from config import DATA
        log_dir = DATA / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        raw_log_path = log_dir / f"detect_chunks_{int(time.time())}.log"
        raw_log_path.write_text("", encoding="utf-8")
    except Exception:  # noqa: BLE001
        raw_log_path = None

    def _dump_raw(tag, model_used, raw):
        if raw_log_path:
            try:
                with open(raw_log_path, "a", encoding="utf-8") as f:
                    f.write(f"\n===== {tag} | model={model_used} | "
                            f"{time.strftime('%Y-%m-%d %H:%M:%S')} =====\n{raw[:8000]}\n")
            except Exception:  # noqa: BLE001
                pass

    # usage[model] = [jml_request_ok, estimasi_token_masuk, estimasi_token_keluar, jml_kena_limit]
    usage = {}
    for ci, (c0, c1) in enumerate(chunks):
        if time.time() - t0 > CHUNK_AI_BUDGET_S:
            emit("log", text=f"Batas waktu AI ({int(CHUNK_AI_BUDGET_S)} dtk) tercapai — "
                             f"{len(chunks) - ci} blok terakhir dilewati.")
            stats.append((ci, False, "batas waktu AI", "-", "gagal"))
            break
        sub = [u for u in units if c0 <= (u["s"] + u["e"]) / 2 <= c1]
        if not sub:
            stats.append((ci, True, 0, "-", ""))
            continue
        lines = _compact_lines(sub)
        body = "\n".join(f"[{int(s)}] {t}" for s, _e, t in lines)
        focus = f"FOKUS MOMEN YANG DIMINTA: {prompt}\n" if prompt else ""
        per_chunk = max(3, min(8, int((c1 - c0) / 60)))  # ~1 kandidat per menit blok
        user = (
            f"{focus}Bagian {ci + 1} dari {len(chunks)} (detik {int(c0)}–{int(c1)}). "
            f"Durasi tiap klip {lo}-{hi} detik. Pilih {per_chunk} momen terbaik dari bagian ini.\n"
            f"Rentang detik valid: 0 sampai {int(total_dur)}.\n\nTRANSKRIP:\n{body}"
        )
        emit("progress", stage="detect", pct=round(5 + ci * 80 / len(chunks), 1),
             detail=f"AI membaca blok {ci + 1} dari {len(chunks)}")
        data = None
        last_err = None
        used_model = None
        did_retry = False
        # Setiap blok mencoba rantai model berurutan mulai dari model yang
        # terakhir berhasil; 429 langsung pindah ke cadangan TANPA menunggu.
        # Kalau SEMUA model kena limit, baru tunggu sesuai pesan error,
        # lalu ulangi rantai — maks 5 ronde sebelum blok dianggap gagal.
        order = model_chain[mi:] + model_chain[:mi]
        for rnd in range(5):
            if time.time() - t0 > CHUNK_AI_BUDGET_S + 120:
                break
            all_limited = True
            for m in order:
                try:
                    raw = chat("groq", m, key, CHUNK_SYSTEM, user, job,
                               timeout_s=CHUNK_CALL_TIMEOUT_S, max_attempts=1, emit=emit)
                except (AuthError, Cancelled):
                    raise
                except Exception as e:  # noqa: BLE001  satu blok gagal: catat, lanjut blok lain
                    last_err = e
                    u = usage.setdefault(m, [0, 0, 0, 0])
                    if _is_rate_limit(e):
                        u[3] += 1
                        did_retry = True
                        emit("log", text=f"Blok {ci + 1}/{len(chunks)}: {m} kena limit "
                                         f"— langsung coba model berikutnya")
                        continue
                    all_limited = False
                    break
                # Chat berhasil — estimasi token & simpan jawaban mentah
                u = usage.setdefault(m, [0, 0, 0, 0])
                u[0] += 1
                u[1] += (len(CHUNK_SYSTEM) + len(user)) // 4
                u[2] += len(raw) // 4
                _dump_raw(f"Blok {ci + 1} utama", m, raw)
                try:
                    data = parse_json(raw)
                except Exception as pe:  # noqa: BLE001
                    last_err = pe
                    all_limited = False
                    break
                used_model = m
                break
            if data is not None or not all_limited or last_err is None:
                break
            wait = _retry_after_seconds(str(last_err)) or 15.0
            wait = min(65.0, wait + 2.0)
            emit("log", text=f"Blok {ci + 1}/{len(chunks)}: semua model kena limit — "
                             f"tunggu {wait:.0f} dtk (ronde {rnd + 2}/5)")
            interruptible_sleep(job, wait)
        if used_model:
            mi = model_chain.index(used_model)
        if did_retry:
            retried_blocks += 1
        if ci < len(chunks) - 1:
            interruptible_sleep(job, 1.2)  # jeda kecil antar blok agar tidak membebani kuota
        if data is None:
            stats.append((ci, False, str(last_err)[:150], "-", "gagal"))
            emit("log", text=f"Blok {ci + 1}/{len(chunks)} gagal: {last_err}")
            continue
        clips_raw = data.get("clips") or []
        block_cands = []
        for c in clips_raw:
            cand = _cand_from_ai(c, units, total_dur, lo, hi, heatmap)
            if cand:
                block_cands.append(cand)
        note = ""
        if not clips_raw:
            note = "AI menjawab kosong"
            emit("log", text=f"Blok {ci + 1}/{len(chunks)} ({used_model}): "
                             f"AI menjawab kosong — tidak ada kandidat")
        elif not block_cands:
            note = "jawaban gagal dibaca"
            emit("log", text=f"Blok {ci + 1}/{len(chunks)} ({used_model}): "
                             f"AI memberi {len(clips_raw)} kandidat tapi semua tidak valid "
                             f"— jawaban mentah ada di {raw_log_path}")
        # Blok 0 kandidat → coba ulang SEKALI dengan syarat lebih longgar
        if not block_cands and time.time() - t0 < CHUNK_AI_BUDGET_S + 120:
            relaxed_retries += 1
            user2 = user + ("\n\nPENTING: Jangan biarkan kosong — pilih momen terbaik "
                            "yang tersedia walau tidak sempurna; skor boleh lebih rendah.")
            try:
                raw2 = chat("groq", used_model, key, CHUNK_SYSTEM, user2, job,
                            timeout_s=CHUNK_CALL_TIMEOUT_S, max_attempts=1, emit=emit)
                u = usage.setdefault(used_model, [0, 0, 0, 0])
                u[0] += 1
                u[1] += (len(CHUNK_SYSTEM) + len(user2)) // 4
                u[2] += len(raw2) // 4
                _dump_raw(f"Blok {ci + 1} longgar", used_model, raw2)
                data2 = parse_json(raw2)
                block_cands = [c for c in
                               (_cand_from_ai(x, units, total_dur, lo, hi, heatmap)
                                for x in (data2.get("clips") or [])) if c]
                if block_cands:
                    for _c in block_cands:
                        _c["loose_retry"] = True
                    emit("log", text=f"Blok {ci + 1}/{len(chunks)}: retry longgar "
                                     f"berhasil — {len(block_cands)} kandidat")
                    note += " (terselamatkan retry longgar)"
            except (AuthError, Cancelled):
                raise
            except Exception as e2:  # noqa: BLE001
                emit("log", text=f"Blok {ci + 1}/{len(chunks)}: retry longgar gagal ({e2})")
        cands.extend(block_cands)
        stats.append((ci, True, len(block_cands), used_model, note))
        if block_cands:
            emit("log", text=f"Blok {ci + 1}/{len(chunks)} ({used_model}): "
                             f"{len(block_cands)} kandidat")

    emit("progress", stage="detect", pct=85, detail="Menyusun daftar klip")
    cands.sort(key=lambda c: c["score_total"], reverse=True)
    chosen = []
    for c in cands:
        if all(c["end_s"] <= o["start_s"] or c["start_s"] >= o["end_s"] for o in chosen):
            chosen.append(c)
        if len(chosen) >= clip_count:
            break

    ok_blocks = [s for s in stats if s[1]]
    fail_blocks = [s for s in stats if not s[1]]
    ai_total = sum(s[2] for s in ok_blocks)
    reasons = []
    if fail_blocks:
        reasons.append(f"{len(fail_blocks)} blok gagal ({fail_blocks[-1][2]})")
    if ok_blocks and ai_total < max(4, clip_count // 2):
        reasons.append(f"AI hanya mengembalikan {ai_total} kandidat dari {len(ok_blocks)} blok")
    empty_n = sum(1 for s in stats if len(s) > 4 and s[4] == "AI menjawab kosong")
    bad_n = sum(1 for s in stats if len(s) > 4 and s[4] == "jawaban gagal dibaca")
    if empty_n:
        reasons.append(f"{empty_n} blok dijawab kosong oleh AI")
    if bad_n:
        reasons.append(f"{bad_n} blok jawaban AI gagal dibaca")
    if not ok_blocks:
        reasons.append("semua blok gagal dihubungi AI")

    ai_n = len(chosen)
    if len(chosen) < clip_count:
        emit("log", text=f"AI memberi {len(chosen)} momen — melengkapi {clip_count - len(chosen)} "
                         f"klip dari heatmap YouTube + transkrip")
        _local_fill(units, total_dur, lo, hi, clip_count, chosen, heatmap)
        reasons.append("sisanya diisi otomatis dari heatmap YouTube")
    fill_n = len(chosen) - ai_n
    emit("progress", stage="detect", pct=100)
    model_use = {}
    for s in stats:
        if s[1] and s[3] and s[3] != "-":
            model_use[s[3]] = model_use.get(s[3], 0) + 1
    if usage:
        emit("log", text="Perkiraan pemakaian — " + "; ".join(
            f"{m}: {v[0]} req, ~{v[1] // 1000}rb token masuk / {v[2] // 1000}rb keluar"
            + (f", {v[3]}x kena limit" if v[3] else "")
            for m, v in usage.items()))
    if model_use:
        emit("log", text="Model dipakai per blok: " + ", ".join(
            f"{m}{' (kualitas lebih rendah)' if 'allam' in m.lower() else ''}×{n}"
            for m, n in model_use.items()))
    emit("log", text=f"Ditemukan {len(chosen)} dari {clip_count} klip "
                     f"({ai_n} dari AI, {fill_n} pengisi heatmap, "
                     f"{retried_blocks} blok diulang"
                     + (f", {relaxed_retries} blok coba ulang longgar" if relaxed_retries else "")
                     + ")"
                     + (f" — {'; '.join(reasons)}" if reasons else ""))
    return chosen[:clip_count]


def _detect_groq_fast(units, total_dur, clip_count, clip_duration, model, key, job, emit,
                      heatmap=None, prompt=None):
    """Satu panggilan Groq saja: transkrip dipadatkan ~15 dtk/baris (<=12rb
    karakter), timeout 15 dtk, 1 percobaan. Sisa klip diisi lokal."""
    lo, hi = DURATIONS.get(clip_duration, DURATIONS["30-60"])
    lines = _compact_lines(units)
    body = "\n".join(f"[{int(s)}] {t}" for s, _e, t in lines)
    emit("log", text=f"Groq fast: {len(lines)} baris transkrip dalam 1 panggilan")
    emit("progress", stage="detect", pct=20,
         detail="AI membaca seluruh transkrip (1x)")
    focus = f"FOKUS MOMEN YANG DIMINTA: {prompt}\n" if prompt else ""
    user = (
        f"{focus}Durasi tiap klip {lo}-{hi} detik. Pilih maksimal {clip_count} klip terbaik.\n"
        f"Rentang detik valid: 0 sampai {int(total_dur)}.\n\nTRANSKRIP:\n{body}"
    )
    emit("progress", stage="detect", pct=55, detail="AI menganalisis momen")
    cands = []
    try:
        raw = chat("groq", model, key, FAST_SYSTEM, user, job,
                   timeout_s=AI_CALL_TIMEOUT_S, max_attempts=1, emit=emit)
        data = parse_json(raw)
    except (AuthError, Cancelled):
        raise
    except Exception as e:  # noqa: BLE001
        emit("log", text=f"Groq fast gagal ({e}) — isi momen secara lokal")
        data = {}
    for c in (data.get("clips") or []):
        try:
            s = float(c["start"]); e = float(c["end"])
        except (KeyError, TypeError, ValueError):
            continue
        if not (0 <= s < e <= total_dur + 1):
            continue
        # rapikan durasi ke lo..hi
        d = e - s
        if d > hi:
            e = s + hi
        elif d < lo:
            e = min(total_dur, s + lo)
        if e - s < lo * 0.5:
            continue
        s = max(0.0, s); e = min(total_dur, e)
        sc = {k: max(0, min(100, int(c.get(k, 50) or 50))) for k in ("hook", "flow", "value")}
        base_total = sc["hook"] * 0.4 + sc["flow"] * 0.3 + sc["value"] * 0.3
        heat = _heat_max(heatmap, s, e) if heatmap else 0.0
        total = min(100, round(base_total * 0.80 + heat * 100 * 0.20)) if heat >= 0.60 else round(base_total)
        peak_s = _heatmap_peak_s(heatmap, s, e) if heatmap else None
        if peak_s is None:
            peak_s = round(max(s, min(max(s, e - 5.0), s + (e - s) * 0.62)), 3)
        cands.append({
            "start_s": round(s, 3), "end_s": round(e, 3),
            "peak_s": peak_s, "heat_score": round(heat * 100),
            "score_hook": sc["hook"], "score_flow": sc["flow"], "score_value": sc["value"],
            "score_total": total,
            "hook_title": _clean_title(c.get("title") or _text_at(units, s)),
            "reason": (c.get("reason") or "")[:300],
            "segments": [],
        })
    emit("progress", stage="detect", pct=85, detail="Menyusun daftar klip")
    cands.sort(key=lambda c: c["score_total"], reverse=True)
    chosen = []
    for c in cands:
        if all(c["end_s"] <= o["start_s"] or c["start_s"] >= o["end_s"] for o in chosen):
            chosen.append(c)
        if len(chosen) >= clip_count:
            break
    if len(chosen) < clip_count:
        emit("log", text=f"AI mengembalikan {len(chosen)} momen — melengkapi {clip_count - len(chosen)} klip secara lokal")
        _local_fill(units, total_dur, lo, hi, clip_count, chosen, heatmap)
    emit("progress", stage="detect", pct=100)
    return chosen[:clip_count]


def local_fallback(transcript, total_dur, clip_count, clip_duration, heatmap=None, compile_mode=False):
    """Momen murni lokal dari heatmap YouTube + transkrip (<1 dtk, tanpa AI).
    Dipakai sebagai fallback saat panggilan AI lambat/gagal."""
    units = build_units(transcript["words"])
    if compile_mode:
        target = COMPILE_TARGETS.get(clip_duration, 55.0)
        return _compile_heat_fallback(heatmap, total_dur, target, units)
    lo, hi = DURATIONS.get(clip_duration, DURATIONS["30-60"])
    chosen = []
    _local_fill(units, total_dur, lo, hi, clip_count, chosen, heatmap)
    return chosen


def detect(transcript, total_dur, clip_count, clip_duration, provider, model, key, job, emit,
           heatmap=None, prompt=None, compile_mode=False):
    if not key:
        raise RuntimeError(f"API key {PROVIDERS[provider]['label']} belum diisi. Buka Pengaturan.")
    units = build_units(transcript["words"])
    # Groq non-kompilasi: 1 panggilan cepat + isi lokal (anti macet 429)
    if provider == "groq" and not compile_mode:
        prompt = (prompt or "").strip()[:300]
        return _detect_groq_chunked(units, total_dur, clip_count, clip_duration, model, key,
                                    job, emit, heatmap=heatmap, prompt=prompt)
    win_limit = PROVIDER_WINDOW_WORDS.get(provider, WINDOW_WORDS)
    wins = windows(units, limit=win_limit)
    if provider == "groq":
        resolved = resolve_groq_model(key, model, job)
        if resolved and resolved != model:
            emit("log", text=f"Model '{model}' tidak tersedia di akun Groq -> pakai '{resolved}'")
            model = resolved
    emit("log", text=f"AI {PROVIDERS[provider]['label']} ({model}): {len(wins)} bagian transkrip (maks {win_limit} kata/bagian)")
    prompt = (prompt or "").strip()[:300]
    if compile_mode:
        return _detect_compile(units, wins, total_dur, clip_duration, provider, model, key, job, emit, heatmap, prompt)

    lo, hi = DURATIONS.get(clip_duration, DURATIONS["30-60"])
    per_win = max(2, math.ceil(clip_count * 1.5 / len(wins)) + 1)
    sys_prompt = SYSTEM
    if prompt:
        sys_prompt += (
            f"\n\nFOKUS UTAMA DARI PENGGUNA: {prompt}\n"
            "Prioritaskan dan HANYA pilih momen yang relevan dengan fokus pengguna di atas. "
            "Jika pengguna meminta bahasa tertentu di video campur bahasa, tetap kenali kata yang dieja fonetik."
        )
    cands = []
    failed = []
    t0 = time.time()
    for wi, idxs in enumerate(wins):
        if time.time() - t0 > AI_BUDGET_S:
            emit("log", text="Batas waktu AI tercapai — melengkapi momen dari heatmap/transkrip.")
            break
        def fmt_line(i):
            u = units[i]
            hv = _heat_max(heatmap, u["s"], u["e"]) if heatmap else 0.0
            tag = f" [MOST REPLAYED {round(hv * 100)}%]" if hv >= 0.65 else ""
            return f"[{i}] ({fmt_time(u['s'])}){tag} {u['text']}"

        lines = "\n".join(fmt_line(i) for i in idxs)
        focus_line = f"FOKUS MOMEN YANG DIMINTA: {prompt}\n" if prompt else ""
        user = (
            f"{focus_line}Durasi tiap klip harus {lo}-{hi} detik. Pilih maksimal {per_win} klip terbaik dari bagian ini.\n"
            f"Nomor baris valid: {idxs[0]} sampai {idxs[-1]}.\n\nTRANSKRIP:\n{lines}"
        )
        emit("progress", stage="detect", pct=round(wi * 100 / len(wins), 1),
             detail=f"AI membaca transkrip bagian {wi + 1} dari {len(wins)}" if len(wins) > 1 else None)
        try:
            remaining = max(4.0, AI_BUDGET_S - (time.time() - t0))
            raw = chat(provider, model, key, sys_prompt, user, job,
                       timeout_s=min(AI_CALL_TIMEOUT_S, remaining), max_attempts=1, emit=emit)
            data = parse_json(raw)
        except (AuthError, Cancelled):
            raise
        except Exception as e:  # noqa: BLE001  satu bagian gagal: lewati, lanjut bagian lain
            failed.append(str(e))
            emit("log", text=f"Bagian {wi + 1} dari {len(wins)} dilewati: {e}")
            continue
        for c in data.get("clips", []):
            try:
                a, b = int(c["start"]), int(c["end"])
            except (KeyError, TypeError, ValueError):
                continue
            if a < idxs[0] or a > idxs[-1]:
                continue
            b = max(a, min(b, idxs[-1]))
            a, b, start, end = fit_duration(units, a, b, lo, hi, total_dur)
            if end - start < lo * 0.6:
                continue
            sc = {k: max(0, min(100, int(c.get(k, 50) or 50))) for k in ("hook", "flow", "value")}
            base_total = sc["hook"] * 0.4 + sc["flow"] * 0.3 + sc["value"] * 0.3
            heat = _heat_max(heatmap, start, end) if heatmap else 0.0
            total = min(100, round(base_total * 0.80 + heat * 100 * 0.20)) if heat >= 0.60 else round(base_total)

            # Tentukan titik awal momen klimaks (5 dtk) untuk fitur Hook 5 detik di depan
            peak_s = _heatmap_peak_s(heatmap, start, end) if heatmap else None
            if peak_s is None:
                try:
                    pk_idx = int(c["peak"])
                    if a <= pk_idx <= b:
                        peak_s = round(max(start, min(max(start, end - 5.0), units[pk_idx]["s"])), 3)
                except (KeyError, TypeError, ValueError):
                    pass
            if peak_s is None:
                peak_s = round(max(start, min(max(start, end - 5.0), start + (end - start) * 0.62)), 3)

            cands.append({
                "start_s": round(start, 3), "end_s": round(end, 3),
                "peak_s": peak_s, "heat_score": round(heat * 100),
                "score_hook": sc["hook"], "score_flow": sc["flow"], "score_value": sc["value"],
                "score_total": total,
                "hook_title": _clean_title(c.get("title") or units[a]["text"]),
                "reason": (c.get("reason") or "")[:300],
                "segments": [],
            })
    emit("progress", stage="detect", pct=100)
    cands.sort(key=lambda c: c["score_total"], reverse=True)
    chosen = []
    for c in cands:
        if all(c["end_s"] <= o["start_s"] or c["start_s"] >= o["end_s"] for o in chosen):
            chosen.append(c)
        if len(chosen) >= clip_count:
            break
    # lengkapi dari heatmap + transkrip (lokal, <1 dtk) bila AI kurang/timeout
    if len(chosen) < clip_count:
        _local_fill(units, total_dur, lo, hi, clip_count, chosen, heatmap)
    if not chosen:
        if failed and len(failed) == len(wins):
            raise RuntimeError(f"Semua bagian transkrip gagal dibaca AI. Error terakhir: {failed[-1]} "
                               "Coba lagi, atau ganti model/provider di Pengaturan.")
        raise RuntimeError("AI tidak menemukan momen yang cocok. Coba durasi klip lain, deskripsi lain, atau model lain.")
    if failed:
        emit("log", text=f"{len(failed)} dari {len(wins)} bagian transkrip dilewati karena error AI.")
    return chosen


TITLE_RULES = """Gaya wajib: bahasa Indonesia SANTAI sehari-hari, seperti orang bercerita ke teman — BUKAN bahasa baku/formal. Pendek (maksimal 60 karakter), langsung ke inti.
Teknik: pancing penasaran (celah informasi) dan ketegangan dari isi klip yang SEBENARNYA — hal tak terduga, konflik, atau reaksi lucu. Contoh bentuk: "Dia pikir aman, ternyata ...", "Gak nyangka jawabannya begini", "Awalnya santai, tiba-tiba ...".
Aturan ketat: judul HARUS sesuai isi klip. Jangan mengarang fakta, tuduhan, atau konflik yang tidak ada; jangan menyudutkan orang/pihak tertentu tanpa dasar; tanpa hashtag, tanpa emoji."""

TITLE_SYSTEM = f"""Kamu copywriter video pendek. Buat judul hook untuk klip dari transkripnya.
{TITLE_RULES}
Balas HANYA JSON SUPER RINGKAS (tanpa penjelasan): {{"titles":[{{"title":"...","hook":<0-100>,"fit":<0-100>}}, ...5 judul...]}}"""


def _clean_title(text, cap=60):
    """Rapikan judul mentah: potong di batas kata (bukan di tengah kata),
    buang ekor '...' / tanda baca gantung."""
    t = re.sub(r"\s+", " ", str(text or "")).strip()
    t = t.rstrip(" .,!?:;…-")
    if len(t) <= cap:
        return t
    cut = t[:cap].rsplit(" ", 1)[0].rstrip(" .,!?:;…-")
    return cut or t[:cap].rstrip(" .,!?:;…-")


def _chat_retry(provider, model, key, sys_p, user, job, emit=None, tag="AI",
                timeout_s=45, attempts=3):
    """Panggil chat() dengan hormati 'try again in Ns' dari error 429 —
    tunggu selama itu +2 dtk, coba lagi sampai `attempts` kali."""
    last = None
    for att in range(1, attempts + 1):
        try:
            return chat(provider, model, key, sys_p, user, job,
                        timeout_s=timeout_s, max_attempts=1, emit=emit)
        except (AuthError, Cancelled):
            raise
        except Exception as e:  # noqa: BLE001
            last = e
            msg = str(e)
            wait = _retry_after_seconds(msg)
            if wait is None and not _is_rate_limit(msg):
                break
            if att >= attempts:
                break
            w = min(90.0, (wait if wait is not None else 20.0) + 2.0)
            if emit:
                emit("log", text=f"{tag}: kena limit kuota — tunggu {w:.0f} dtk "
                                 f"lalu coba lagi ({att + 1}/{attempts})")
            interruptible_sleep(job, w)
    raise last


def _title_examples_block(examples=""):
    """Contoh judul buatan user dari Pengaturan — AI meniru gayanya."""
    lines = [l.strip() for l in str(examples or "").splitlines() if l.strip()][:10]
    if not lines:
        return ""
    return ("\n\nCONTOH JUDUL BAIK dari pengguna (tiru gaya bahasanya, JANGAN menyalin mentah-mentah):\n"
            + "\n".join(f"- {t[:80]}" for t in lines))


def _pick_best_title(titles):
    """titles: list dict {title,hook,fit} atau string → (judul_terbaik, [opsi terurut])."""
    norm = []
    for t in titles or []:
        if isinstance(t, dict):
            tt = str(t.get("title") or "").strip()[:80]
            if not tt:
                continue
            try:
                hook = max(0, min(100, int(t.get("hook") or 50)))
                fit = max(0, min(100, int(t.get("fit") or 50)))
            except (TypeError, ValueError):
                hook = fit = 50
            norm.append((tt, hook, fit))
        else:
            tt = str(t).strip()[:80]
            if tt:
                norm.append((tt, 50, 50))
    # skor gabungan: daya pancing 45% + kesesuaian isi 55% (isi harus utama)
    norm.sort(key=lambda x: -(x[1] * 0.45 + x[2] * 0.55))
    seen, opts = set(), []
    for tt, _h, _f in norm:
        if tt.lower() not in seen:
            seen.add(tt.lower())
            opts.append(tt)
    return (opts[0] if opts else "", opts)


def regenerate_titles(text, current, provider, model, key, job, hint=None, examples=""):
    if not key:
        raise RuntimeError(f"API key {PROVIDERS[provider]['label']} belum diisi. Buka Pengaturan.")
    if provider == "groq":
        resolved = resolve_groq_model(key, model, job)
        if resolved:
            model = resolved
    user = f"Judul sekarang: {current}\n"
    if hint:
        user += f"Arahan tambahan: {hint}\n"
    user += f"\nTRANSKRIP KLIP:\n{text[:6000]}"
    raw = _chat_retry(provider, model, key, TITLE_SYSTEM + _title_examples_block(examples),
                      user, job, timeout_s=45, attempts=3)
    try:
        titles = parse_json(raw).get("titles", [])
    except Exception:  # noqa: BLE001
        titles = []
    _best, opts = _pick_best_title(titles)
    if not opts:
        raise RuntimeError("AI tidak mengembalikan judul. Coba lagi.")
    return opts[:5]


def _clip_transcript_text(words, start_s, end_s, pad=4.0, cap=1800):
    """Gabung teks kata transkrip dalam rentang klip (untuk pembuatan judul)."""
    parts = []
    for w in words or []:
        try:
            ws, we = float(w.get("s") or 0), float(w.get("e") or 0)
        except (TypeError, ValueError):
            continue
        if ws <= end_s + pad and we >= start_s - pad:
            t = str(w.get("t") or "").strip()
            if t:
                parts.append(t)
    txt = " ".join(parts)
    return txt[:cap] if len(txt) > cap else txt


def title_pass_for_clips(clips, words, provider, model, key, job, emit=None, examples=""):
    """Beri tiap klip 5 opsi judul gaya santai dari AI (dihargai hook vs fit),
    pasang yang terbaik ke hook_title dan semua opsi ke title_options.
    Return jumlah klip yang berhasil diproses. Gagal parsial tidak melempar error."""
    if not key or not clips:
        return 0
    if provider == "groq":
        resolved = resolve_groq_model(key, model, job)
        if resolved:
            model = resolved
    sys_p = TITLE_SYSTEM + _title_examples_block(examples)
    done = 0
    BATCH = 3  # batch kecil agar jawaban muat di limit output token Groq

    def _run_batch(group):
        """Satu batch judul. Return set index-klip yang berhasil dipoles."""
        nonlocal done
        parts = []
        for i, c in enumerate(group):
            txt = _clip_transcript_text(words, float(c.get("start_s") or 0),
                                        float(c.get("end_s") or 0))
            cur = str(c.get("hook_title") or "").strip()
            parts.append(f"KLIP {i} — judul lama: {cur or '(belum ada)'}\nTRANSKRIP:\n{txt or '(kosong)'}")
        user = ("\n\n".join(parts)
                + "\n\nBuat 5 judul untuk SETIAP klip di atas. Balas JSON: "
                  '{"results":[{"i":<nomor klip>,"titles":[{"title":"...","hook":<0-100>,"fit":<0-100>},...5]},...]}')
        raw = _chat_retry(provider, model, key, sys_p, user, job,
                          emit=emit, tag="Judul AI", timeout_s=45, attempts=3)
        data = parse_json(raw)
        results = data.get("results") or data.get("clips") or []
        if isinstance(results, dict):
            results = list(results.values())
        by_i = {}
        for r in results or []:
            if isinstance(r, dict) and r.get("i") is not None:
                by_i[int(r["i"])] = r.get("titles") or []
        ok = set()
        for i, c in enumerate(group):
            titles = by_i.get(i)
            if not titles:
                continue
            best, opts = _pick_best_title(titles)
            if not best:
                continue
            c["hook_title"] = _clean_title(best, 60)
            c["title_options"] = opts[:5]
            done += 1
            ok.add(i)
        return ok

    groups = [clips[i:i + BATCH] for i in range(0, len(clips), BATCH)]
    pending = list(groups)
    for sweep in (1, 2):
        still = []
        for g in pending:
            if emit:
                emit("progress", stage="detect", pct=100,
                     detail=f"Memoles judul AI · {done}/{len(clips)} klip")
            try:
                _run_batch(g)
            except (AuthError, Cancelled):
                raise
            except Exception as e:  # noqa: BLE001
                if emit:
                    emit("log", text=f"Judul AI batch gagal: {e}")
                still.append(g)
            interruptible_sleep(job, 6)  # jeda kecil antar batch — hemat kuota OTPM per menit
        pending = still
        if not pending:
            break
        if sweep == 1 and emit:
            emit("log", text=f"{sum(len(g) for g in pending)} klip judul belum "
                             f"terpoles — tunggu 30 dtk lalu coba lagi (kuota mungkin longgar).")
        if sweep == 1:
            interruptible_sleep(job, 30)
    # Klip yang tetap gagal dipoles ditandai — judul mentah tidak boleh jadi final
    for c in clips:
        if not c.get("title_options"):
            c["title_pending"] = True
    if emit:
        left = sum(1 for c in clips if c.get("title_pending"))
        if left:
            emit("log", text=f"{left} klip judul belum sempat dipoles AI — "
                             f"bisa dipoles ulang manual di halaman Edit.")
    return done
