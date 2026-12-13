package local.aladdinx2.control.splitinstaller;

import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.content.pm.PackageInstaller;
import java.io.IOException;

public final class InstallResult extends BroadcastReceiver {
    @Override
    public void onReceive(Context context, Intent intent) {
        String id = intent.getStringExtra("job");
        int status = intent.getIntExtra(PackageInstaller.EXTRA_STATUS, PackageInstaller.STATUS_FAILURE);
        Intent confirmation = intent.getParcelableExtra(Intent.EXTRA_INTENT);
        boolean awaiting = status == PackageInstaller.STATUS_PENDING_USER_ACTION && confirmation != null;
        String confirmationError = null;
        if (awaiting) {
            try {
                context.startActivity(confirmation.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK));
            } catch (RuntimeException error) {
                awaiting = false;
                confirmationError = "Android の確認画面を開けませんでした: " + error.getClass().getSimpleName();
            }
        }
        final String phase = awaiting ? "confirm" : status == PackageInstaller.STATUS_SUCCESS ? "succeeded" : "failed";
        final String launchError = confirmationError;
        PendingResult result = goAsync();
        new Thread(() -> {
            try {
                Relay relay = new Relay(intent.getStringExtra("relay"));
                String detail = intent.getStringExtra(PackageInstaller.EXTRA_STATUS_MESSAGE);
                if (launchError != null) detail = launchError;
                relay.reportQuietly(id, phase, "failed".equals(phase) ? (detail == null ? "Android: " + status : detail) : null);
            } catch (IOException error) {
                android.util.Log.w("AladdinSplitInstaller", "Invalid relay URL", error);
            } finally {
                result.finish();
            }
        }, "split-install-result").start();
    }
}
