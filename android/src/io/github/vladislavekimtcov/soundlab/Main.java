package io.github.vladislavekimtcov.soundlab;

import android.Manifest;
import android.app.Activity;
import android.bluetooth.BluetoothAdapter;
import android.content.BroadcastReceiver;
import android.content.ContentValues;
import android.content.Context;
import android.content.Intent;
import android.content.IntentFilter;
import android.content.pm.ApplicationInfo;
import android.content.pm.PackageManager;
import android.graphics.Color;
import android.graphics.Typeface;
import android.graphics.drawable.GradientDrawable;
import android.media.AudioAttributes;
import android.media.AudioFocusRequest;
import android.media.AudioManager;
import android.media.ToneGenerator;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Environment;
import android.os.Handler;
import android.os.Looper;
import android.os.VibrationEffect;
import android.os.Vibrator;
import android.provider.MediaStore;
import android.util.Base64;
import android.view.Gravity;
import android.view.View;
import android.view.ViewGroup;
import android.view.WindowManager;
import android.widget.Button;
import android.widget.LinearLayout;
import android.widget.ProgressBar;
import android.widget.TextView;

import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.text.SimpleDateFormat;
import java.util.ArrayList;
import java.util.Date;
import java.util.HashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.zip.DataFormatException;
import java.util.zip.Inflater;

/** The conductor: it asks the car for one take after the other, records each, tells the person what to do, and keeps everything in one zip.
 *  What is played and set is the car's business (docs/PROTOCOL.md); nothing is judged here but "loud enough" and "not spoilt". */
public final class Main extends Activity implements Link.Out {
    private enum Now { WAIT, HOME, LEVEL, PLACE, RUN, FINISH, DONE, OTHER, OTHER_RUN }

    private static final String VERSION = "0.1.0";
    private static final int BG = 0xFF0D2236, PANEL = 0xFF14283C, BLUE = 0xFF3FA9F5, GREEN = 0xFF2ECC71, AMBER = 0xFFF5A623, RED = 0xFFFF5A4F, GREY = 0xFF9FB3C8;
    private static final int OTHER_SECS = 60;

    private static final class Take {
        String id, name, pos;
        double secs;
        boolean quick;
        int again;
    }

    private final Handler h = new Handler(Looper.getMainLooper());
    private Link link;
    private boolean car, debug;
    private Now now = Now.WAIT;
    private Mic mic;
    private File dir;
    private Uri zip;
    private int files, cars;
    private final List<Take> plan = new ArrayList<>();
    private final List<Take> todo = new ArrayList<>();
    private int at, total;
    private String placed = "";
    private JSONObject positions = new JSONObject();
    private JSONObject rec;
    private String other = "";
    private final Map<String, StringBuilder> coming = new HashMap<>();
    private AudioFocusRequest focus;

    // the screen
    private TextView head, big, sub, count;
    private ProgressBar bar;
    private LinearLayout buttons;

