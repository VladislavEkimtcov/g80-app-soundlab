package io.github.vladislavekimtcov.soundlab;

import android.content.Context;
import android.media.AudioFormat;
import android.media.AudioManager;
import android.media.AudioRecord;
import android.media.MediaRecorder;
import android.media.MicrophoneInfo;
import android.media.audiofx.AcousticEchoCanceler;
import android.media.audiofx.AudioEffect;
import android.media.audiofx.AutomaticGainControl;
import android.media.audiofx.NoiseSuppressor;
import android.os.Handler;
import android.os.Looper;
import android.util.Pair;

import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

import java.io.File;
import java.io.IOException;
import java.io.RandomAccessFile;
import java.nio.ByteBuffer;
import java.nio.ByteOrder;

/** One recording: 48 kHz mono 32-bit float WAV from the microphone, with nothing done to it. file null = only listen (the level check). */
final class Mic {
    /** All on the main thread. */
    interface Out {
        /** The first samples are there. */
        void on();
        /** Every 100 ms: the level of these 100 ms and the highest peak so far, dB of full scale. */
        void level(double rms, double peak);
        /** why is null when it was asked to stop. */
        void off(String why);
    }

    static final int RATE = 48000;
    private static final int PIECE = RATE / 10;

    final File file;
    private final Out out;
    private final Handler main = new Handler(Looper.getMainLooper());
    private volatile boolean stop;
    // written by the recording thread, read after off()
    double peak, floor = 1, loud;
    long samples, clipped, startedAt;
    String processing = "";
    JSONArray microphones = new JSONArray();
    private final boolean raw;

    Mic(Context c, File file, Out out) {
        this.file = file;
        this.out = out;
        AudioManager am = (AudioManager) c.getSystemService(Context.AUDIO_SERVICE);
        // VOICE_RECOGNITION is the next best: Android asks phones to keep gain control and noise suppression off there
        raw = isRaw(am);
        new Thread(this::record, "mic").start();
    }

    static boolean isRaw(AudioManager am) {
        return "true".equals(am.getProperty(AudioManager.PROPERTY_SUPPORT_AUDIO_SOURCE_UNPROCESSED));
    }

    void stop() {
        stop = true;
    }

    static double db(double x) {
        return Math.round(200 * Math.log10(Math.max(x, 1e-6))) / 10.0;
    }

    JSONObject result() throws JSONException {
        return new JSONObject().put("file", file == null ? "" : file.getName()).put("samples", samples).put("rate", RATE).put("started_ms", startedAt)
                .put("peak_db", db(peak)).put("floor_db", db(floor)).put("loudest_db", db(loud)).put("clipped", clipped).put("raw", raw)
                .put("processing", processing).put("microphones", microphones);
    }

