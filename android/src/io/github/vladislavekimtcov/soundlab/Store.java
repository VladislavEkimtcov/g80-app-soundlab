package io.github.vladislavekimtcov.soundlab;

import android.content.ContentResolver;
import android.content.ContentValues;
import android.content.Context;
import android.net.Uri;
import android.os.Environment;
import android.provider.MediaStore;

import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.util.zip.ZipEntry;
import java.util.zip.ZipOutputStream;

/** One measurement = one folder in the app's own storage; at its end one zip in Download/SoundLab, where a computer finds it. */
final class Store {
    private Store() {
    }

    static void append(File f, String line) {
        try (FileOutputStream o = new FileOutputStream(f, true)) {
            o.write((line + "\n").getBytes("UTF-8"));
        } catch (IOException e) {
            android.util.Log.w("SoundLab", "not written: " + f, e);
        }
    }

    static void write(File f, byte[] b) throws IOException {
        try (FileOutputStream o = new FileOutputStream(f)) {
            o.write(b);
            o.getFD().sync();
        }
    }

    /** The zip in the public Download folder; old: the one of an earlier save of the same measurement, replaced. */
    static Uri export(Context c, File dir, Uri old) throws IOException {
        ContentResolver r = c.getContentResolver();
        ContentValues v = new ContentValues();
        v.put(MediaStore.MediaColumns.DISPLAY_NAME, dir.getName() + ".zip");
        v.put(MediaStore.MediaColumns.MIME_TYPE, "application/zip");
        v.put(MediaStore.MediaColumns.RELATIVE_PATH, Environment.DIRECTORY_DOWNLOADS + "/SoundLab");
        v.put(MediaStore.MediaColumns.IS_PENDING, 1);
        Uri u = r.insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI, v);
        if (u == null) throw new IOException("no place in Download");
        try (OutputStream o = r.openOutputStream(u); ZipOutputStream z = new ZipOutputStream(o)) {
            z.setLevel(1);
            byte[] b = new byte[65536];
            File[] all = dir.listFiles();
            if (all == null) throw new IOException("nothing was recorded");
            for (File f : all) {
                z.putNextEntry(new ZipEntry(dir.getName() + "/" + f.getName()));
                try (InputStream i = new FileInputStream(f)) {
                    for (int n; (n = i.read(b)) > 0; ) z.write(b, 0, n);
                }
                z.closeEntry();
            }
        } catch (IOException | RuntimeException e) {
            r.delete(u, null, null);
            throw e;
        }
        ContentValues done = new ContentValues();
        done.put(MediaStore.MediaColumns.IS_PENDING, 0);
        r.update(u, done, null, null);
        if (old != null) r.delete(old, null, null);
        return u;
    }
}
