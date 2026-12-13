package local.aladdinx2.control.splitinstaller;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import org.json.JSONException;
import org.json.JSONObject;

final class Relay {
    final String address;

    Relay(String address) throws IOException {
        if (address == null || !address.matches("http://[0-9]{1,3}(\\.[0-9]{1,3}){3}:[0-9]{1,5}")) {
            throw new IOException("http://IPv4:ポート の形式で中継 URL を入力してください。");
        }
        URL url = new URL(address);
        for (String part : url.getHost().split("\\.")) {
            if (Integer.parseInt(part) > 255) throw new IOException("IPv4 アドレスが不正です。");
        }
        if (url.getPort() < 1 || url.getPort() > 65535) throw new IOException("ポート番号が不正です。");
        this.address = address;
    }

    private static final int MAX_METADATA = 64 * 1024;

    HttpURLConnection open(String path) throws IOException {
        HttpURLConnection connection = (HttpURLConnection) new URL(address + "/split/" + path).openConnection();
        connection.setInstanceFollowRedirects(false);
        connection.setConnectTimeout(5000);
        connection.setReadTimeout(15000);
        return connection;
    }

    JSONObject current() throws IOException, JSONException {
        HttpURLConnection connection = open("current");
        try {
            int status = connection.getResponseCode();
            if (status == 404) return null;
            if (status != 200) throw new IOException("中継 HTTP " + status);
            try (InputStream stream = connection.getInputStream()) {
                ByteArrayOutputStream out = new ByteArrayOutputStream();
                byte[] buffer = new byte[4096];
                int count;
                while ((count = stream.read(buffer)) != -1) {
                    if (out.size() + count > MAX_METADATA) throw new IOException("中継の応答が大きすぎます。");
                    out.write(buffer, 0, count);
                }
                return new JSONObject(new String(out.toByteArray(), StandardCharsets.UTF_8));
            }
        } finally {
            connection.disconnect();
        }
    }

    void report(String id, String status, String message) throws IOException, JSONException {
        if (id == null || !id.matches("[0-9a-f]{32}")) throw new IOException("Invalid job ID");
        JSONObject result = new JSONObject().put("status", status);
        if (message != null) result.put("message", message.substring(0, Math.min(300, message.length())));
        byte[] body = result.toString().getBytes(StandardCharsets.UTF_8);
        HttpURLConnection connection = open(id + "/result");
        try {
            connection.setRequestMethod("POST");
            connection.setDoOutput(true);
            connection.setRequestProperty("Content-Type", "application/json");
            connection.setFixedLengthStreamingMode(body.length);
            try (OutputStream out = connection.getOutputStream()) {
                out.write(body);
            }
            int code = connection.getResponseCode();
            if (code != 200) throw new IOException("中継 HTTP " + code);
        } finally {
            connection.disconnect();
        }
    }

    void reportQuietly(String id, String status, String message) {
        try {
            report(id, status, message);
        } catch (IOException | JSONException error) {
            android.util.Log.w("AladdinSplitInstaller", "Could not report " + status, error);
        }
    }
}
