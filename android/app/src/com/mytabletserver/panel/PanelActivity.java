package com.mytabletserver.panel;

import android.app.Activity;
import android.content.Intent;
import android.graphics.Color;
import android.os.Bundle;
import android.os.Handler;
import android.view.Gravity;
import android.view.KeyEvent;
import android.view.View;
import android.view.WindowManager;
import android.webkit.WebChromeClient;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.Button;
import android.widget.LinearLayout;
import android.widget.TextView;

/**
 * Launcher icon: shows the panel server (Python, started by RuntimeService, on 127.0.0.1:5057) in a
 * full screen WebView. While the server is down it keeps retrying and offers to start it, so the
 * tablet can recover without a PC. If the runtime was never installed it says how to do that.
 */
public class PanelActivity extends Activity {
    private static final String URL = "http://127.0.0.1:5057/";
    private static final int RETRY_MS = 4000;
    /** The keyboard and edge swipes bring the system bars back; hide them again after this long. */
    private static final int BARS_MS = 3000;

    private final Handler handler = new Handler();
    private WebView web;
    private View offline;
    private TextView message;
    private boolean failed;
    private boolean shown;
    /** The offline screen is up (it only appears when the server does not answer). */
    private boolean offlineUp;
    /** The panel puts "[vk]" in its title when the volume keys should change pages (panel setting). */
    private boolean volumeKeys;

    private final Runnable hideBars = new Runnable() {
        @Override public void run() {
            if (shown && !failed) hideSystemBars();
        }
    };

    private final Runnable retry = new Runnable() {
        @Override public void run() {
            failed = false;
            web.loadUrl(URL);
        }
    };

    @Override protected void onCreate(Bundle state) {
        super.onCreate(state);
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        startRuntime();

        web = new WebView(this);
        web.getSettings().setJavaScriptEnabled(true);
        // Lets the page know it can reload into the offline screen below when the server goes away
        web.getSettings().setUserAgentString(web.getSettings().getUserAgentString() + " TabletPanelApp");
        web.setBackgroundColor(Color.parseColor("#0b1220"));
        web.setWebViewClient(new WebViewClient() {
            @Override public void onReceivedError(WebView view, int code, String description, String url) {
                failed = true;
                showOffline();
            }

            @Override public void onPageFinished(WebView view, String url) {
                if (!failed) {
                    if (offlineUp) setContentView(web);
                    offlineUp = false;
                    shown = true;
                    hideSystemBars();
                }
            }
        });
        web.setWebChromeClient(new WebChromeClient() {
            @Override public void onReceivedTitle(WebView view, String title) {
                volumeKeys = PanelKeys.wantsVolumeKeys(title);
            }
        });
        getWindow().getDecorView().setOnSystemUiVisibilityChangeListener(
                new View.OnSystemUiVisibilityChangeListener() {
                    @Override public void onSystemUiVisibilityChange(int visibility) {
                        if ((visibility & View.SYSTEM_UI_FLAG_FULLSCREEN) == 0) {
                            handler.removeCallbacks(hideBars);
                            handler.postDelayed(hideBars, BARS_MS);
                        }
                    }
                });
        offline = buildOfflineView();
        // The page usually loads at once: start on the dark WebView instead of flashing the offline screen
        setContentView(web);
        hideSystemBars();
        web.loadUrl(URL);
    }

    private View buildOfflineView() {
        LinearLayout box = new LinearLayout(this);
        box.setOrientation(LinearLayout.VERTICAL);
        box.setGravity(Gravity.CENTER);
        box.setBackgroundColor(Color.parseColor("#0b1220"));

        message = new TextView(this);
        message.setTextColor(Color.parseColor("#e6edf7"));
        message.setTextSize(20);
        message.setGravity(Gravity.CENTER);
        message.setPadding(32, 32, 32, 32);
        message.setText("Connecting to the panel…");
        box.addView(message);

        Button start = new Button(this);
        start.setText("Start server");
        start.setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View v) {
                message.setText(startRuntime() ? "Starting the server…"
                        : "The server is not installed yet.\nOn the PC run: tablet install");
            }
        });
        box.addView(start);

        // With the panel as the home screen this is the way out when the server does not answer
        Button settings = new Button(this);
        settings.setText("Android settings");
        settings.setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View v) {
                startActivity(new Intent(android.provider.Settings.ACTION_SETTINGS));
            }
        });
        box.addView(settings);
        return box;
    }

    private void showOffline() {
        message.setText(RuntimeService.isConfigured(this)
                ? "The panel is not running yet.\nRetrying…"
                : "The server is not installed yet.\nOn the PC run: tablet install");
        setContentView(offline);
        offlineUp = true;
        shown = false;
        volumeKeys = false;
        handler.removeCallbacks(retry);
        handler.postDelayed(retry, RETRY_MS);
    }

    /** Starts RuntimeService when the runtime is installed. Returns false if it is not. */
    private boolean startRuntime() {
        if (!RuntimeService.isConfigured(this)) return false;
        startService(new Intent(this, RuntimeService.class));
        return true;
    }

    private void hideSystemBars() {
        getWindow().getDecorView().setSystemUiVisibility(View.SYSTEM_UI_FLAG_HIDE_NAVIGATION
                | View.SYSTEM_UI_FLAG_FULLSCREEN | View.SYSTEM_UI_FLAG_IMMERSIVE_STICKY
                | View.SYSTEM_UI_FLAG_LAYOUT_STABLE | View.SYSTEM_UI_FLAG_LAYOUT_HIDE_NAVIGATION
                | View.SYSTEM_UI_FLAG_LAYOUT_FULLSCREEN);
    }

    /** Volume keys go to the panel (page change, snooze) while it is on screen and asks for them. */
    @Override public boolean dispatchKeyEvent(KeyEvent event) {
        String which = PanelKeys.direction(event.getKeyCode());
        if (which == null || !shown || failed || !volumeKeys) return super.dispatchKeyEvent(event);
        if (event.getAction() == KeyEvent.ACTION_DOWN && event.getRepeatCount() == 0) {
            web.loadUrl(PanelKeys.script(which));
        }
        return true;
    }

    /** A home screen has nothing behind it: closing it would only load the page again. */
    @Override public void onBackPressed() {
        if (!HomeScreen.enabled(this)) super.onBackPressed();
    }

    @Override public void onWindowFocusChanged(boolean hasFocus) {
        super.onWindowFocusChanged(hasFocus);
        if (hasFocus && !failed) hideSystemBars();
    }

    @Override protected void onDestroy() {
        handler.removeCallbacks(retry);
        handler.removeCallbacks(hideBars);
        web.destroy();
        super.onDestroy();
    }
}
