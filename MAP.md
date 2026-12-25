# MAP.md — PetaKode CRAZY UPLOAD

Peta referensi bernomor dari ujung ke ujung. Sebut nomor bagiannya
(mis. "4.3") saat meminta perubahan — file & fungsi yang disentuh
sudah terpetakan di sini.

**Struktur utama:**
- `ui/` — tampilan (HTML + CSS + JS), `index.html` = semua halaman,
  `app.js` = semua logika UI, `style.css` = tema.
- `backend/` — server FastAPI (`server.py`) + modul proses.
- `electron/` — wrapper desktop (menjalankan backend Python).
- `subfx/` — engine subtitle baru (prototype, terpisah).
- Database: `%APPDATA%/Klipku/klipku.db` (SQLite, skema di `backend/schema.sql`).

---

## 1. Tampilan Utama & Navigasi

### 1.1 Sidebar menu kiri
- **Nama di layar:** menu navigasi kiri (Buat, Proses, Riwayat, Edit, Jadwal, Pengaturan)
- **File:** `ui/index.html` baris 17–77 (`<nav class="side">`), logika pindah halaman di `ui/app.js` fungsi `show()` (~baris 141)
- **Fungsi:** mengatur halaman mana yang tampil; tambah/hapus menu = ubah `data-view` di index.html + handler di app.js.

### 1.2 Logo & nama aplikasi "CRAZY UPLOAD"
- **Nama di layar:** logo GIF + tulisan brand di atas sidebar
- **File:** `ui/index.html` baris 18–21, aset `ui/assets/logo-crazy.gif`
- **Fungsi:** branding; ganti logo = timpa file asetnya.

### 1.3 Tombol tema (Dark / Glass / Gold / Emerald / Cobalt / Crimson)
- **Nama di layar:** deretan tombol tema di bawah sidebar
- **File:** `ui/index.html` baris 68–73 (`data-theme`), `ui/style.css` (variabel `--bg`, `--accent`, dll per `[data-theme]`), logika di `ui/app.js` (handler `data-theme`)
- **Fungsi:** mengganti palet warna seluruh aplikasi; tambah tema = tambah blok `[data-theme="x"]` di style.css + tombol di index.html.

### 1.4 Indikator progres di menu "Proses"
- **Nama di layar:** badge kecil `nav-proc-prog` di samping menu Proses
- **File:** `ui/index.html` baris 26, `ui/app.js` `syncProcProgress()` (~baris 238)
- **Fungsi:** menampilkan % proses clipping berjalan tanpa buka halaman Proses.

### 1.5 Tombol "Pekerjaan aktif" (melayang)
- **Nama di layar:** tombol `active-job` yang muncul saat ada proses berjalan
- **File:** `ui/index.html` baris 46–55, `ui/app.js` (update status job aktif)
- **Fungsi:** shortcut kembali ke proses yang sedang berjalan.

---

## 2. Input & Pratinjau Link YouTube

### 2.1 Halaman "Buat" — kolom input link
- **Nama di layar:** halaman Buat, textarea/tempat paste link YouTube (bisa multi-link)
- **File:** `ui/index.html` `view-create` (baris 81–392), logika `ui/app.js` `parseUrlLines()` (~388), `updateMultilinkUi()` (~401)
- **Fungsi:** menerima satu/banyak URL video YouTube sebagai sumber clipping.

### 2.2 Riwayat link yang pernah dipakai
- **Nama di layar:** daftar link terakhir + tombol dismiss
- **File:** `ui/index.html` (bagian recent links di view-create), `ui/app.js` `loadRecentLinks()` (~479), `dismissLinkLocal()` (~474)
- **Backend:** `GET /videos/recent-links`, `POST /videos/recent-links/dismiss` di `backend/server.py` (~baris 895–910)
- **Fungsi:** memudahkan input ulang video yang sama; simpan di DB.

### 2.3 Peringatan video duplikat
- **Nama di layar:** banner "video ini pernah di-clipping"
- **File:** `ui/app.js` `checkVideoHistory()` (~541), `showDupBanner()` (~529), `openDupModal()` (~1297)
- **Backend:** `GET /videos/check-history` (`backend/server.py` ~861)
- **Fungsi:** mencegah clipping ulang video yang sama.

