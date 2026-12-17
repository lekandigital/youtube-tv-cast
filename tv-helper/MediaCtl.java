// Reads and drives the TV's YouTube media session from an adb shell.
//
// Run on the TV (as the shell user, which may control media sessions):
//   CLASSPATH=/data/local/tmp/mediactl.dex app_process /system/bin MediaCtl status
//   ... MediaCtl seek <ms> | play | pause | next | previous
//   ... MediaCtl serve      (reads those commands one per line from stdin,
//                            answers each with one line: no 2 s start-up per call)
//
// Android has no shell command for seeking, and dumpsys doesn't show a video's
// duration. This uses the same binder interfaces MediaController wraps, through
// reflection (they are hidden APIs), so it needs no Context and no app install.
// Prints one line of JSON.

import android.media.MediaMetadata;
import android.media.session.PlaybackState;
import android.os.IBinder;
import android.os.SystemClock;

import java.io.BufferedReader;
import java.io.InputStreamReader;
import java.lang.reflect.Method;
import java.util.List;

public class MediaCtl {
    private static final String CALLER = "com.android.shell";

    public static void main(String[] args) throws Exception {
        String target = System.getProperty("pkg", "com.google.android.youtube.tv");
        if (args.length > 0 && args[0].equals("serve")) {
            BufferedReader in = new BufferedReader(new InputStreamReader(System.in));
            String line;
            while ((line = in.readLine()) != null) {
                line = line.trim();
                if (line.isEmpty()) continue;
                System.out.println(handle(target, line.split("\\s+")));
                System.out.flush();
            }
            return;
        }
        System.out.println(handle(target, args.length > 0 ? args : new String[] {"status"}));
    }

    private static String handle(String target, String[] args) {
        String cmd = args[0];
        try {
            Object controller = findController(target);
            if (controller == null) return "{\"ok\":false,\"error\":\"no media session for " + target + "\"}";
            switch (cmd) {
                case "status":
                    break;
                case "seek":
                    call(controller, "seekTo", Long.parseLong(args[1]));
                    Thread.sleep(150);
                    break;
                case "play":
                case "pause":
                case "next":
                case "previous":
                    call(controller, cmd);
                    Thread.sleep(150);
                    break;
                default:
                    return "{\"ok\":false,\"error\":\"unknown command " + esc(cmd) + "\"}";
            }
            return status(controller);
        } catch (Throwable t) {
            Throwable root = t;
            while (root.getCause() != null) root = root.getCause();
            return "{\"ok\":false,\"error\":\"" + esc(root.getClass().getSimpleName() + ": " + root.getMessage()) + "\"}";
        }
    }

    private static Object findController(String pkg) throws Exception {
        IBinder binder = (IBinder) Class.forName("android.os.ServiceManager")
                .getMethod("getService", String.class).invoke(null, "media_session");
        Object manager = Class.forName("android.media.session.ISessionManager$Stub")
                .getMethod("asInterface", IBinder.class).invoke(null, binder);
        Method getSessions = null;
        for (Method m : manager.getClass().getMethods()) {
            if (m.getName().equals("getSessions")) getSessions = m;
        }
        if (getSessions == null) throw new NoSuchMethodException("getSessions");
        Object[] args = new Object[getSessions.getParameterCount()];
        for (int i = 0; i < args.length; i++) {
            Class<?> type = getSessions.getParameterTypes()[i];
            args[i] = type == int.class ? 0 : null; // (ComponentName null, userId 0)
        }
        Object result = getSessions.invoke(manager, args);
        List<?> tokens = result instanceof List ? (List<?>) result
                : (List<?>) result.getClass().getMethod("getList").invoke(result);
        for (Object token : tokens) {
            Object controller = token.getClass().getMethod("getBinder").invoke(token);
            String owner = (String) controller.getClass().getMethod("getPackageName").invoke(controller);
            if (pkg.equals(owner)) return controller;
        }
        return null;
    }

    /** Calls a transport method, filling the caller-package String argument itself. */
    private static void call(Object controller, String name, Object... values) throws Exception {
        for (Method m : controller.getClass().getMethods()) {
            if (!m.getName().equals(name)) continue;
            Class<?>[] types = m.getParameterTypes();
            int strings = 0;
            for (Class<?> t : types) if (t == String.class) strings++;
            if (types.length - strings != values.length) continue;
            Object[] args = new Object[types.length];
            int next = 0;
            for (int i = 0; i < types.length; i++) {
                args[i] = types[i] == String.class ? CALLER : values[next++];
            }
            m.invoke(controller, args);
            return;
        }
        throw new NoSuchMethodException(name);
    }

    private static String status(Object controller) throws Exception {
        PlaybackState state = (PlaybackState) controller.getClass().getMethod("getPlaybackState").invoke(controller);
        MediaMetadata meta = (MediaMetadata) controller.getClass().getMethod("getMetadata").invoke(controller);
        StringBuilder out = new StringBuilder("{\"ok\":true");
        if (state != null) {
            long position = state.getPosition();
            if (state.getState() == PlaybackState.STATE_PLAYING && state.getLastPositionUpdateTime() > 0) {
                position += (long) ((SystemClock.elapsedRealtime() - state.getLastPositionUpdateTime()) * state.getPlaybackSpeed());
            }
            out.append(",\"state\":").append(state.getState())
               .append(",\"positionMs\":").append(Math.max(0, position))
               .append(",\"speed\":").append(state.getPlaybackSpeed())
               .append(",\"actions\":").append(state.getActions());
        }
        if (meta != null) {
            out.append(",\"durationMs\":").append(meta.getLong(MediaMetadata.METADATA_KEY_DURATION));
            out.append(",\"meta\":{");
            boolean first = true;
            for (String key : meta.keySet()) {
                CharSequence text = meta.getText(key);
                if (text == null) continue;
                if (!first) out.append(',');
                first = false;
                out.append('"').append(esc(key.replace("android.media.metadata.", ""))).append("\":\"").append(esc(text.toString())).append('"');
            }
            out.append('}');
        }
        return out.append('}').toString();
    }

    private static String esc(String s) {
        if (s == null) return "";
        StringBuilder b = new StringBuilder();
        for (char c : s.toCharArray()) {
            if (c == '"' || c == '\\') b.append('\\').append(c);
            else if (c < 0x20) b.append(String.format("\\u%04x", (int) c));
            else b.append(c);
        }
        return b.toString();
    }
}
