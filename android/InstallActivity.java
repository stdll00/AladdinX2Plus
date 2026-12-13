package local.aladdinx2.control.splitinstaller;

import android.app.Activity;
import android.app.PendingIntent;
import android.content.ActivityNotFoundException;
import android.content.Intent;
import android.content.pm.PackageInstaller;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.provider.Settings;
import android.view.View;
import android.widget.Button;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.TextView;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.util.concurrent.Executors;
import java.util.concurrent.ExecutorService;
import org.json.JSONArray;
import org.json.JSONObject;

public final class InstallActivity extends Activity {
    private static final ExecutorService WORK = Executors.newSingleThreadExecutor();
    private TextView status;
    private Button action;
    private Button permission;
    private Button refresh;
    private EditText relayAddress;
    private Relay currentRelay;
    private JSONObject current;
    private boolean working;
    private final android.os.Handler timer = new android.os.Handler();
    private final Runnable update = () -> load();

    @Override
    public void onCreate(Bundle saved) {
        super.onCreate(saved);
        LinearLayout panel = new LinearLayout(this);
        panel.setOrientation(LinearLayout.VERTICAL);
        int pad = (int) (32 * getResources().getDisplayMetrics().density);
        panel.setPadding(pad, pad, pad, pad);
        TextView heading = new TextView(this);
        heading.setText(getApplicationInfo().labelRes);
        heading.setTextSize(26);
        panel.addView(heading);
        status = new TextView(this);
        status.setTextSize(18);
        status.setPadding(0, pad / 2, 0, pad / 2);
        panel.addView(status);
        action = new Button(this);
        action.setVisibility(View.GONE);
        action.setOnClickListener(view -> selected());
        panel.addView(action);
        permission = new Button(this);
        permission.setText("このアプリのインストール許可を開く");
        permission.setVisibility(View.GONE);
        permission.setOnClickListener(view -> openPermission());
        panel.addView(permission);
        relayAddress = new EditText(this);
        relayAddress.setSingleLine(true);
        relayAddress.setHint("中継 URL");
        relayAddress.setText(getPreferences(MODE_PRIVATE).getString("relay", ""));
        panel.addView(relayAddress);
        refresh = new Button(this);
        refresh.setText("接続・更新");
        refresh.setOnClickListener(view -> saveRelay());
        panel.addView(refresh);
        setContentView(panel);
    }

    @Override
    public void onResume() {
        super.onResume();
        load();
    }

