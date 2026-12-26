package com.crazyupload.app;

import android.content.ContentResolver;
import android.content.Context;
import android.content.Intent;
import android.database.Cursor;
import android.net.Uri;
import android.provider.OpenableColumns;
import android.util.Base64;

import androidx.activity.result.ActivityResultLauncher;
import androidx.activity.result.contract.ActivityResultContracts;

import com.arthenica.ffmpegkit.FFmpegKit;
import com.arthenica.ffmpegkit.FFmpegKitConfig;
import com.arthenica.ffmpegkit.FFmpegSession;
import com.arthenica.ffmpegkit.FFprobeKit;
import com.arthenica.ffmpegkit.Log;
import com.arthenica.ffmpegkit.MediaInformation;
import com.arthenica.ffmpegkit.MediaInformationSession;
import com.arthenica.ffmpegkit.ReturnCode;
import com.arthenica.ffmpegkit.SessionState;
import com.arthenica.ffmpegkit.Statistics;
import com.arthenica.ffmpegkit.StreamInformation;
import com.getcapacitor.JSArray;
import com.getcapacitor.JSObject;
import com.getcapacitor.Plugin;
import com.getcapacitor.PluginCall;
import com.getcapacitor.PluginMethod;
import com.getcapacitor.annotation.CapacitorPlugin;

import org.json.JSONObject;

import java.io.File;
import java.io.FileOutputStream;
import java.io.InputStream;
import java.io.OutputStream;
import java.nio.charset.StandardCharsets;
import java.util.HashMap;
import java.util.Map;
import java.util.UUID;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.atomic.AtomicLong;

@CapacitorPlugin(name = "KlipkuFfmpeg")
public class KlipkuFfmpegPlugin extends Plugin {

    private final Map<String, FFmpegSession> sessions = new ConcurrentHashMap<>();
    private final Map<String, Statistics> lastStats = new ConcurrentHashMap<>();
    private final AtomicLong statSeq = new AtomicLong();
    private PluginCall pendingPick;
    private ActivityResultLauncher<String[]> pickLauncher;
    private boolean fontsReady = false;

    @Override
    public void load() {
        pickLauncher = bridge.registerForActivityResult(
            new ActivityResultContracts.OpenDocument(),
            this::onPickResult
        );
        new Thread(this::setupFonts).start();
    }

    // ---------- fonts untuk libass (subtitle .ass) ----------

    private void setupFonts() {
        try {
            File outDir = new File(getContext().getFilesDir(), "fonts");
            // outDir.mkdir() supaya fontconfig menemukan direktori walau kosong
            outDir.mkdirs();
            String[] names = getContext().getAssets().list("fonts");
            if (names != null) {
                for (String n : names) {
                    if (!n.toLowerCase().endsWith(".ttf") && !n.toLowerCase().endsWith(".otf")) continue;
                    File dst = new File(outDir, n);
                    if (dst.exists()) continue;
                    try (InputStream in = getContext().getAssets().open("fonts/" + n);
                         OutputStream os = new FileOutputStream(dst)) {
                        byte[] buf = new byte[65536];
                        int r;
                        while ((r = in.read(buf)) > 0) os.write(buf, 0, r);
                    }
                }
            }
            FFmpegKitConfig.setFontDirectory(getContext(), outDir.getAbsolutePath(), null);
            fontsReady = true;
        } catch (Exception ignored) {
        }
    }

    @PluginMethod
    public void setupFonts(PluginCall call) {
        JSObject o = new JSObject();
        o.put("ready", fontsReady);
        o.put("dir", new File(getContext().getFilesDir(), "fonts").getAbsolutePath());
        call.resolve(o);
    }

    // ---------- pemilih file (video/gambar/font) ----------

    @PluginMethod
    public void pickFile(PluginCall call) {
        JSArray mimes = call.getArray("mimes");
        String[] types;
        try {
            types = new String[mimes.length()];
            for (int i = 0; i < mimes.length(); i++) types[i] = mimes.getString(i);
        } catch (Exception e) {
            types = new String[]{"*/*"};
        }
        pendingPick = call;
        pickLauncher.launch(types);
    }

    private void onPickResult(Uri uri) {
        PluginCall call = pendingPick;
        pendingPick = null;
        if (call == null) return;
        if (uri == null) {
            JSObject o = new JSObject();
            o.put("canceled", true);
            call.resolve(o);
            return;
        }
        new Thread(() -> {
            try {
                call.resolve(importUri(uri));
            } catch (Exception e) {
                call.reject("Gagal membaca file: " + e.getMessage());
            }
        }).start();
    }

