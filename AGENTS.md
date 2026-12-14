# Aturan Wajib Proyek Klipku (CRAZY UPLOAD)

Aturan ini **wajib** dipatuhi pada setiap tugas ke depan tanpa kecuali.

## 1. Sinkronisasi & Validasi

- Setiap perubahan pada folder `backend/` **harus** disalin/sinkronkan ke `engine/backend/` (engine/ tidak di-track git, jadi salin manual, mis. `cp backend/server.py engine/backend/`).
- Sebelum commit, selalu jalankan validasi sintaks:
  - `node --check ui/app.js`
  - `python -m py_compile backend/server.py backend/pipeline.py` (dan file backend lain yang diubah)
  - `python -m py_compile engine/backend/server.py engine/backend/pipeline.py`

## 2. Git — perintah terpisah

Jalankan perintah git **satu per satu secara terpisah** (jangan digabung dengan `&&` atau `;`):

1. `git add .`
2. `git commit -m "<pesan commit>"` — jika identitas git belum diset, gunakan `git -c user.name="Devin" -c user.email="158243242+devin-ai-integration[bot]@users.noreply.github.com" commit -m "..."` (jangan mengubah git config global).
3. `git push`

## 3. Menjalankan Aplikasi Setelah Push

Setiap kali `git push` selesai, **wajib langsung membuka ulang aplikasi CRAZY UPLOAD**:

1. Tutup sisa proses lama terlebih dahulu:
   - `taskkill /F /IM electron.exe` (abaikan error bila tidak ada proses)
2. Jalankan aplikasi secara **detached** agar jendela aplikasi otomatis muncul dan tetap terbuka (tidak terikat ke shell sesi).
   - **Jangan membuka file `.ps1` secara langsung** (Windows memunculkan dialog "How do you want to open this file?"). Selalu panggil interpreter secara eksplisit:
     - `powershell.exe -ExecutionPolicy Bypass -File <nama_file.ps1>` untuk script PowerShell
     - `cmd.exe /c <nama_file.bat>` untuk batch file
     - `Start-Process npm -ArgumentList 'start'` (atau `Start-Process npm.cmd -ArgumentList 'start' -WorkingDirectory '<root proyek>' -WindowStyle Hidden`) untuk npm start
   - **Penting:** jika environment shell punya `ELECTRON_RUN_AS_NODE=1`, kosongkan dulu agar Electron tidak jalan sebagai Node biasa, mis. `Start-Process cmd -ArgumentList '/c','set ELECTRON_RUN_AS_NODE=&& npm start' -WorkingDirectory '<root proyek>' -WindowStyle Hidden`
3. Jangan menjalankan `npm start` langsung di shell foreground/background biasa — gunakan `Start-Process` detached / perintah eksplisit di atas.

## 4. Catatan Penting: taskkill di Git Bash

`taskkill /F /IM electron.exe` di shell Git Bash **gagal diam-diam** — MSYS mengubah `/F` menjadi `F:/`. Wajib gunakan double slash:

```
taskkill //F //IM electron.exe
```

Selalu verifikasi dengan `tasklist | grep -i electron` setelah kill — pastikan PID berubah (artinya app benar-benar restart dan memuat kode baru).
