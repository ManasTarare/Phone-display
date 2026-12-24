package com.home.pcmonitor;

import android.app.Activity;
import android.content.Context;
import android.content.SharedPreferences;
import android.media.AudioManager;
import android.media.ToneGenerator;
import android.net.ConnectivityManager;
import android.net.Network;
import android.net.NetworkCapabilities;
import android.net.NetworkRequest;
import android.net.wifi.WifiManager;
import android.os.Build;
import android.os.Bundle;
import android.os.VibrationEffect;
import android.os.Vibrator;
import android.view.View;
import android.view.WindowManager;
import android.webkit.JavascriptInterface;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;

import java.io.ByteArrayOutputStream;
import java.io.InputStream;
import java.net.DatagramPacket;
import java.net.DatagramSocket;
import java.net.HttpURLConnection;
import java.net.InetSocketAddress;
import java.net.Socket;
import java.net.SocketTimeoutException;
import java.net.URL;
import java.net.URLEncoder;
import java.security.SecureRandom;
import java.util.HashSet;
import java.util.Set;

/**
 * PC Monitor: finds the PC by itself (USB cable first, then the Wi-Fi beacon).
 * It asks the PC for permission; you press Y on the PC. Then it shows the live stats.
 * Once connected it stays with that PC and never asks another one, until you choose "Another PC".
 */
public class MainActivity extends Activity {
    private static final String USB = "127.0.0.1:8765";   // adb reverse always uses this port on the phone
    private static final int BEACON_PORT = 8766;
    private static final String WAITING = "file:///android_asset/waiting.html";

    private enum Screen { WAITING, ASKING, DENIED, DASH }

    private WebView web;
    private SharedPreferences prefs;
    private volatile boolean running;
    private volatile Screen screen = Screen.WAITING;
    private volatile String shownHost;     // "address:port" of the PC on screen (null when waiting)
    private volatile String shownName = "your PC";
    private volatile String lockedHost;    // the Wi-Fi PC we are connected to: no other PC is asked while this is set
    private volatile String lockedName;
    private final Set<String> refused = new HashSet<>();   // PCs that said no (finder thread only)
    private volatile boolean askAgain;     // "Ask again" tapped after a refusal
    private volatile boolean otherPc;      // "Another PC" tapped
    private Thread finder;
    private WifiManager.MulticastLock wifiLock;
    private ConnectivityManager.NetworkCallback wifiOnly;

    @Override
    protected void onCreate(Bundle saved) {
        super.onCreate(saved);
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        prefs = getSharedPreferences("pcmonitor", MODE_PRIVATE);
        if (prefs.getString("rid", "").isEmpty()) prefs.edit().putString("rid", randomId()).apply();
        web = new WebView(this);
        web.setBackgroundColor(0xFF0B0F14);
        WebSettings s = web.getSettings();
        s.setJavaScriptEnabled(true);
        s.setDomStorageEnabled(true);
        s.setCacheMode(WebSettings.LOAD_NO_CACHE);
        web.setWebViewClient(new WebViewClient());
        web.addJavascriptInterface(new Bridge(), "PCMonitor");
        setContentView(web);
        web.loadUrl(WAITING);
    }

    /** Called from the pages: "Ask again" after a refusal, and buzz/beep for alerts. */
    private class Bridge {
        @JavascriptInterface
        public void retry() { askAgain = true; }

        @JavascriptInterface
        public void another() { otherPc = true; }

        @JavascriptInterface
        public void buzz(int ms) { vibrate(new long[] {0, Math.max(10, Math.min(ms, 1000))}); }

        @JavascriptInterface
        public void alarm() {
            vibrate(new long[] {0, 250, 150, 250});
            try {
                final ToneGenerator t = new ToneGenerator(AudioManager.STREAM_NOTIFICATION, 90);
                t.startTone(ToneGenerator.TONE_PROP_BEEP2, 600);
                web.postDelayed(new Runnable() { public void run() { t.release(); } }, 1000);
            } catch (RuntimeException e) { /* no sound available */ }
        }
    }

    private void vibrate(long[] pattern) {
        Vibrator v = (Vibrator) getSystemService(Context.VIBRATOR_SERVICE);
        if (v == null || !v.hasVibrator()) return;
        if (Build.VERSION.SDK_INT >= 26) v.vibrate(VibrationEffect.createWaveform(pattern, -1));
        else v.vibrate(pattern, -1);
    }