    private JSObject importUri(Uri uri) throws Exception {
        Context ctx = getContext();
        ContentResolver cr = ctx.getContentResolver();
        String name = "file";
        String mime = cr.getType(uri);
        Cursor c = cr.query(uri, new String[]{OpenableColumns.DISPLAY_NAME}, null, null, null);
        if (c != null) {
            try {
                if (c.moveToFirst()) {
                    int i = c.getColumnIndex(OpenableColumns.DISPLAY_NAME);
                    if (i >= 0) name = c.getString(i);
                }
            } finally {
                c.close();
            }
        }
        String ext = extFor(name, mime);
        File dir = new File(ctx.getFilesDir(), "imports");
        dir.mkdirs();
        File dst = new File(dir, UUID.randomUUID().toString() + ext);
        try (InputStream in = cr.openInputStream(uri);
             OutputStream os = new FileOutputStream(dst)) {
            byte[] buf = new byte[1 << 20];
            int r;
            while ((r = in.read(buf)) > 0) os.write(buf, 0, r);
        }
        JSObject o = new JSObject();
        o.put("name", name);
        o.put("path", dst.getAbsolutePath());
        o.put("size", dst.length());
        o.put("mime", mime == null ? "" : mime);
        return o;
    }

    private String extFor(String name, String mime) {
        int dot = name == null ? -1 : name.lastIndexOf('.');
        if (dot >= 0 && dot < name.length() - 1) return name.substring(dot).toLowerCase();
        if (mime == null) return "";
        if (mime.contains("mp4") || mime.contains("quicktime")) return ".mp4";
        if (mime.contains("webm")) return ".webm";
        if (mime.contains("x-matroska")) return ".mkv";
        if (mime.contains("mpegurl")) return ".m3u8";
        if (mime.contains("png")) return ".png";
        if (mime.contains("jpeg") || mime.contains("jpg")) return ".jpg";
        if (mime.contains("webp")) return ".webp";
        if (mime.contains("ttf")) return ".ttf";
        if (mime.contains("otf")) return ".otf";
        return "";
    }

    // ---------- ffmpeg ----------

    @PluginMethod
    public void exec(PluginCall call) {
        JSArray arr = call.getArray("args");
        if (arr == null) {
            call.reject("args wajib diisi");
            return;
        }
        String[] argv = new String[arr.length() + 1];
        argv[0] = "ffmpeg";
        try {
            for (int i = 0; i < arr.length(); i++) {
                Object v = arr.get(i);
                argv[i + 1] = v == null ? "" : String.valueOf(v);
            }
        } catch (Exception e) {
            call.reject("args tidak valid: " + e.getMessage());
            return;
        }
        String tag = call.getString("tag", "ff" + System.currentTimeMillis());
        FFmpegSession s = FFmpegKit.executeWithArgumentsAsync(
            argv,
            session -> {
                ReturnCode rc = session.getReturnCode();
                JSObject done = new JSObject();
                done.put("tag", tag);
                done.put("sessionId", session.getSessionId());
                done.put("state", session.getState() == null ? "" : session.getState().name());
                done.put("success", rc != null && rc.isValueSuccess());
                done.put("code", rc == null ? -1 : rc.getValue());
                done.put("durationMs", session.getDuration());
                notifyListeners("ffmpegDone", done);
            },
            (Log log) -> {
                // log jarang dibutuhkan UI — teruskan seperlunya
            },
            (Statistics stats) -> {
                lastStats.put(tag, stats);
                if (statSeq.incrementAndGet() % 5 == 0) {
                    JSObject st = new JSObject();
                    st.put("tag", tag);
                    st.put("time", stats.getTime());
                    st.put("size", stats.getSize());
                    st.put("bitrate", stats.getBitrate());
                    st.put("speed", stats.getSpeed());
                    notifyListeners("ffmpegStats", st);
                }
            }
        );
        sessions.put(tag, s);
        JSObject o = new JSObject();
        o.put("tag", tag);
        o.put("sessionId", s.getSessionId());
        call.resolve(o);
    }

    @PluginMethod
    public void status(PluginCall call) {
        String tag = call.getString("tag");
        FFmpegSession s = sessions.get(tag);
        if (s == null) {
            call.reject("session tidak ditemukan: " + tag);
            return;
        }
        JSObject o = new JSObject();
        o.put("state", s.getState() == null ? "" : s.getState().name());
        ReturnCode rc = s.getReturnCode();
        o.put("success", rc != null && rc.isValueSuccess());
        o.put("code", rc == null ? -1 : rc.getValue());
        Statistics st = lastStats.get(tag);
        if (st != null) {
            o.put("time", st.getTime());
            o.put("size", st.getSize());
            o.put("bitrate", st.getBitrate());
            o.put("speed", st.getSpeed());
        }
        call.resolve(o);
    }

