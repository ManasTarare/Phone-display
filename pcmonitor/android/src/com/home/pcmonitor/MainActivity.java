package com.home.pcmonitor;

import android.app.Activity;
import android.content.Context;
import android.net.wifi.WifiManager;
import android.os.Bundle;
import android.view.View;
import android.view.WindowManager;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;

import java.net.DatagramPacket;
import java.net.DatagramSocket;
import java.net.InetSocketAddress;
import java.net.Socket;
import java.net.SocketTimeoutException;

/**
 * PC Monitor: finds the laptop by itself (USB first, then the Wi-Fi beacon) and shows its live stats.
 */
public class MainActivity extends Activity {
    private static final int HTTP_PORT = 8765;
    private static final int BEACON_PORT = 8766;
    private static final String WAITING = "file:///android_asset/waiting.html";

    private WebView web;
    private volatile boolean running;
    private volatile String currentHost; // what the WebView is showing (null = waiting page)
    private Thread finder;
    private WifiManager.MulticastLock wifiLock;

    @Override
    protected void onCreate(Bundle saved) {
        super.onCreate(saved);
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        web = new WebView(this);
        web.setBackgroundColor(0xFF0B0F14);
        WebSettings s = web.getSettings();
        s.setJavaScriptEnabled(true);
        s.setDomStorageEnabled(true);
        s.setCacheMode(WebSettings.LOAD_NO_CACHE);
        web.setWebViewClient(new WebViewClient());
        setContentView(web);
        web.loadUrl(WAITING);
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

    /** Is the PC Monitor server answering at this address? */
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

    private void findLoop() {
        DatagramSocket udp = null;
        int misses = 0;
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
        while (running) {
            String found = null;

            // 1) USB cable (adb reverse) - fastest and works without Wi-Fi
            if (reachable("127.0.0.1", 300)) {
                found = "127.0.0.1";
            } else if (udp != null) {
                // 2) Listen for the laptop saying "PCMON1 <port> <name>" on the Wi-Fi
                try {
                    DatagramPacket p = new DatagramPacket(buf, buf.length);
                    udp.receive(p);
                    String msg = new String(p.getData(), 0, p.getLength(), "UTF-8");
                    if (msg.startsWith("PCMON1")) found = p.getAddress().getHostAddress();
                } catch (SocketTimeoutException ignored) {
                } catch (Exception e) {
                    sleep(1000);
                }
            } else {
                sleep(1500);
            }

            // 3) Keep the current PC while it still answers, even if a beacon was missed
            if (found == null && currentHost != null && reachable(currentHost, 800)) {
                found = currentHost;
            }

            if (found != null) {
                misses = 0;
                if (!found.equals(currentHost)) show(found);
            } else if (currentHost != null && ++misses >= 3) {
                show(null);
            }
        }
        if (udp != null) udp.close();
    }

    private void show(final String host) {
        currentHost = host;
        runOnUiThread(new Runnable() {
            public void run() {
                if (host == null) web.loadUrl(WAITING);
                else web.loadUrl("http://" + host + ":" + HTTP_PORT + "/?k=" + Config.KEY);
            }
        });
    }

    private static void sleep(long ms) {
        try { Thread.sleep(ms); } catch (InterruptedException ignored) { }
    }

    @Override
    public void onBackPressed() {
        // Back just leaves the app; no browser-style history.
        moveTaskToBack(true);
    }
}