    private static String randomId() {
        byte[] b = new byte[18];
        new SecureRandom().nextBytes(b);
        StringBuilder sb = new StringBuilder();
        for (byte x : b) sb.append(String.format("%02x", x));
        return sb.toString();
    }

    private String token() { return prefs.getString("token", ""); }
    private String rid() { return prefs.getString("rid", ""); }

    private static String phoneName() {
        String m = Build.MANUFACTURER == null ? "" : Build.MANUFACTURER;
        String model = Build.MODEL == null ? "Android phone" : Build.MODEL;
        return model.toLowerCase().startsWith(m.toLowerCase()) ? model : (m.toUpperCase() + " " + model);
    }

    @Override
    protected void onResume() {
        super.onResume();
        hideBars();
        WifiManager wm = (WifiManager) getApplicationContext().getSystemService(Context.WIFI_SERVICE);
        if (wm != null) {
            wifiLock = wm.createMulticastLock("pcmonitor");
            wifiLock.setReferenceCounted(false);
            wifiLock.acquire();
        }
        useWifi();
        running = true;
        finder = new Thread(new Runnable() {
            public void run() { findLoop(); }
        }, "pc-finder");
        finder.start();
    }

    @Override
    protected void onPause() {
        running = false;
        if (finder != null) finder.interrupt();
        if (wifiLock != null && wifiLock.isHeld()) wifiLock.release();
        super.onPause();
        leaveWifi();
    }

    @Override
    public void onWindowFocusChanged(boolean hasFocus) {
        super.onWindowFocusChanged(hasFocus);
        if (hasFocus) hideBars();
    }

    private void hideBars() {
        web.setSystemUiVisibility(View.SYSTEM_UI_FLAG_IMMERSIVE_STICKY
                | View.SYSTEM_UI_FLAG_FULLSCREEN
                | View.SYSTEM_UI_FLAG_HIDE_NAVIGATION
                | View.SYSTEM_UI_FLAG_LAYOUT_STABLE
                | View.SYSTEM_UI_FLAG_LAYOUT_HIDE_NAVIGATION
                | View.SYSTEM_UI_FLAG_LAYOUT_FULLSCREEN);
    }

    /** Is something listening at this "address:port"? */
    private static boolean reachable(String host, int timeoutMs) {
        Socket so = new Socket();
        try {
            int i = host.lastIndexOf(':');
            so.connect(new InetSocketAddress(host.substring(0, i), Integer.parseInt(host.substring(i + 1))), timeoutMs);
            return true;
        } catch (Exception e) {
            return false;
        } finally {
            try { so.close(); } catch (Exception ignored) { }
        }
    }

    private static String enc(String s) {
        try { return URLEncoder.encode(s, "UTF-8"); } catch (Exception e) { return ""; }
    }

    /** GET a small reply from the PC. Returns "<status>\n<body>", or null if no answer. */
    private static String get(String host, String pathAndQuery) {
        HttpURLConnection c = null;
        try {
            c = (HttpURLConnection) new URL("http://" + host + pathAndQuery).openConnection();
            c.setConnectTimeout(1500);
            c.setReadTimeout(1500);
            int code = c.getResponseCode();
            InputStream in = code < 400 ? c.getInputStream() : c.getErrorStream();
            String body = "";
            if (in != null) {
                ByteArrayOutputStream out = new ByteArrayOutputStream();
                byte[] b = new byte[1024];
                int n;
                while ((n = in.read(b)) > 0) out.write(b, 0, n);
                in.close();
                body = out.toString("UTF-8");
            }
            return code + "\n" + body;
        } catch (Exception e) {
            return null;
        } finally {
            if (c != null) c.disconnect();
        }
    }

    private static int status(String reply) {
        if (reply == null) return -1;
        try { return Integer.parseInt(reply.substring(0, reply.indexOf('\n'))); } catch (Exception e) { return -1; }
    }

