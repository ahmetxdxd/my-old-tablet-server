package com.mytabletserver.panel;

import android.app.Activity;
import android.content.Context;
import android.content.Intent;
import android.content.IntentFilter;
import android.content.SharedPreferences;
import android.graphics.Color;
import android.media.MediaPlayer;
import android.os.BatteryManager;
import android.os.Bundle;
import android.os.Handler;
import android.text.format.DateFormat;
import android.view.Gravity;
import android.view.MotionEvent;
import android.view.View;
import android.view.WindowManager;
import android.widget.FrameLayout;
import android.widget.LinearLayout;
import android.widget.TextView;
import android.widget.VideoView;
import java.io.File;
import java.util.Date;
import java.util.Locale;

/**
 * Ambient screensaver: loops one mp4 muted and stretched over the whole screen, with a clock, the date
 * and the battery level on top. Any touch closes it. Started and stopped through the bridge.
 *
 * VideoView (a SurfaceView underneath) is used rather than TextureView + MediaPlayer: it is the most
 * widely tested path on API 16-19, and the overlay views simply draw above its surface. VideoView
 * keeps the aspect ratio by itself, so the small subclass below makes it fill the screen instead.
 */
public class ScreensaverActivity extends Activity {
    static final String EXTRA_PATH = "path";
    static final String OPT_CLOCK = "clock";
    static final String OPT_DATE = "date";
    static final String OPT_BATTERY = "battery";

    private static final String PREFS = "screensaver";
    private static final long TICK_MS = 1000;

    private static volatile ScreensaverActivity current;

    private final Handler handler = new Handler();
    private StretchVideoView video;
    private TextView clockView;
    private TextView dateView;
    private TextView batteryView;
    private String path;

    private final Runnable tick = new Runnable() {
        @Override public void run() {
            refreshOverlay();
            handler.postDelayed(this, TICK_MS);
        }
    };