    @Override
    protected void onPause() {
        timer.removeCallbacks(update);
        super.onPause();
    }

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        load();
    }

    private void saveRelay() {
        String address = relayAddress.getText().toString().trim();
        try {
            new Relay(address);
        } catch (IOException error) {
            status.setText(error.getMessage());
            return;
        }
        getPreferences(MODE_PRIVATE).edit().putString("relay", address).apply();
        load();
    }

    private void load() {
        if (working) return;
        timer.removeCallbacks(update);
        String address = getPreferences(MODE_PRIVATE).getString("relay", "");
        if (address.isEmpty()) {
            status.setText("コントロールページの中継 URL を入力してください。");
            return;
        }
        refresh.setEnabled(false);
        action.setEnabled(false);
        WORK.execute(() -> {
            try {
                Relay relay = new Relay(address);
                JSONObject job = relay.current();
                boolean allowed = getPackageManager().canRequestPackageInstalls();
                if (job != null && "uploaded".equals(job.optString("status"))) {
                    relay.reportQuietly(job.getString("id"), allowed ? "ready" : "permission", null);
                } else if (job != null && "permission".equals(job.optString("status")) && allowed) {
                    relay.reportQuietly(job.getString("id"), "ready", null);
                }
                runOnUiThread(() -> {
                    if (!working && !isDestroyed()) {
                        currentRelay = relay;
                        render(job, allowed);
                    }
                });
            } catch (Exception error) {
                runOnUiThread(() -> {
                    if (!working && !isDestroyed()) {
                        current = null;
                        refresh.setEnabled(true);
                        action.setVisibility(View.GONE);
                        permission.setVisibility(View.GONE);
                        status.setText("中継と通信できませんでした\n" + error.getMessage());
                    }
                });
            }
        });
    }

    private void render(JSONObject job, boolean allowed) {
        current = job;
        action.setVisibility(View.GONE);
        permission.setVisibility(View.GONE);
        refresh.setEnabled(true);
        if (job == null) {
            status.setText("管理画面で分割 APK を送信してください。");
            return;
        }
        String phase = job.optString("status");
        String title = job.optString("package") + "  ·  " + job.optInt("count") + " ファイル";
        switch (phase) {
            case "uploaded":
            case "ready":
            case "permission":
                status.setText(title + (allowed ? "" : "\n初回は Android がインストールの許可を求める場合があります。"));
                action.setText("インストール");
                if (!allowed) permission.setVisibility(View.VISIBLE);
                action.setVisibility(View.VISIBLE);
                action.setEnabled(true);
                action.requestFocus();
                break;
            case "installing":
            case "confirm":
                status.setText(title + "\nAndroid のインストール結果を待っています。");
                timer.postDelayed(update, 2000);
                break;
            case "succeeded":
                status.setText(title + "\nインストールが完了しました。");
                break;
            default:
                status.setText(title + "\n" + job.optString("message", "インストールが完了しませんでした。"));
        }
    }

    private void openPermission() {
        Uri app = Uri.parse("package:" + getPackageName());
        Intent[] screens = {
                new Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES, app),
                new Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES),
                new Intent(Settings.ACTION_SECURITY_SETTINGS),
        };
        for (Intent screen : screens) {
            try {
                startActivity(screen);
                return;
            } catch (ActivityNotFoundException | SecurityException error) {
                android.util.Log.i("AladdinSplitInstaller", "Unavailable: " + screen.getAction(), error);
            }
        }
        status.setText("本体でインストール許可の設定画面を開けませんでした。");
    }

    private void selected() {
        if (current == null || working) return;
        JSONObject job = current;
        Relay relay = currentRelay;
        working = true;
        action.setEnabled(false);
        permission.setVisibility(View.GONE);
        refresh.setEnabled(false);
        WORK.execute(() -> {
            String id = job.optString("id");
            try {
                relay.report(id, "installing", null);
                install(relay, job);
            } catch (Exception error) {
                relay.reportQuietly(id, "failed", error.getMessage());
                runOnUiThread(() -> status.setText("インストールできませんでした。"));
            } finally {
                runOnUiThread(() -> {
                    working = false;
                    if (!isDestroyed()) load();
                });
            }
        });
    }

    private void install(Relay relay, JSONObject job) throws Exception {
        String id = job.getString("id");
        String packageName = job.getString("package");
        JSONArray files = job.getJSONArray("files");
        PackageInstaller installer = getPackageManager().getPackageInstaller();
        PackageInstaller.SessionParams params = new PackageInstaller.SessionParams(
                PackageInstaller.SessionParams.MODE_FULL_INSTALL);
        params.setAppPackageName(packageName);
        params.setSize(job.getLong("size"));
        int sessionId = installer.createSession(params);
        boolean committed = false;
        try (PackageInstaller.Session session = installer.openSession(sessionId)) {
            for (int index = 0; index < files.length(); index++) {
                JSONObject file = files.getJSONObject(index);
                int progress = index + 1;
                runOnUiThread(() -> status.setText("APK を準備中  " + progress + " / " + files.length()));
                copyApk(relay, session, id, index, file.getLong("size"));
            }
            Intent result = new Intent(this, InstallResult.class)
                    .setData(Uri.parse("aladdin-split:" + id))
                    .putExtra("job", id).putExtra("relay", relay.address);
            int flags = PendingIntent.FLAG_UPDATE_CURRENT;
            if (Build.VERSION.SDK_INT >= 31) flags |= PendingIntent.FLAG_MUTABLE;
            PendingIntent callback = PendingIntent.getBroadcast(this, sessionId, result, flags);
            session.commit(callback.getIntentSender());
            committed = true;
        } finally {
            if (!committed) installer.abandonSession(sessionId);
        }
    }

    private void copyApk(Relay relay, PackageInstaller.Session session, String id, int index, long size) throws IOException {
        HttpURLConnection connection = relay.open(id + "/apk/" + index);
        try {
            if (connection.getResponseCode() != 200 || connection.getContentLengthLong() != size) {
                throw new IOException("中継から APK を取得できませんでした。");
            }
            try (InputStream in = connection.getInputStream();
                 OutputStream out = session.openWrite("part-" + index + ".apk", 0, size)) {
                byte[] buffer = new byte[128 * 1024];
                long remaining = size;
                while (remaining > 0) {
                    int count = in.read(buffer, 0, (int) Math.min(buffer.length, remaining));
                    if (count < 0) throw new IOException("APK の転送が途中で切断されました。");
                    out.write(buffer, 0, count);
                    remaining -= count;
                }
                session.fsync(out);
            }
        } finally {
            connection.disconnect();
        }
    }
}