    /** Tiny JSON field reader, enough for {"state": "...", "token": "..."}. */
    private static String field(String reply, String key) {
        if (reply == null) return "";
        String k = "\"" + key + "\"";
        int i = reply.indexOf(k);
        if (i < 0) return "";
        int a = reply.indexOf('"', reply.indexOf(':', i + k.length()) + 1);
        int b = reply.indexOf('"', a + 1);
        return (a < 0 || b < 0) ? "" : reply.substring(a + 1, b);
    }

    /** Wait up to 1.5 s for a PC saying "PCMON1 <port> <name>". Returns {"address:port", name} or null. */
    private String[] hear(DatagramSocket udp) {
        if (udp == null) { sleep(1500); return null; }
        try {
            DatagramPacket p = new DatagramPacket(new byte[256], 256);
            udp.setSoTimeout(1);                       // drop old messages first: that PC may be taken by now
            try { for (int i = 0; i < 500; i++) udp.receive(p); } catch (SocketTimeoutException ignored) { }
            udp.setSoTimeout(1500);
            p.setLength(256);
            udp.receive(p);
            String[] parts = new String(p.getData(), 0, p.getLength(), "UTF-8").split(" ", 3);
            if (parts.length < 3 || !parts[0].equals("PCMON1")) return null;
            return new String[] { p.getAddress().getHostAddress() + ":" + Integer.parseInt(parts[1]), parts[2].trim() };
        } catch (SocketTimeoutException e) {
            return null;
        } catch (Exception e) {
            sleep(1000);
            return null;
        }
    }

    private void findLoop() {
        DatagramSocket udp = null;
        int misses = 0, usbMisses = 0, ticks = 0;
        try {
            udp = new DatagramSocket(null);
            udp.setReuseAddress(true);
            udp.setBroadcast(true);
            udp.bind(new InetSocketAddress(BEACON_PORT));
        } catch (Exception e) {
            udp = null;
        }
        while (running) {
            if (otherPc) {
                otherPc = false;
                lockedHost = null;
                refused.clear();
                showWaiting();
            }
            if (askAgain) {
                askAgain = false;
                if (shownHost != null) { refused.remove(shownHost); ask(shownHost, shownName); }
            }
            String found = null, name = shownName;

            if (reachable(USB, 800)) {
                // 1) USB cable (adb reverse): works without Wi-Fi and needs no approval
                found = USB;
                name = "your PC";
                usbMisses = 0;
                if (USB.equals(shownHost)) sleep(1200);
            } else if (USB.equals(shownHost) && ++usbMisses < 4) {
                sleep(700);   // one missed check isn't an unplugged cable: don't jump to a Wi-Fi PC
                continue;
            } else if (lockedHost != null) {
                // 2) Connected over Wi-Fi: only this PC, even while it is away. Its address may change, its name doesn't.
                name = lockedName;
                if (reachable(lockedHost, 800)) {
                    found = lockedHost;
                    sleep(1200);
                } else {
                    String[] pc = hear(udp);
                    if (pc != null && pc[1].equals(lockedName)) found = pc[0];
                }
            } else if (screen == Screen.ASKING && !USB.equals(shownHost) && reachable(shownHost, 800)) {
                // 3) One question at a time
                found = shownHost;
            } else {
                // 4) Any PC that is free. PCs with a phone keep quiet.
                String[] pc = hear(udp);
                if (pc != null) {
                    if (refused.contains(pc[0])) { misses = 0; continue; }
                    found = pc[0];
                    name = pc[1];
                }
            }

            if (found == null) {
                if (shownHost != null && ++misses >= 3) {
                    misses = 0;
                    refused.clear();
                    if (lockedHost != null) showLost(); else showWaiting();
                }
                continue;
            }
            misses = 0;
            ticks++;
            boolean changed = !found.equals(shownHost);

            if (screen == Screen.ASKING && !changed) {
                // Waiting for the answer on the PC
                String r = get(found, "/pair/status?id=" + enc(rid()));
                String st = field(r, "state");
                if ("approved".equals(st)) {
                    prefs.edit().putString("token", field(r, "token")).apply();
                    showDash(found, name);
                } else if ("denied".equals(st)) {
                    lockedHost = null;
                    if ("busy".equals(field(r, "why"))) {
                        showWaiting();   // it took another phone: look for a free PC
                    } else {
                        refused.add(found);
                        showMessage(found, name, false);
                    }
                } else if ("unknown".equals(st)) {
                    ask(found, name);  // PC restarted or the request expired: ask again
                }
                sleep(700);
                continue;
            }
            // Check our token when the PC changes, when waiting, and every ~10 s on the dashboard.
            if (changed || screen != Screen.DASH || ticks % 8 == 0) {
                int r = status(get(found, "/hello?k=" + enc(token())));
                if (r == 200) {
                    if (changed || screen != Screen.DASH) showDash(found, name);
                } else if (r == 403) {
                    ask(found, name);
                }
            }
        }
        if (udp != null) udp.close();
    }