    // ------------------------------------------------------------ the activity
    @Override protected void onCreate(Bundle b) {
        super.onCreate(b);
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        getWindow().setStatusBarColor(BG);
        getWindow().setNavigationBarColor(BG);
        build();
        registerReceiver(bluetooth, new IntentFilter(BluetoothAdapter.ACTION_STATE_CHANGED));
        debug = (getApplicationInfo().flags & ApplicationInfo.FLAG_DEBUGGABLE) != 0;
        link = new Link(this, debug && getIntent().getBooleanExtra("wire", false));
        if (checkSelfPermission(Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED)
            requestPermissions(new String[] {Manifest.permission.RECORD_AUDIO}, 1);
        waiting("");
    }

    @Override protected void onDestroy() {
        unregisterReceiver(bluetooth);
        h.removeCallbacksAndMessages(null);
        if (mic != null) mic.stop();
        link.close();
        super.onDestroy();
    }

    @Override public void onBackPressed() {
        if (now == Now.RUN || now == Now.LEVEL || now == Now.PLACE || now == Now.OTHER_RUN) stopAll();
        else if (now == Now.OTHER) home("");
        else super.onBackPressed();
    }

    @Override public void onRequestPermissionsResult(int code, String[] p, int[] r) {
        if (now == Now.WAIT) waiting("");
    }

    private final BroadcastReceiver bluetooth = new BroadcastReceiver() {
        @Override public void onReceive(Context c, Intent i) {
            if (now == Now.WAIT) waiting("");
        }
    };

    // ------------------------------------------------------------ looks
    private int dp(double x) {
        return (int) Math.round(x * getResources().getDisplayMetrics().density);
    }

    private TextView text(LinearLayout to, int size, int color, boolean bold) {
        TextView t = new TextView(this);
        t.setTextSize(size);
        t.setTextColor(color);
        t.setGravity(Gravity.CENTER);
        if (bold) t.setTypeface(Typeface.DEFAULT_BOLD);
        t.setPadding(0, dp(6), 0, dp(6));
        to.addView(t, new LinearLayout.LayoutParams(-1, -2));
        return t;
    }

    /** The large line. Debug builds also log it: a test cannot read a screen that never rests. */
    private void big(String t, int color) {
        if (debug && !t.contentEquals(big.getText())) android.util.Log.i("SoundLabUi", now + "|" + head.getText() + "|" + t);
        big.setText(t);
        big.setTextColor(color);
    }

    private void build() {
        LinearLayout all = new LinearLayout(this);
        all.setOrientation(LinearLayout.VERTICAL);
        all.setBackgroundColor(BG);
        all.setPadding(dp(20), dp(20), dp(20), dp(20));
        head = text(all, 18, GREY, true);
        LinearLayout mid = new LinearLayout(this);
        mid.setOrientation(LinearLayout.VERTICAL);
        mid.setGravity(Gravity.CENTER);
        all.addView(mid, new LinearLayout.LayoutParams(-1, 0, 1));
        big = text(mid, 32, Color.WHITE, true);
        sub = text(mid, 20, GREY, false);
        count = text(mid, 64, BLUE, true);
        bar = new ProgressBar(this, null, android.R.attr.progressBarStyleHorizontal);
        bar.setMax(1000);
        mid.addView(bar, new LinearLayout.LayoutParams(-1, dp(24)));
        buttons = new LinearLayout(this);
        buttons.setOrientation(LinearLayout.VERTICAL);
        all.addView(buttons, new LinearLayout.LayoutParams(-1, -2));
        setContentView(all);
    }

    private void show(Now n, String title, String text, int color, String more) {
        now = n;
        h.removeCallbacks(clock);
        head.setText(title);
        big.setText("");
        big(text, color);
        sub.setText(more);
        count.setVisibility(View.GONE);
        bar.setVisibility(View.GONE);
        buttons.removeAllViews();
    }

    private void button(String label, boolean first, final Runnable r) {
        Button b = new Button(this);
        b.setText(label);
        b.setAllCaps(false);
        b.setTextSize(20);
        b.setTextColor(Color.WHITE);
        GradientDrawable d = new GradientDrawable();
        d.setCornerRadius(dp(14));
        d.setColor(first ? 0xFF1F6FB2 : PANEL);
        b.setBackground(d);
        b.setStateListAnimator(null);
        b.setOnClickListener(v -> r.run());
        ViewGroup.MarginLayoutParams p = new LinearLayout.LayoutParams(-1, dp(64));
        p.topMargin = dp(12);
        buttons.addView(b, p);
    }

    /** A countdown on the screen; then is run at 0 (null: nothing). */
    private long clockEnd, clockAll;
    private Runnable clockThen;
    private final Runnable clock = new Runnable() {
        @Override public void run() {
            long left = clockEnd - System.currentTimeMillis();
            count.setText(String.valueOf(Math.max(0, (left + 999) / 1000)));
            bar.setProgress((int) (1000 - 1000 * Math.max(0, left) / Math.max(1, clockAll)));
            if (left > 0) h.postDelayed(this, 100);
            else if (clockThen != null) {
                Runnable r = clockThen;
                clockThen = null;
                r.run();
            }
        }
    };

    private void count(double secs, Runnable then) {
        h.removeCallbacks(clock);
        clockAll = (long) (secs * 1000);
        clockEnd = System.currentTimeMillis() + clockAll;
        clockThen = then;
        count.setVisibility(View.VISIBLE);
        bar.setVisibility(View.VISIBLE);
        clock.run();
    }

    private void waiting(String why) {
        boolean mayRecord = checkSelfPermission(Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED;
        final BluetoothAdapter a = BluetoothAdapter.getDefaultAdapter();
        if (!mayRecord) {
            show(Now.WAIT, "Sound Lab", "Allow the microphone", AMBER, "Without it nothing can be measured.");
            button("Allow", true, () -> {
                if (shouldShowRequestPermissionRationale(Manifest.permission.RECORD_AUDIO)) requestPermissions(new String[] {Manifest.permission.RECORD_AUDIO}, 1);
                else startActivity(new Intent(android.provider.Settings.ACTION_APPLICATION_DETAILS_SETTINGS, Uri.fromParts("package", getPackageName(), null)));
            });
            return;
        }
        if (a != null && !a.isEnabled()) {
            show(Now.WAIT, "Sound Lab", "Turn on Bluetooth", AMBER, why);
            button("Turn on", true, () -> startActivityForResult(new Intent(BluetoothAdapter.ACTION_REQUEST_ENABLE), 2));
        } else show(Now.WAIT, "Sound Lab", "Open Apps > Sound Lab in the car", Color.WHITE, (why.isEmpty() ? "" : why + "\n\n") + "The car finds this phone by itself. They must be paired by Bluetooth.");
        others();
    }

    private void others() {
        button("Measure another player", false, this::pickOther);
        if (dir != null && zip != null) button("Share the last measurement", false, this::share);
    }

    private void home(String why) {
        if (!car) {
            waiting(why);
            return;
        }
        if (!todo.isEmpty()) {
            show(Now.HOME, "Connected to the car", "Go on with step " + (at + 1) + " of " + total + "?", Color.WHITE, why);
            button("Go on", true, () -> place(true));
            button("Finish with what is there", false, this::finishAll);
            return;
        }
        show(Now.HOME, "Connected to the car", "What shall be measured?", Color.WHITE, why.isEmpty() ? "Park. Engine and fan off, windows closed.\nThe radio is on." : why);
        button("Short, " + minutes(true) + " minutes", true, () -> level(true));
        button("Everything, " + minutes(false) + " minutes", false, () -> level(false));
        others();
    }

    private int minutes(boolean quick) {
        double s = 60;
        for (Take t : plan) if (t.quick || !quick) s += t.secs + 4;
        return (int) Math.ceil(s / 60);
    }

    // ------------------------------------------------------------ the car
    @Override public void up() {
        car = true;
        coming.clear();
        hello();
    }

    private void hello() {
        try {
            folder();
            AudioManager am = (AudioManager) getSystemService(AUDIO_SERVICE);
            send(new JSONObject().put("t", "hello").put("name", Build.MODEL).put("app", VERSION).put("session", dir.getName())
                    .put("now", System.currentTimeMillis()).put("raw", Mic.isRaw(am)));
        } catch (JSONException e) {
            throw new IllegalStateException(e);
        }
    }

    @Override public void down() {
        if (!car) return;
        car = false;
        dropTake();
        String why = "The link to the car is gone. It comes back by itself.";
        if (now == Now.OTHER || now == Now.OTHER_RUN || now == Now.DONE) return;
        if (now == Now.FINISH) save("The car was gone before its last file came. It is on the car's card, too.");
        else waiting(why);
    }

    private void send(JSONObject o) {
        note("phone", o);
        link.send(o.toString());
    }

    private void order(String t) {
        try {
            send(new JSONObject().put("t", t));
        } catch (JSONException e) {
            throw new IllegalStateException(e);
        }
    }

    @Override public void line(String s) {
        try {
            JSONObject m = new JSONObject(s);
            String t = m.getString("t");
            if (t.equals("file")) {
                file(m);
                return;
            }
            note("car", m);
            switch (t) {
                case "who": hello(); break;
                case "hello": planFrom(m); break;
                case "state": state(m); break;
                case "rec": record(m); break;
                case "end": ended(m); break;
                case "over": over(m); break;
                case "closed":
                    if (now == Now.FINISH) save(m.optBoolean("restored", true) ? "" : "The car's sound settings are NOT back. Look at the car's Sound menu.");
                    break;
                default: break;                 // level, look, pong, stopped, error: they are in the notes
            }
        } catch (JSONException e) {
            note("phone", null);
            android.util.Log.w("SoundLab", "not understood: " + s, e);
        }
    }

    private void planFrom(JSONObject m) throws JSONException {
        plan.clear();
        JSONArray a = m.getJSONArray("takes");
        for (int i = 0; i < a.length(); i++) {
            JSONObject o = a.getJSONObject(i);
            Take t = new Take();
            t.id = o.getString("id");
            t.name = o.getString("name");
            t.pos = o.getString("pos");
            t.secs = o.getDouble("secs");
            t.quick = o.getInt("quick") != 0;
            plan.add(t);
        }
        positions = m.getJSONObject("positions");
        if (now == Now.WAIT || now == Now.HOME) home("");
    }

    /** What the car shows is shown here, too, while it works for us. */
    private void state(JSONObject m) {
        String s = m.optString("state");
        if (now == Now.RUN && (s.equals("turn") || s.equals("set") || s.equals("open"))) {
            big(m.optString("text"), s.equals("turn") ? AMBER : Color.WHITE);
            sub.setText(m.optString("sub"));
        }
        if (now == Now.LEVEL && s.equals("turn")) big(m.optString("text"), AMBER);
        if (now == Now.LEVEL && m.optInt("vol", -1) >= 0) head.setText("Volume " + m.optInt("vol"));
    }

    private void over(JSONObject m) {
        String why = m.optString("why"), text = m.optString("text");
        dropTake();
        if (why.equals("finish") || now == Now.FINISH) return;
        if (why.equals("idle") && (now == Now.PLACE || now == Now.HOME)) return;       // it put everything back; the next take opens it again
        if (now == Now.RUN || now == Now.LEVEL || now == Now.PLACE) home(text);
    }

    private void file(JSONObject m) throws JSONException {
        String name = m.getString("name").replaceAll("[^A-Za-z0-9_.]", "");
        if (m.getInt("n") == 0) coming.put(name, new StringBuilder());
        StringBuilder b = coming.get(name);
        if (b == null) return;
        b.append(m.getString("data"));
        if (m.getInt("n") + 1 < m.getInt("of")) return;
        coming.remove(name);
        try {
            Inflater z = new Inflater();
            z.setInput(Base64.decode(b.toString(), Base64.DEFAULT));
            ByteArrayOutputStream o = new ByteArrayOutputStream();
            byte[] k = new byte[65536];
            for (int n; !z.finished() && (n = z.inflate(k)) > 0; ) o.write(k, 0, n);
            z.end();
            if (name.equals("session.jsonl")) cars++;
            Store.write(new File(folder(), cars + "_" + name), o.toByteArray());
        } catch (DataFormatException | IllegalArgumentException | IOException e) {
            android.util.Log.w("SoundLab", "file " + name, e);
        }
    }

    // ------------------------------------------------------------ loud enough?
    private double floor, smooth;
    private int heard, good;

    private void level(final boolean quick) {
        todo.clear();
        at = 0;
        placed = "";
        for (Take t : plan) if (t.quick || !quick) todo.add(t);
        for (Take t : todo) t.again = 0;
        total = todo.size();
        show(Now.LEVEL, "Loudness", "Quiet, please", Color.WHITE, "Hold the phone at the driver's headrest.");
        bar.setVisibility(View.VISIBLE);
        button("Go on", true, () -> {
            if (heard < 12) return;             // not before it was heard
            levelOff();
            place(true);
        });
        button("Stop", false, this::stopAll);
        quietPhone();
        floor = 1e9;
        heard = good = 0;
        mic = new Mic(this, null, new Mic.Out() {
            @Override public void on() { }

            @Override public void level(double rms, double peak) {
                if (now != Now.LEVEL) return;
                if (heard < 12) {
                    floor = Math.min(floor, rms);
                    if (++heard == 12) onOff("level", 1);
                    smooth = rms;
                    return;
                }
                heard++;
                smooth += 0.2 * (rms - smooth);
                double over = smooth - floor;
                bar.setProgress((int) Math.max(0, Math.min(1000, over * 20)));
                if (heard < 45) return;         // it fades in
                boolean loud = rms > -14;       // the sweeps are louder than the noise
                big(loud ? "Too loud: turn it down" : over < 25 ? "Too quiet: turn it up" : "Good", loud ? RED : over < 25 ? AMBER : GREEN);
                sub.setText(loud || over < 25 ? "Turn the car's volume knob." : "Leave the volume like this. Press Go on.");
            }

            @Override public void off(String why) {
                if (why != null && now == Now.LEVEL) {
                    order("stop");
                    home(why);
                }
            }
        });
    }

    private void onOff(String t, int on) {
        try {
            send(new JSONObject().put("t", t).put("on", on));
        } catch (JSONException e) {
            throw new IllegalStateException(e);
        }
    }

    private void levelOff() {
        if (mic != null) mic.stop();
        mic = null;
        onOff("level", 0);
        try {
            note("phone", new JSONObject().put("t", "loudness").put("floor_db", floor).put("noise_db", smooth));
        } catch (JSONException e) {
            throw new IllegalStateException(e);
        }
    }

    // ------------------------------------------------------------ one take after the other
    private void place(boolean ask) {
        if (todo.isEmpty()) {
            finishAll();
            return;
        }
        final String pos = todo.get(0).pos;
        if (pos.equals(placed) && !ask) {
            take();
            return;
        }
        boolean moved = !placed.isEmpty() && !pos.equals(placed);
        placed = pos;
        show(Now.PLACE, "Step " + (at + 1) + " of " + total, pos.equals("rest") ? "Phone on the driver's headrest" : "Hold the phone at your head", Color.WHITE,
                positions.optString(pos));
        if (moved) call();
        button("Ready", true, () -> {
            buttons.removeAllViews();
            button("Stop", false, this::stopAll);
            sub.setText(pos.equals("rest") ? "Lay it down now and keep still." : "Start moving it slowly when the noise begins.");
            count(pos.equals("rest") ? 12 : 5, this::take);
        });
        button("Stop", false, this::stopAll);
    }

    private void take() {
        Take t = todo.get(0);
        show(Now.RUN, "Step " + (at + 1) + " of " + total, t.name, Color.WHITE, "");
        button("Stop", false, this::stopAll);
        quietPhone();
        try {
            send(new JSONObject().put("t", "take").put("id", t.id).put("n", at + 1).put("of", total));
        } catch (JSONException e) {
            throw new IllegalStateException(e);
        }
    }

    private void record(final JSONObject m) {
        if (now != Now.RUN || todo.isEmpty() || !todo.get(0).id.equals(m.optString("id"))) {
            order("norec");
            return;
        }
        dropTake();
        rec = m;
        final File f = new File(folder(), String.format(Locale.ROOT, "%02d_%s.wav", ++files, m.optString("id").replaceAll("[^a-z0-9_]", "")));
        final Mic[] me = new Mic[1];
        me[0] = mic = new Mic(this, f, new Mic.Out() {
            @Override public void on() {
                if (mic != me[0]) return;
                order("recording");
                big(todo.get(0).name, Color.WHITE);
                sub.setText("Quiet, please");
                count(todo.get(0).secs + 1.5, null);
            }

            @Override public void level(double rms, double peak) { }

            @Override public void off(String why) {
                if (mic != me[0]) {                             // it was given up
                    if (!f.delete()) android.util.Log.w("SoundLab", "not deleted: " + f);
                    return;
                }
                mic = null;
                if (why != null) {
                    order("stop");
                    home(why);
                } else taken(me[0]);
            }
        });
    }

    private void ended(final JSONObject m) {
        if (mic == null || rec == null) return;
        rec = m;
        final Mic k = mic;
        h.postDelayed(k::stop, 300);
    }

    private void taken(Mic k) {
        Take t = todo.get(0);
        boolean spoilt = rec.optBoolean("disturbed") || k.samples < t.secs * Mic.RATE;
        try {
            JSONObject r = k.result().put("id", t.id).put("pos", t.pos).put("spoilt", spoilt).put("car", rec);
            Store.append(new File(folder(), "takes.jsonl"), r.toString());
        } catch (JSONException e) {
            throw new IllegalStateException(e);
        }
        rec = null;
        if (spoilt && t.again++ == 0) {
            take();                                             // the car spoke into it: once more
            return;
        }
        todo.remove(0);
        at++;
        place(false);
    }

    private void dropTake() {
        Mic k = mic;
        mic = null;                                             // its file goes with it
        rec = null;
        if (k != null) k.stop();
    }

    private void stopAll() {
        boolean own = now == Now.OTHER_RUN;
        dropTake();
        if (own) {
            home("");
            return;
        }
        order("stop");
        home("Stopped. The car puts your settings back.");
    }

    private void finishAll() {
        todo.clear();
        placed = "";
        show(Now.FINISH, "Almost done", "The car puts your settings back", Color.WHITE, "Its notes come over.");
        order("finish");
        h.postDelayed(() -> {
            if (now == Now.FINISH) save("The car did not answer at the end.");
        }, 60000);
        call();
    }

    // ------------------------------------------------------------ another player: a phone by CarPlay, Bluetooth, USB
    private void pickOther() {
        show(Now.OTHER, "Another player", "How does it play in the car?", Color.WHITE, "It needs the test track: a file that sounds like the car's own measurement.");
        for (final String s : new String[] {"CarPlay", "Bluetooth", "USB", "Something else"}) button(s, false, () -> readyOther(s));
        button("Share the test track", true, this::shareTrack);
    }

    private void readyOther(String s) {
        other = s;
        show(Now.OTHER, "Another player: " + s, "Phone on the driver's headrest", Color.WHITE,
                "Same volume as in the measurement. Press Record, then play \"Sound Lab test track\" from its start.");
        button("Record", true, this::recordOther);
        button("Back", false, this::pickOther);
    }

    private void recordOther() {
        show(Now.OTHER_RUN, "Another player: " + other, "Play the test track now", Color.WHITE, "Quiet, please");
        button("It is over", true, () -> {
            if (mic != null) mic.stop();
        });
        button("Stop", false, this::stopAll);
        quietPhone();
        final File f = new File(folder(), String.format(Locale.ROOT, "%02d_other_%s.wav", ++files, other.toLowerCase(Locale.ROOT).replaceAll("[^a-z]", "")));
        final Mic[] me = new Mic[1];
        me[0] = mic = new Mic(this, f, new Mic.Out() {
            @Override public void on() {
                if (mic != me[0]) return;
                count(OTHER_SECS, me[0]::stop);
                if (car) h.postDelayed(() -> order("look"), 15000);     // how the car plays it, while it plays
            }

            @Override public void level(double rms, double peak) { }

            @Override public void off(String why) {
                if (mic != me[0]) {
                    if (!f.delete()) android.util.Log.w("SoundLab", "not deleted: " + f);
                    return;
                }
                mic = null;
                try {
                    Store.append(new File(folder(), "takes.jsonl"), me[0].result().put("id", "track").put("player", other).put("pos", "rest").toString());
                } catch (JSONException e) {
                    throw new IllegalStateException(e);
                }
                save(why == null ? "" : why);
            }
        });
    }

    private void shareTrack() {
        new Thread(() -> {
            Uri u = null;
            try {
                ContentValues v = new ContentValues();
                v.put(MediaStore.MediaColumns.DISPLAY_NAME, "Sound Lab test track.flac");
                v.put(MediaStore.MediaColumns.MIME_TYPE, "audio/flac");
                v.put(MediaStore.MediaColumns.RELATIVE_PATH, Environment.DIRECTORY_DOWNLOADS + "/SoundLab");
                u = getContentResolver().insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI, v);
                if (u == null) throw new IOException("no place in Download");
                try (InputStream i = getAssets().open("soundlab-track.flac"); OutputStream o = getContentResolver().openOutputStream(u)) {
                    byte[] b = new byte[65536];
                    for (int n; (n = i.read(b)) > 0; ) o.write(b, 0, n);
                }
            } catch (IOException e) {
                final String why = e.getMessage();
                h.post(() -> sub.setText(why));
                return;
            }
            final Uri f = u;
            h.post(() -> send(f, "audio/flac"));
        }, "track").start();
    }

    // ------------------------------------------------------------ files
    private File folder() {
        if (dir == null) {
            dir = new File(getFilesDir(), "soundlab-" + new SimpleDateFormat("yyyyMMdd-HHmmss", Locale.ROOT).format(new Date()));
            if (!dir.mkdirs() && !dir.isDirectory()) android.util.Log.w("SoundLab", "no folder " + dir);
        }
        return dir;
    }

    private void note(String who, JSONObject m) {
        if (m == null) return;
        try {
            Store.append(new File(folder(), "talk.jsonl"), new JSONObject().put("at", System.currentTimeMillis()).put("from", who).put("m", m).toString());
        } catch (JSONException e) {
            throw new IllegalStateException(e);
        }
    }

    private void save(final String warn) {
        show(Now.FINISH, "Almost done", "Saving", Color.WHITE, "");
        final File d = folder();
        final Uri old = zip;
        new Thread(() -> {
            Uri u = null;
            String why = "";
            try {
                u = Store.export(this, d, old);
            } catch (IOException | RuntimeException e) {
                why = "Not saved: " + e.getMessage();
            }
            final Uri f = u;
            final String w = why;
            h.post(() -> {
                if (f != null) zip = f;
                show(Now.DONE, "Sound Lab", w.isEmpty() ? "Done" : w, w.isEmpty() ? GREEN : RED,
                        (warn.isEmpty() ? "" : warn + "\n\n") + "Download/SoundLab/" + d.getName() + ".zip\nTake it to the computer.");
                if (f != null) button("Share", true, this::share);
                button("Measure more", false, () -> home(""));
            });
        }, "save").start();
    }

    private void share() {
        send(zip, "application/zip");
    }

    private void send(Uri u, String type) {
        startActivity(Intent.createChooser(new Intent(Intent.ACTION_SEND).setType(type).putExtra(Intent.EXTRA_STREAM, u)
                .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION), null));
    }

    // ------------------------------------------------------------ the phone itself
    /** Its own sounds wait: while an app has this focus Android holds notification sounds back. */
    private void quietPhone() {
        if (focus != null) return;
        focus = new AudioFocusRequest.Builder(AudioManager.AUDIOFOCUS_GAIN_TRANSIENT_EXCLUSIVE)
                .setAudioAttributes(new AudioAttributes.Builder().setUsage(AudioAttributes.USAGE_MEDIA).build()).build();
        ((AudioManager) getSystemService(AUDIO_SERVICE)).requestAudioFocus(focus);
    }

    /** "Come here": the person is not looking at the phone. */
    private void call() {
        Vibrator v = (Vibrator) getSystemService(VIBRATOR_SERVICE);
        if (v != null) v.vibrate(VibrationEffect.createWaveform(new long[] {0, 300, 200, 300}, -1));
        try {
            final ToneGenerator g = new ToneGenerator(AudioManager.STREAM_MUSIC, 80);
            g.startTone(ToneGenerator.TONE_PROP_BEEP2, 400);
            h.postDelayed(g::release, 1000);
        } catch (RuntimeException e) {
            android.util.Log.w("SoundLab", "no tone", e);
        }
    }
}