    // ---- called from the bridge (any thread) ----------------------------------------------
    static void open(Context context, String videoPath) {
        Intent intent = new Intent(context, ScreensaverActivity.class);
        intent.putExtra(EXTRA_PATH, videoPath);
        intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK | Intent.FLAG_ACTIVITY_CLEAR_TOP);
        context.startActivity(intent);
    }

    static void close() {
        final ScreensaverActivity screen = current;
        if (screen == null) return;
        screen.runOnUiThread(new Runnable() {
            @Override public void run() {
                screen.finish();
            }
        });
    }

    static boolean option(Context context, String name) {
        return prefs(context).getBoolean(name, true);
    }

    static void setOption(Context context, String name, boolean value) {
        prefs(context).edit().putBoolean(name, value).commit();
        final ScreensaverActivity screen = current;
        if (screen == null) return;
        screen.runOnUiThread(new Runnable() {
            @Override public void run() {
                screen.refreshOverlay();
            }
        });
    }

    /** The reply text after "OK " for screensaver-state. */
    static String state(Context context) {
        ScreensaverActivity screen = current;
        String shown = screen == null ? null : screen.path;
        return BridgeArgs.screensaverState(shown, option(context, OPT_CLOCK), option(context, OPT_BATTERY),
                option(context, OPT_DATE));
    }

    private static SharedPreferences prefs(Context context) {
        return context.getApplicationContext().getSharedPreferences(PREFS, Context.MODE_PRIVATE);
    }

    // ---- activity ------------------------------------------------------------------------------
    @Override protected void onCreate(Bundle state) {
        super.onCreate(state);
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON
                | WindowManager.LayoutParams.FLAG_SHOW_WHEN_LOCKED
                | WindowManager.LayoutParams.FLAG_DISMISS_KEYGUARD
                | WindowManager.LayoutParams.FLAG_TURN_SCREEN_ON);
        buildLayout();
        current = this;
        loadVideo(getIntent().getStringExtra(EXTRA_PATH));
    }

    @Override protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        setIntent(intent);
        loadVideo(intent.getStringExtra(EXTRA_PATH));
    }

    private void buildLayout() {
        FrameLayout root = new FrameLayout(this);
        root.setBackgroundColor(Color.BLACK);
        video = new StretchVideoView(this);
        root.addView(video, new FrameLayout.LayoutParams(FrameLayout.LayoutParams.MATCH_PARENT,
                FrameLayout.LayoutParams.MATCH_PARENT));

        LinearLayout overlay = new LinearLayout(this);
        overlay.setOrientation(LinearLayout.VERTICAL);
        overlay.setPadding(48, 32, 48, 48);
        clockView = overlayText(72);
        dateView = overlayText(24);
        batteryView = overlayText(20);
        overlay.addView(clockView);
        overlay.addView(dateView);
        overlay.addView(batteryView);
        root.addView(overlay, new FrameLayout.LayoutParams(FrameLayout.LayoutParams.WRAP_CONTENT,
                FrameLayout.LayoutParams.WRAP_CONTENT, Gravity.BOTTOM | Gravity.LEFT));
        setContentView(root);
    }

    private TextView overlayText(int sizeSp) {
        TextView view = new TextView(this);
        view.setTextColor(Color.WHITE);
        view.setTextSize(sizeSp);
        view.setShadowLayer(6, 0, 0, Color.BLACK);
        return view;
    }

    private void loadVideo(String videoPath) {
        if (videoPath == null || !new File(videoPath).isFile()) {
            finish();
            return;
        }
        path = videoPath;
        video.setOnPreparedListener(new MediaPlayer.OnPreparedListener() {
            @Override public void onPrepared(MediaPlayer player) {
                player.setLooping(true);
                player.setVolume(0f, 0f);
            }
        });
        video.setOnErrorListener(new MediaPlayer.OnErrorListener() {
            @Override public boolean onError(MediaPlayer player, int what, int extra) {
                return true;   // keep the clock on a black screen rather than Android's error dialog
            }
        });
        video.setVideoPath(videoPath);
        video.start();
    }

    private void refreshOverlay() {
        boolean showClock = option(this, OPT_CLOCK);
        clockView.setVisibility(showClock ? View.VISIBLE : View.GONE);
        dateView.setVisibility(option(this, OPT_DATE) ? View.VISIBLE : View.GONE);
        batteryView.setVisibility(option(this, OPT_BATTERY) ? View.VISIBLE : View.GONE);
        Date now = new Date();
        clockView.setText(new java.text.SimpleDateFormat("HH:mm", Locale.getDefault()).format(now));
        dateView.setText(DateFormat.getLongDateFormat(this).format(now));
        batteryView.setText(batteryText());
    }

    private String batteryText() {
        Intent state = registerReceiver(null, new IntentFilter(Intent.ACTION_BATTERY_CHANGED));
        if (state == null) return "";
        int level = state.getIntExtra(BatteryManager.EXTRA_LEVEL, -1);
        int scale = Math.max(state.getIntExtra(BatteryManager.EXTRA_SCALE, 100), 1);
        int status = state.getIntExtra(BatteryManager.EXTRA_STATUS, 0);
        boolean charging = status == BatteryManager.BATTERY_STATUS_CHARGING
                || status == BatteryManager.BATTERY_STATUS_FULL;
        return "Battery " + (level * 100 / scale) + "%" + (charging ? " (charging)" : "");
    }

    private void hideSystemBars() {
        getWindow().getDecorView().setSystemUiVisibility(View.SYSTEM_UI_FLAG_HIDE_NAVIGATION
                | View.SYSTEM_UI_FLAG_FULLSCREEN | View.SYSTEM_UI_FLAG_IMMERSIVE_STICKY
                | View.SYSTEM_UI_FLAG_LAYOUT_STABLE | View.SYSTEM_UI_FLAG_LAYOUT_HIDE_NAVIGATION
                | View.SYSTEM_UI_FLAG_LAYOUT_FULLSCREEN);
    }

    @Override public void onWindowFocusChanged(boolean hasFocus) {
        super.onWindowFocusChanged(hasFocus);
        if (hasFocus) hideSystemBars();
    }

    @Override public boolean dispatchTouchEvent(MotionEvent event) {
        if (event.getAction() == MotionEvent.ACTION_DOWN) finish();
        return true;
    }

    @Override protected void onResume() {
        super.onResume();
        handler.post(tick);
        if (path != null) video.start();
    }

    @Override protected void onPause() {
        handler.removeCallbacks(tick);
        super.onPause();
    }

    @Override protected void onDestroy() {
        handler.removeCallbacks(tick);
        video.stopPlayback();
        if (current == this) current = null;
        super.onDestroy();
    }

    /** A VideoView that fills its parent instead of keeping the video's aspect ratio. */
    private static final class StretchVideoView extends VideoView {
        StretchVideoView(Context context) {
            super(context);
        }

        @Override protected void onMeasure(int widthSpec, int heightSpec) {
            setMeasuredDimension(getDefaultSize(0, widthSpec), getDefaultSize(0, heightSpec));
        }
    }
}
