package com.home.pcmonitor;

import android.app.Activity;
import android.content.Context;
import android.content.SharedPreferences;
import android.net.wifi.WifiManager;
import android.os.Bundle;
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

/**
 * PC Monitor: finds the PC by itself (USB cable first, then the Wi-Fi beacon),
 * asks for the pairing code once, then shows the live stats full-screen.
 */
public class MainActivity extends Activity {
    private static final int HTTP_PORT = 8765;
    private static final int BEACON_PORT = 8766;
    private static final String WAITING = "file:///android_asset/waiting.html";

    private enum Screen { WAITING, PAIR, DASH }

    private WebView web;
    private SharedPreferences prefs;
    private volatile boolean running;
    private volatile Screen screen = Screen.WAITING;
    private volatile String shownHost;     // PC the screen is about (null when waiting)
    private volatile boolean recheck;      // set after a new code is typed
    private Thread finder;
    private WifiManager.MulticastLock wifiLock;

    @Override
    protected void onCreate(Bundle saved) {
        super.onCreate(saved);
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        prefs = getSharedPreferences("pcmonitor", MODE_PRIVATE);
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

    /** Called from the pairing page. */
    private class Bridge {
        @JavascriptInterface
        public void saveCode(String code) {
            prefs.edit().putString("code", normalize(code)).apply();
            recheck = true;
        }
    }

    static String normalize(String c) {
        StringBuilder b = new StringBuilder();
        if (c != null) for (char ch : c.toUpperCase().toCharArray()) if (Character.isLetterOrDigit(ch)) b.append(ch);
        return b.toString();
    }

    private String code() { return prefs.getString("code", ""); }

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

    /** Is something listening on the PC Monitor port at this address? */
    private static boolean reachable(String host, int timeoutMs) {
        Socket so = new Socket();
        try {
            so.connect(new InetSocketAddress(host, HTTP_PORT), timeoutMs);
            return true;
        } catch (Exception e) {
            return false;
        } finally {
            try { so.close(); } catch (Exception ignored) { }
        }
    }

    /** Ask the PC whether our code is right: 200 = yes, 403 = wrong code, -1 = no answer. */
    private int hello(String host) {
        HttpURLConnection c = null;
        try {
            c = (HttpURLConnection) new URL("http://" + host + ":" + HTTP_PORT + "/hello?k="
                    + URLEncoder.encode(code(), "UTF-8")).openConnection();
            c.setConnectTimeout(1500);
            c.setReadTimeout(1500);
            return c.getResponseCode();
        } catch (Exception e) {
            return -1;
        } finally {
            if (c != null) c.disconnect();
        }
    }

    private void findLoop() {
        DatagramSocket udp = null;
        int misses = 0, ticks = 0;
        try {
            udp = new DatagramSocket(null);
            udp.setReuseAddress(true);
            udp.setBroadcast(true);
            udp.bind(new InetSocketAddress(BEACON_PORT));
            udp.setSoTimeout(1500);
        } catch (Exception e) {
            udp = null;
        }
        byte[] buf = new byte[256];
        String pcName = "your PC";
        while (running) {
            String found = null;

            // 1) USB cable (adb reverse): works without Wi-Fi and needs no code
            if (reachable("127.0.0.1", 300)) {
                found = "127.0.0.1";
            } else if (udp != null) {
                // 2) Listen for the PC saying "PCMON1 <port> <name>" on the Wi-Fi
                try {
                    DatagramPacket p = new DatagramPacket(buf, buf.length);
                    udp.receive(p);
                    String msg = new String(p.getData(), 0, p.getLength(), "UTF-8");
                    if (msg.startsWith("PCMON1")) {
                        found = p.getAddress().getHostAddress();
                        String[] parts = msg.split(" ", 3);
                        if (parts.length == 3) pcName = parts[2].trim();
                    }
                } catch (SocketTimeoutException ignored) {
                } catch (Exception e) {
                    sleep(1000);
                }
            } else {
                sleep(1500);
            }

            // 3) Keep the current PC while it still answers, even if a beacon was missed
            if (found == null && shownHost != null && reachable(shownHost, 800)) found = shownHost;

            if (found == null) {
                if (shownHost != null && ++misses >= 3) showWaiting();
                continue;
            }
            misses = 0;
            ticks++;
            boolean changed = !found.equals(shownHost);
            // Check the code when the PC changes, after a new code was typed,
            // and every ~10 s on the dashboard (in case the PC's code was reset).
            if (changed || recheck || screen == Screen.WAITING || (screen == Screen.DASH && ticks % 8 == 0)) {
                recheck = false;
                int r = hello(found);
                if (r == 200) {
                    if (changed || screen != Screen.DASH) showDash(found);
                } else if (r == 403) {
                    if (changed || screen != Screen.PAIR || !code().isEmpty()) showPair(found, pcName, !code().isEmpty());
                }
            }
        }
        if (udp != null) udp.close();
    }

    private void showWaiting() {
        shownHost = null;
        screen = Screen.WAITING;
        runOnUiThread(new Runnable() { public void run() { web.loadUrl(WAITING); } });
    }

    private void showDash(final String host) {
        shownHost = host;
        screen = Screen.DASH;
        final String url;
        try {
            url = "http://" + host + ":" + HTTP_PORT + "/?k=" + URLEncoder.encode(code(), "UTF-8");
        } catch (Exception e) { return; }
        runOnUiThread(new Runnable() { public void run() { web.loadUrl(url); } });
    }

    private void showPair(final String host, String name, boolean wrong) {
        shownHost = host;
        screen = Screen.PAIR;
        final String html = asset("pair.html")
                .replace("{{NAME}}", esc(name))
                .replace("{{WRONG}}", wrong ? "block" : "none");
        runOnUiThread(new Runnable() {
            public void run() { web.loadDataWithBaseURL("file:///android_asset/", html, "text/html", "UTF-8", null); }
        });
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