### 2.4 Pratinjau streaming video (player YouTube di aplikasi)
- **Nama di layar:** kartu preview video + thumbnail yang bisa diputar
- **File:** `ui/app.js` `fetchPreview()` (~560), `renderPvCards()` (~599), `activatePvCard()` (~659), `thumbChain()` (~681), `showPreviewThumb()` (~704)
- **Backend:** `GET /yt-preview`, `GET /yt-preview-file/{vid}`, `GET /video/thumbnail`, `GET /preview` di `backend/server.py` (~781–861, ~2743–2808)
- **Fungsi:** menampilkan pratinjau video tanpa membuka browser.

### 2.5 Opsi pemotongan In/Out per link (timecode)
- **Nama di layar:** baris input waktu mulai/selesai di tiap kartu link
- **File:** `ui/app.js` `parseTimecode()` (~1327), `fmtTc()` (~1347), `tcDigitsToSec()` (~1353), `cutRows()`/`cutNewCutRow()`/`cutCollect()` (~1361–1473)
- **Fungsi:** menentukan potongan detik video yang akan di-clipping.

### 2.6 Opsi format output & resolusi di halaman Buat
- **Nama di layar:** pilihan resolusi (1080x1920 dll), format frame, bahasa
- **File:** `ui/index.html` view-create, `ui/app.js` `updateResolutionLabels()` (~749), `resetCreateDefaults()` (~1075)
- **Backend:** `POST /sessions` (`backend/server.py` ~690) membuat sesi clipping
- **Fungisi:** mengumpulkan semua opsi lalu mengirim ke backend.

---

## 3. Proses Clipping & Transkripsi

### 3.1 Halaman "Proses" — daftar sesi & progres live
- **Nama di layar:** halaman Proses dengan bar progres per sesi
- **File:** `ui/index.html` `view-process` (baris 392–448), `ui/app.js` `loadProcess()` (~265), `updateProcNext()` (~190)
- **Backend:** `GET /sessions`, `GET /sessions/{sid}`, `GET /sessions/{sid}/events`, `GET /active` di `backend/server.py` (~1059–1500)
- **Fungsi:** memantau antrean & progres render klip.

### 3.2 Pipeline clipping (unduh → transkrip → deteksi momen → render)
- **Nama di layar:** tidak terlihat langsung — berjalan di background
- **File backend:** `backend/pipeline.py` (orkestrasi), `backend/fetch.py` (unduh yt-dlp), `backend/transcribe.py` + `backend/whisper_local.py` (transkripsi), `backend/detect.py` (pilih momen viral), `backend/proc.py` (util proses)
- **Fungsi:** inti mesin clipping; ubah logika urutan/ambang = edit file-file ini.

### 3.3 Provider AI transkripsi (Groq / Gemini / offline Whisper)
- **Nama di layar:** dropdown mode transkrip di Pengaturan → Transkrip
- **File:** `ui/index.html` `tr-mode`, `tr-model` (~bagian settings), `backend/config.py` `PROVIDERS` (~54), `backend/keys.py` (baca API key)
- **Fungsi:** memilih engine STT; model Groq = `whisper-large-v3`.

### 3.4 Pemotong & daftar klip per sesi (In/Out detail)
- **Nama di layar:** tabel klip hasil deteksi dengan waktu mulai/akhir yang bisa diedit
- **File:** `ui/app.js` `cutRowset()`/`cutTabsRender()`/`cutSyncChip()` (~1524–1660), `ui/index.html` bagian cut rows
- **Backend:** `PATCH /clips/{cid}` (`backend/server.py` ~1688), `GET /clips/{cid}/words` (~2169)
- **Fungsi:** edit manual titik potong tiap klip.

### 3.5 Batalkan / ulangi sesi
- **Nama di layar:** tombol Batal & Coba Lagi di kartu sesi
- **File:** `ui/app.js` (handler di loadProcess), `backend/server.py` `POST /sessions/{sid}/cancel` (~1395), `/retry` (~1401), `/retry-fresh` (~1415), `DELETE /sessions/{sid}` (~1555)
- **Fungsi:** kontrol sesi yang gagal/berjalan.

---

## 4. Workspace Edit & Visual