    private void record() {
        AudioRecord r = null;
        RandomAccessFile w = null;
        String why = null;
        try {
            r = new AudioRecord.Builder()
                    .setAudioSource(raw ? MediaRecorder.AudioSource.UNPROCESSED : MediaRecorder.AudioSource.VOICE_RECOGNITION)
                    .setAudioFormat(new AudioFormat.Builder().setEncoding(AudioFormat.ENCODING_PCM_FLOAT)
                            .setSampleRate(RATE).setChannelMask(AudioFormat.CHANNEL_IN_MONO).build())
                    .setBufferSizeInBytes(RATE * 4 * 2)
                    .build();
            if (!raw) processing = processing(r.getAudioSessionId());
            if (file != null) {
                w = new RandomAccessFile(file, "rw");
                w.setLength(0);
                w.write(header(0));
            }
            r.startRecording();
            if (r.getRecordingState() != AudioRecord.RECORDSTATE_RECORDING) throw new IllegalStateException("another app is using it");
            float[] f = new float[PIECE];
            ByteBuffer b = ByteBuffer.allocate(PIECE * 4).order(ByteOrder.LITTLE_ENDIAN);
            int quiet = 0;
            boolean on = false;
            while (!stop) {
                int n = r.read(f, 0, PIECE, AudioRecord.READ_BLOCKING);
                if (n < 0) throw new IllegalStateException("it stopped (" + n + ")");
                if (n == 0) continue;
                double sum = 0, top = 0;
                b.clear();
                for (int i = 0; i < n; i++) {
                    b.putFloat(f[i]);
                    double x = Math.abs(f[i]);
                    sum += x * x;
                    if (x > top) top = x;
                    if (x >= 0.99) clipped++;
                }
                // a switched-off microphone records exact zeros; a quiet car never does
                quiet = top == 0 ? quiet + n : 0;
                if (quiet > 3 * RATE) throw new IllegalStateException("only silence. Does another app use it?");
                if (w != null) w.write(b.array(), 0, n * 4);
                samples += n;
                final double rms = Math.sqrt(sum / n);
                peak = Math.max(peak, top);
                loud = Math.max(loud, rms);
                if (rms > 0) floor = Math.min(floor, rms);
                if (!on) {
                    on = true;
                    startedAt = System.currentTimeMillis() - n * 1000L / RATE;
                    microphones = describe(r);
                    main.post(out::on);
                }
                final double p = db(peak);
                main.post(() -> out.level(db(rms), p));
            }
        } catch (RuntimeException | IOException | JSONException e) {
            why = "Microphone: " + e.getMessage();
        } finally {
            if (r != null) r.release();
            try {
                if (w != null) {
                    w.seek(0);
                    w.write(header(samples));
                    w.close();
                }
            } catch (IOException e) {
                why = "The recording could not be saved: " + e.getMessage();
            }
        }
        final String end = why;
        main.post(() -> out.off(end));
    }

    /** WAV, format 3 (float). */
    static byte[] header(long samples) {
        int data = (int) (samples * 4);
        ByteBuffer b = ByteBuffer.allocate(58).order(ByteOrder.LITTLE_ENDIAN);
        b.put(new byte[] {'R', 'I', 'F', 'F'}).putInt(50 + data).put(new byte[] {'W', 'A', 'V', 'E', 'f', 'm', 't', ' '}).putInt(18);
        b.putShort((short) 3).putShort((short) 1).putInt(RATE).putInt(RATE * 4).putShort((short) 4).putShort((short) 32).putShort((short) 0);
        b.put(new byte[] {'f', 'a', 'c', 't'}).putInt(4).putInt((int) samples);
        b.put(new byte[] {'d', 'a', 't', 'a'}).putInt(data);
        return b.array();
    }

    /** What the phone says about the microphone in use: some phones know its frequency response. */
    private static JSONArray describe(AudioRecord r) throws JSONException {
        JSONArray all = new JSONArray();
        try {
            for (MicrophoneInfo m : r.getActiveMicrophones()) {
                JSONArray curve = new JSONArray();
                for (Pair<Float, Float> p : m.getFrequencyResponse()) curve.put(new JSONArray().put((double) p.first).put((double) p.second));
                MicrophoneInfo.Coordinate3F at = m.getPosition();
                all.put(new JSONObject().put("name", m.getDescription()).put("location", m.getLocation()).put("directionality", m.getDirectionality())
                        .put("sensitivity_dbfs_at_94", number(m.getSensitivity())).put("max_spl", number(m.getMaxSpl()))
                        .put("position_m", new JSONArray().put(number(at.x)).put(number(at.y)).put(number(at.z))).put("response", curve));
            }
        } catch (IOException e) {
            // it does not tell: the recording is as good without
        }
        return all;
    }

    private static Object number(float x) {
        return Float.isNaN(x) || Float.isInfinite(x) || Math.abs(x) > 1e6 ? JSONObject.NULL : (Object) (double) x;
    }

    /** Switches the phone's own processing off; the names of what stays on. */
    private static String processing(int session) {
        String left = "";
        if (AcousticEchoCanceler.isAvailable()) left += off(AcousticEchoCanceler.create(session), "echoCancellation ");
        if (NoiseSuppressor.isAvailable()) left += off(NoiseSuppressor.create(session), "noiseSuppression ");
        if (AutomaticGainControl.isAvailable()) left += off(AutomaticGainControl.create(session), "autoGainControl ");
        return left.trim();
    }

    private static String off(AudioEffect e, String name) {
        if (e == null) return "";
        e.setEnabled(false);
        return e.getEnabled() ? name : "";
    }
}
