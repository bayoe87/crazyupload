import io
p = 'backend/uploader.py'
s = io.open(p, encoding='utf-8').read()

old_start = s.find('def _facebook_name_from_history()')
old_end = s.find('def _headless_dom')
assert old_start > 0 and old_end > old_start

new_fn = '''def _facebook_name_from_history() -> str:
    """Salin History SQLite SEMUA profil Chrome ke temp (hindari lock),
    ambil judul halaman facebook.com terbaru yang berbentuk nama profil."""
    import shutil, sqlite3, tempfile
    for base in _chrome_user_data_dirs():
        profs = [d for d in base.iterdir()
                 if d.is_dir() and (d.name == "Default" or d.name.startswith("Profile "))]
        # Default dulu, lalu Profile 1..N
        profs.sort(key=lambda d: (d.name != "Default", d.name))
        for prof in profs:
            hist = prof / "History"
            if not hist.is_file():
                continue
            tmp = Path(tempfile.gettempdir()) / f"cu-hist-{prof.name.replace(' ', '_')}.db"
            try:
                shutil.copy2(hist, tmp)
                con = sqlite3.connect(str(tmp))
                try:
                    rows = con.execute(
                        "SELECT url, title FROM urls WHERE "
                        "(url LIKE 'https://www.facebook.com/%' OR url LIKE 'https://facebook.com/%' "
                        "OR url LIKE 'https://m.facebook.com/%') "
                        "ORDER BY last_visit_time DESC LIMIT 60").fetchall()
                finally:
                    con.close()
                for url, title in rows:
                    # bersihkan "(12) Nama | Facebook" / "Nama - Facebook" -> Nama
                    t = re.sub(r"\\s+", " ", (title or "")).strip()
                    t = re.sub(r"^\\(\\d+\\)\\s*", "", t)
                    t = re.sub(r"\\s*[-–—|]\\s*(Facebook|Facebook \\(\\d+\\))\\s*$", "", t,
                               flags=re.IGNORECASE).strip()
                    if not t or t.lower() in ("facebook", "log in", "masuk", "notifications"):
                        continue
                    m = re.search(r"facebook\\.com/(?:profile\\.php\\?id=|)([A-Za-z0-9_.\\-]{3,60})", url or "")
                    seg = (m.group(1) if m else "").split("?")[0].lower()
                    bad = {"me", "login", "watch", "groups", "events", "marketplace", "gaming",
                           "help", "policies", "privacy", "terms", "settings", "profile.php",
                           "reel", "reels", "photo", "photo.php", "hashtag", "pages"}
                    if seg and seg not in bad and not seg.isdigit():
                        # URL profil spesifik -> utamakan segmen bila title generik
                        if t.lower() in ("facebook",):
                            return seg[:80]
                        return t[:80]
                    if t.lower() not in ("facebook",):
                        return t[:80]
            except Exception:  # noqa: BLE001
                continue
            finally:
                try:
                    tmp.unlink(missing_ok=True)
                except Exception:  # noqa: BLE001
                    pass
    return ""


'''
s = s[:old_start] + new_fn + s[old_end:]
io.open(p, 'w', encoding='utf-8').write(s)
print('ok')