### 4.1 Halaman "Edit" — daftar klip hasil render
- **Nama di layar:** halaman Edit dengan grid kartu klip + preview video
- **File:** `ui/index.html` `view-edit` & `view-editor` (baris 495–1289), `ui/app.js` (fungsi load editor, render kartu)
- **Backend:** `GET /sessions/{sid}`, `GET /clips/{cid}/video` (~2725), `GET /api/video-file` (~2730)
- **Fungsi:** tempat meninjau & mengedit tiap klip sebelum upload.

### 4.2 Subtitle (gaya, posisi, font)
- **Nama di layar:** panel Subtitle di editor (gaya, ukuran, posisi, warna)
- **File:** `ui/app.js` `subStyleOpts()` (~818), `ui/index.html` `edt-p-sub`
- **Backend:** `backend/captions.py` (`build_ass()` ~223 — generate subtitle ASS), `backend/styles.py`, `GET/POST/PUT/DELETE /caption-styles` (~2574–2608), `GET/POST/DELETE /fonts/custom` (~2625–2666)
- **Fungsi:** mengatur tampilan teks subtitle; gaya disimpan sebagai "caption style".

### 4.3 Template frame 9:16 (bingkai, branding, background)
- **Nama di layar:** panel Format/Template di editor + preset "Template Frame"
- **File:** `ui/index.html` `edt-p-format`, `ui/app.js` (preset editor `ed-preset-*`)
- **Backend:** `backend/render.py` (`overlay_graph()` ~1820 — semua filter/overlay video), `backend/layouts.py`, `backend/pngbox.py`, `GET/POST/DELETE /templates/universal` (~2319–2349), `GET/POST /api/layouts` (~2371–2378), `/layout-editor` (~2358)
- **Fungsi:** mengubah layout 9:16 (crop, latar, kartu channel, logo).

### 4.4 Hook judul & thumbnail
- **Nama di layar:** panel Hook & Thumbnail + generator thumbnail
- **File:** `ui/index.html` `edt-p-hook`, `ui/app.js` (hook editor, `thumbChain`)
- **Backend:** `backend/thumbgen.py`, `POST /edit/generate-hook-title` (~3799), `GET/POST /clips/{cid}/auto-thumbnail` (~2833), `/thumb` & `/thumb-alts` & `/thumb-frame` (~2808–2858), `PUT /clips/{cid}/thumbnail` (~3991), `GET /clips/{cid}/faces` (~3131), `POST /api/edit/detect-faces` (~3601)
- **Fungsi:** membuat hook text & thumbnail klikbait per klip.

### 4.5 Render ulang satu klip / semua klip
- **Nama di layar:** tombol Render di editor
- **File:** `ui/app.js` (handler render), `backend/server.py` `POST /clips/{cid}/render` (~2138), `/render-status` (~2150), `/api/edit/render` (~3645), `/render-progress` (~3640), `POST /sessions/{sid}/render-all` (~1544)
- **Backend render:** `backend/render.py` (grafik FFmpeg), `backend/capcut.py` (gaya CapCut), `backend/brand.py` + `brand_schema.sql` (template brand)
- **Fungsi:** memproduksi file MP4 final per klip.

### 4.6 Simpan/buka sesi edit (draft)
- **Nama di layar:** fitur simpan sesi edit
- **File:** `ui/app.js`, `backend/server.py` `POST /edit/save-session` (~3838), `GET /edit/load-session` (~3868), `GET /edit/session-image/{name}` (~3884), `DELETE /edit/save-session` (~3895)
- **Fungsi:** draft editing tersimpan antar sesi.

### 4.7 Subtitle engine baru (SubFX — prototype)
- **Nama di layar:** belum terintegrasi — folder `subfx/` terpisah
- **File:** `subfx/` (presets JSON, renderer/subfx.js, render.py, preview.html)
- **Fungsi:** prototype renderer subtitle HTML/CSS (pengganti ASS/ffmpeg drawtext di masa depan).

---

## 5. Upload & Penjadwalan Multi-Platform

### 5.1 Halaman "Jadwal & Auto Upload"
- **Nama di layar:** halaman Jadwal — pilih klip, akun tujuan, waktu tayang, caption
- **File:** `ui/index.html` `view-schedule` (baris 1302–1451), `ui/app.js` fungsi `up*` (mulai ~baris 10300: `upLoadQueue`, tabel antrean, dll)
- **Fungsi:** UI utama pengaturan upload terjadwal.