    @PluginMethod
    public void cancel(PluginCall call) {
        String tag = call.getString("tag");
        FFmpegSession s = sessions.get(tag);
        if (s != null) FFmpegKit.cancel(s.getSessionId());
        JSObject o = new JSObject();
        o.put("ok", true);
        call.resolve(o);
    }

    // ---------- probe ----------

    @PluginMethod
    public void probe(PluginCall call) {
        String path = call.getString("path");
        if (path == null) {
            call.reject("path wajib diisi");
            return;
        }
        new Thread(() -> {
            try {
                MediaInformationSession mis = FFprobeKit.getMediaInformation(path);
                MediaInformation mi = mis.getMediaInformation();
                JSObject o = new JSObject();
                if (mi == null) {
                    o.put("ok", false);
                    call.resolve(o);
                    return;
                }
                o.put("ok", true);
                o.put("duration", parseDouble(mi.getDuration()));
                o.put("size", parseLong(mi.getSize()));
                o.put("bitrate", parseLong(mi.getBitrate()));
                o.put("format", mi.getFormat() == null ? "" : mi.getFormat());
                JSArray streams = new JSArray();
                if (mi.getStreams() != null) {
                    for (StreamInformation si : mi.getStreams()) {
                        JSObject sj = new JSObject();
                        sj.put("type", si.getType() == null ? "" : si.getType());
                        sj.put("codec", si.getCodec() == null ? "" : si.getCodec());
                        sj.put("width", si.getWidth() == null ? 0 : si.getWidth());
                        sj.put("height", si.getHeight() == null ? 0 : si.getHeight());
                        sj.put("bitrate", si.getBitrate() == null ? "" : si.getBitrate());
                        sj.put("sampleRate", si.getSampleRate() == null ? "" : si.getSampleRate());
                        JSONObject props = si.getAllProperties();
                        if (props != null) {
                            sj.put("avgFrameRate", props.optString("avg_frame_rate", ""));
                            sj.put("rFrameRate", props.optString("r_frame_rate", ""));
                            sj.put("duration", props.optString("duration", ""));
                        }
                        streams.put(sj);
                    }
                }
                o.put("streams", streams);
                call.resolve(o);
            } catch (Exception e) {
                call.reject("probe gagal: " + e.getMessage());
            }
        }).start();
    }

    private double parseDouble(String s) {
        try { return s == null ? 0 : Double.parseDouble(s); } catch (Exception e) { return 0; }
    }

    private long parseLong(String s) {
        try { return s == null ? 0 : Long.parseLong(s); } catch (Exception e) { return 0; }
    }

    // ---------- file helpers ----------

    @PluginMethod
    public void saveBase64(PluginCall call) {
        String name = call.getString("name", "file.bin");
        String data = call.getString("data");
        String sub = call.getString("dir", "exports");
        if (data == null) {
            call.reject("data wajib diisi");
            return;
        }
        new Thread(() -> {
            try {
                File dir = new File(getContext().getFilesDir(), sub);
                dir.mkdirs();
                File dst = new File(dir, name);
                byte[] bytes = Base64.decode(data, Base64.DEFAULT);
                try (FileOutputStream os = new FileOutputStream(dst)) {
                    os.write(bytes);
                }
                JSObject o = new JSObject();
                o.put("path", dst.getAbsolutePath());
                o.put("size", dst.length());
                call.resolve(o);
            } catch (Exception e) {
                call.reject("saveBase64 gagal: " + e.getMessage());
            }
        }).start();
    }

    @PluginMethod
    public void paths(PluginCall call) {
        JSObject o = new JSObject();
        o.put("filesDir", getContext().getFilesDir().getAbsolutePath());
        o.put("cacheDir", getContext().getCacheDir().getAbsolutePath());
        o.put("fontsDir", new File(getContext().getFilesDir(), "fonts").getAbsolutePath());
        o.put("importsDir", new File(getContext().getFilesDir(), "imports").getAbsolutePath());
        o.put("exportsDir", new File(getContext().getFilesDir(), "exports").getAbsolutePath());
        call.resolve(o);
    }

    @PluginMethod
    public void fileExists(PluginCall call) {
        String path = call.getString("path");
        JSObject o = new JSObject();
        o.put("exists", path != null && new File(path).exists());
        call.resolve(o);
    }

    @PluginMethod
    public void deleteFile(PluginCall call) {
        String path = call.getString("path");
        boolean ok = path != null && new File(path).delete();
        JSObject o = new JSObject();
        o.put("ok", ok);
        call.resolve(o);
    }
}