    /** The PC is on the Wi-Fi. Android may send everything over mobile data instead (a Wi-Fi with slow or no internet),
     *  and then the PC can't be reached. So this app always uses the Wi-Fi. The USB link keeps working. */
    private void useWifi() {
        final ConnectivityManager cm = (ConnectivityManager) getSystemService(Context.CONNECTIVITY_SERVICE);
        if (cm == null || wifiOnly != null) return;
        wifiOnly = new ConnectivityManager.NetworkCallback() {
            private Network now;
            @Override public void onAvailable(Network n) { now = n; cm.bindProcessToNetwork(n); }
            @Override public void onLost(Network n) { if (n.equals(now)) { now = null; cm.bindProcessToNetwork(null); } }
        };
        try {
            cm.registerNetworkCallback(new NetworkRequest.Builder()
                    .addTransportType(NetworkCapabilities.TRANSPORT_WIFI)
                    .removeCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET).build(), wifiOnly);
        } catch (RuntimeException e) { wifiOnly = null; }
    }

    private void leaveWifi() {
        if (wifiOnly == null) return;
        ConnectivityManager cm = (ConnectivityManager) getSystemService(Context.CONNECTIVITY_SERVICE);
        try { cm.unregisterNetworkCallback(wifiOnly); } catch (RuntimeException ignored) { }
        cm.bindProcessToNetwork(null);
        wifiOnly = null;
    }

    /** Send a pairing request; the PC window then asks which phone to allow. */
    private void ask(String host, String pcName) {
        get(host, "/pair/request?id=" + enc(rid()) + "&name=" + enc(phoneName()));
        showMessage(host, pcName, true);
    }

    private void showWaiting() {
        shownHost = null;
        screen = Screen.WAITING;
        runOnUiThread(new Runnable() { public void run() { web.loadUrl(WAITING); } });
    }

    /** Our PC went away. Keep waiting for it, or let the person choose another one. */
    private void showLost() {
        shownHost = null;
        screen = Screen.WAITING;
        showPage(asset("lost.html").replace("{{NAME}}", esc(lockedName)));
    }

    private void showPage(final String html) {
        runOnUiThread(new Runnable() {
            public void run() { web.loadDataWithBaseURL("file:///android_asset/", html, "text/html", "UTF-8", null); }
        });
    }

    private void showDash(String host, String pcName) {
        shownHost = host;
        shownName = pcName;
        if (!host.equals(USB)) { lockedHost = host; lockedName = pcName; }
        screen = Screen.DASH;
        final String url = "http://" + host + "/?k=" + enc(token());
        runOnUiThread(new Runnable() { public void run() { web.loadUrl(url); } });
    }

    private void showMessage(String host, String pcName, boolean waiting) {
        shownHost = host;
        shownName = pcName;
        screen = waiting ? Screen.ASKING : Screen.DENIED;
        showPage(asset("approve.html")
                .replace("{{NAME}}", esc(pcName))
                .replace("{{WAITING}}", waiting ? "block" : "none")
                .replace("{{DENIED}}", waiting ? "none" : "block"));
    }

    private String asset(String name) {
        try (InputStream in = getAssets().open(name)) {
            ByteArrayOutputStream out = new ByteArrayOutputStream();
            byte[] b = new byte[4096];
            int n;
            while ((n = in.read(b)) > 0) out.write(b, 0, n);
            return out.toString("UTF-8");
        } catch (Exception e) {
            return "<h1>Missing " + name + "</h1>";
        }
    }

    private static String esc(String s) {
        return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace("\"", "&quot;");
    }

    private static void sleep(long ms) {
        try { Thread.sleep(ms); } catch (InterruptedException ignored) { }
    }

    @Override
    public void onBackPressed() {
        moveTaskToBack(true);
    }
}