### 5.2 Akun media sosial (YouTube/FB/IG/TikTok)
- **Nama di layar:** kartu akun + status Terhubung/Belum + tombol API/OAuth/Deteksi/Hapus
- **File:** `ui/app.js` (bagian akun di halaman Jadwal), `ui/index.html` view-schedule
- **Backend:** `GET/POST/PUT/DELETE /upload/accounts` (~4044–4095), `GET /api/social-accounts` dkk (~4775–5153), `/upload/meta-status` (~4374)
- **Database:** tabel `upload_accounts` di `backend/schema.sql`/`schedule_schema.sql`
- **Fungsi:** menyimpan kredensial & status koneksi tiap akun.

### 5.3 OAuth & koneksi platform
- **Nama di layar:** tombol "Hubungkan TikTok (OAuth Login Kit)", login YouTube, connect browser FB/IG
- **Backend:** `POST /upload/accounts/{aid}/tiktok-oauth` (~4480-an), `/youtube-oauth` (~4575-an), `/browser-login` (~4641), `/api/social-accounts/connect-browser` (~4876), `/confirm-connect` (~5031), `/{aid}/detect-name` (~5153)
- **File:** `backend/uploader.py` (`_tiktok_access_token`, `_api_display_name`), `backend/server.py` (handler OAuth)
- **Fungsi:** mendapatkan & menyimpan token akses tiap platform.

### 5.4 Penjadwalan massal (bulk schedule) & preset jam
- **Nama di layar:** Section 3 — interval, jeda acak, "Preset Jam Tayang", mode slot harian, tombol Upload Sekarang
- **File:** `ui/index.html` view-schedule (~baris 1330–1420), `ui/app.js` (handler bulk & preset)
- **Backend:** `POST /upload/queue/bulk` (`backend/server.py` ~4158), settings `schedule_presets`
- **Fungsi:** membuat banyak job antrean sekaligus dengan pola jadwal.

### 5.5 Mesin antrean & scheduler background
- **Nama di layar:** tidak terlihat — worker background
- **File:** `backend/scheduler.py` (`tick()`, `_run()`, kuota YouTube 15:00 WIB, retry, progress)
- **Backend upload:** `backend/uploader.py` — `upload_youtube` (resumable + publishAt), `upload_facebook` (Reels 3-tahap), `upload_instagram` (container+poll), `upload_tiktok` (inbox init + chunk + status)
- **Database:** tabel `upload_queue`, `upload_logs` di `backend/schedule_schema.sql`
- **Fungsi:** mengeksekusi upload tepat jadwal; progress 0–100% dilaporkan ke UI.

### 5.6 Tabel "Antrean upload" (status, progress, error, aksi)
- **Nama di layar:** tabel antrean dengan badge status, progress bar, kolom Link/Error, tombol Upload Sekarang/Retry/Hapus
- **File:** `ui/app.js` `upLoadQueue()` & render baris (~baris 10360–10460), `ui/style.css` `#up-queue` (~2286–2320)
- **Backend:** `GET /upload/queue` (~4251), `PATCH /upload/queue/{jid}` (~4286), `POST .../retry` (~4315), `DELETE` (~4335), `POST .../run-now` (~4690), `GET /upload/logs` (~4348), `GET /upload/quota` (~4357)
- **Fungsi:** memantau & mengontrol tiap job upload.

### 5.7 Kredensial Meta (Page ID/IG ID/Token) & status koneksi
- **Nama di layar:** Pengaturan → tab "Media Sosial"
- **File:** `ui/index.html` view-settings (tab media sosial), `ui/app.js` handler `meta-*`
- **Backend:** `GET /upload/meta-status` (~4374), `PUT /settings` (~320) — simpan ke `settings["meta"]` + `%APPDATA%/Klipku/.env`
- **Fungsi:** kredensial Graph API Facebook/Instagram berlapis (akun > settings > .env).

---

## 6. Sistem Lisensi, Update, & Pengaturan

### 6.1 Halaman "Pengaturan" — tab AI pemilih momen
- **Nama di layar:** dropdown provider (Groq/OpenRouter), model, urutan model Groq, contoh judul
- **File:** `ui/index.html` view-settings `st-tabs` (~1451+), `ui/app.js` handler settings
- **Backend:** `GET/PUT /settings` (~271–320), `GET /settings/models/{provider}` (~569), `POST /settings/test-key/{provider}` (~599), `PUT /settings/keys/{provider}` (~410)
- **File kunci:** `backend/config.py` `PROVIDERS` (~54), `backend/keys.py`
- **Fungsi:** konfigurasi API AI untuk deteksi momen & generate judul.

