package io.github.vladislavekimtcov.soundlab;

import android.bluetooth.BluetoothAdapter;
import android.bluetooth.BluetoothServerSocket;
import android.bluetooth.BluetoothSocket;
import android.os.Handler;
import android.os.Looper;

import java.io.BufferedReader;
import java.io.Closeable;
import java.io.IOException;
import java.io.InputStream;
import java.io.InputStreamReader;
import java.io.OutputStream;
import java.net.InetAddress;
import java.net.ServerSocket;
import java.net.Socket;
import java.nio.charset.StandardCharsets;
import java.util.UUID;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

/** The line to the car: this phone offers a Bluetooth serial port, and the car, which it is paired with, connects to it. One car at a time. */
final class Link {
    /** All on the main thread. */
    interface Out {
        void up();
        void line(String s);
        void down();
    }

    private static final UUID SERIAL = UUID.fromString("00001101-0000-1000-8000-00805F9B34FB");
    private static final int DEBUG_PORT = 7180;

    private final Out out;
    private final boolean wire;
    private final Handler main = new Handler(Looper.getMainLooper());
    private final ExecutorService writer = Executors.newSingleThreadExecutor();
    private volatile boolean closed;
    private volatile Closeable server;
    private volatile Closeable peer;
    private volatile OutputStream to;

    /** wire: a TCP port of this device instead of Bluetooth (debug builds in the emulator, which has no Bluetooth). */
    Link(Out out, boolean wire) {
        this.out = out;
        this.wire = wire;
        new Thread(this::run, "link").start();
    }

    void send(final String line) {
        final OutputStream o = to;
        if (o == null) return;
        writer.execute(() -> {
            try {
                o.write((line + "\n").getBytes(StandardCharsets.UTF_8));
                o.flush();
            } catch (IOException e) {
                shut(peer);
            }
        });
    }

    void close() {
        closed = true;
        shut(server);
        shut(peer);
        writer.shutdown();
    }

    private void run() {
        while (!closed) {
            try {
                if (wire) {
                    try (ServerSocket s = new ServerSocket(DEBUG_PORT, 1, InetAddress.getLoopbackAddress())) {
                        server = s;
                        Socket k = s.accept();
                        peer = k;
                        talk(k.getInputStream(), k.getOutputStream());
                    }
                } else {
                    BluetoothAdapter a = BluetoothAdapter.getDefaultAdapter();
                    if (a == null || !a.isEnabled()) throw new IOException("Bluetooth is off");
                    BluetoothSocket k;
                    try (BluetoothServerSocket s = a.listenUsingRfcommWithServiceRecord("Sound Lab", SERIAL)) {
                        server = s;
                        k = s.accept();
                    }
                    peer = k;
                    talk(k.getInputStream(), k.getOutputStream());
                }
            } catch (IOException | SecurityException e) {
                pause();
            } finally {
                shut(peer);
                peer = null;
            }
        }
    }

    private void talk(InputStream in, OutputStream o) {
        to = o;
        main.post(out::up);
        try {
            BufferedReader r = new BufferedReader(new InputStreamReader(in, StandardCharsets.UTF_8));
            for (String s; (s = r.readLine()) != null; ) {
                final String line = s;
                main.post(() -> out.line(line));
            }
        } catch (IOException e) {
            // the car is gone: as at its end
        } finally {
            to = null;
            main.post(out::down);
        }
    }

    private static void pause() {
        try {
            Thread.sleep(1500);
        } catch (InterruptedException e) {
            Thread.currentThread().interrupt();
        }
    }

    private static void shut(Closeable c) {
        try {
            if (c != null) c.close();
        } catch (IOException e) {
            // it is closed either way
        }
    }
}