### 6.2 API keys provider AI
- **Nama di layar:** kolom input API key per provider + tombol tes
- **File:** `ui/index.html` `keys`, `ui/app.js`
- **Backend:** `backend/keys.py`, endpoint di 6.1; env `KLIPKU_<PROVIDER>_API_KEY`
- **Fungsi:** menyimpan & memvalidasi API key.

### 6.3 Transkripsi (mode & model STT)
- **Nama di layar:** dropdown mode transkrip + pilih model Whisper lokal
- **File:** `ui/index.html` `tr-mode`, `tr-model`, `tr-models`
- **Backend:** `GET /settings` field transcribe, `backend/transcribe.py`, `backend/whisper_local.py`, `GET/POST/DELETE /models/whisper/{name}` (~489–515)
- **Fungsi:** memilih engine & model speech-to-text.

### 6.4 Font kustom & watermark
- **Nama di layar:** daftar font custom + upload font + pengaturan watermark
- **File:** `ui/index.html` `set-font-*`, watermark section
- **Backend:** `GET/POST/DELETE /fonts/custom` (~2625–2666), `PUT/GET /settings/watermark-image` (~465–489), folder `backend/custom_fonts/`
- **Fungsi:** menambah font & logo watermark untuk subtitle/branding.

### 6.5 Cookies YouTube & update yt-dlp
- **Nama di layar:** pengaturan cookies (browser/manual) + status versi yt-dlp
- **File:** `ui/index.html` `ck-mode`, `ck-browser`
- **Backend:** `PUT/GET/DELETE /settings/cookies` (~422–454), `POST /settings/test-cookies` (~454), `GET /engine/ytdlp` (~515), `POST /engine/update-ytdlp` (~524), `backend/ytdlp_update.py`, `backend/config.py` `COOKIES_FILE`
- **Fungsi:** login YouTube untuk bypass batas & memperbarui downloader.

### 6.6 Update aplikasi (auto-update)
- **Nama di layar:** indikator/status update di Pengaturan
- **File backend:** `backend/app_update.py` (`check()`, `start_download()` — cek GitHub Releases), `backend/server.py` endpoint update, `ui/app.js` handler
- **File desktop:** `electron/main.js` (spawn backend, window, auto-update shell)
- **Fungsi:** memeriksa & mengunduh versi baru dari GitHub repo `bayoe87/crazyupload`.

### 6.7 Folder output & preferensi umum
- **Nama di layar:** pemilih folder hasil render + opsi lain di Pengaturan
- **File:** `ui/index.html` `pick-out`, `ui/app.js`; env `KLIPKU_OUTPUT` di `electron/main.js` (~baris 74); default `E:\!!!Clipper\CRAZY UPLOAD`
- **Backend:** `GET/PUT /settings` (~271–320), `backend/config.py` (`DATA`, `DB_PATH`, `SCHEMA`)
- **Fungsi:** menentukan lokasi file MP4 hasil render disimpan.

### 6.8 Database & file data lokal
- **Nama di layar:** tidak terlihat
- **File:** `backend/db.py` (koneksi SQLite per-thread, WAL), `backend/schema.sql`, `backend/schedule_schema.sql`, `backend/export_schema.sql`, `backend/brand_schema.sql`
- **Lokasi data:** `%APPDATA%/Klipku/` — `klipku.db`, `.env` (kredensial Meta/TikTok, gitignored), `social_accounts.json`, `custom_fonts/`
- **Fungsi:** penyimpanan semua state persisten; tambah tabel = skema SQL + migrasi di `db.py`.

---

## Catatan untuk permintaan perubahan

- **Murni tampilan** → mulai dari `ui/index.html` (struktur) + `ui/style.css` (warna/layout) + `ui/app.js` (logika).
- **Perilaku backend/API** → `backend/server.py` (endpoint) + modul terkait di atas.
- **Ubah backend → wajib sinkronkan ke `engine/backend/`** (lihat AGENTS.md).
- **Jangan menyebut nomor yang tidak ada** — versi UI bisa berubah; jika ragu, sebut nama fitur saja.
