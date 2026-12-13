# Aladdin X2 Plus LAN コントロール

Aladdin X2 Plus の本体情報を取得し、スクリーンショットを保存したり APK をインストールしたりするローカル Web ツールです。同じ LAN 上の PC から使います。

## 製品仕様

| 項目 | メーカー公表値 |
| --- | --- |
| OS | Android 9.0（API 28） |
| CPU | T950X2 |
| メモリ / ストレージ | 2 GB / 32 GB |
| 投影 | DLP、1920 × 1080、900 ANSI ルーメン |
| 無線 | Wi-Fi 6（2.4 / 5 GHz）、Bluetooth 5.0 |
| 音声 | スピーカー 8 W × 2、Dolby Digital Plus |

[Aladdin X2 Plus 公式仕様](https://www.aladdinx.jp/pages/aladdin-x2-plus-spec-use) · [取扱説明書](https://www.aladdinx.jp/pages/help-guide-aladdin-x2-plus)

「本体情報を取得」では LAN 応答に含まれるモデル、Android バージョン、システムバージョンを表示します。取得できる項目は本体のファームウェアに依存します。

## 起動

Python 3.10 以上を搭載した Linux または macOS と、起動中の Aladdin X2 Plus を同じ LAN に接続します。以下の IPv4 は説明用なので、本体のアドレスに置き換えてください。

```sh
python3 control.py --projector 192.0.2.10
```

表示された <http://127.0.0.1:8080/> を起動した PC のブラウザーで開きます。Web 操作はローカル PC で行います。ファイアウォールを使用している場合は本体から PC への UDP 16751 と TCP 18787 を許可してください。複数のネットワークに接続している場合は `--lan-ip` に PC の本体側 IPv4 を指定できます。 `--port` と `--relay-port` で TCP ポートを変更できます。

- **スクリーンショット**。「画面を取得」で PNG または JPEG をプレビューし、「画像を保存」でダウンロードします。保護された映像など、画面全体や一部を取得できない場合があります。
- **単体 APK**。「単体 APK」でファイルを選択し送信します。本体が PC から APK を取得し、LAN のインストール結果をページに返します。応答が届かなかった場合は本体で結果を確認してください。

このツールは Aladdin X2 Plus の LAN 制御を使います。ファームウェアによって LAN 機能やインストール可否が異なります。APK の配信は LAN 内の HTTP を使うため、信頼できるネットワークから利用してください。

## 分割 APK をインストール

1. [GitHub Actions のビルド一覧](https://github.com/stdll00/AladdinX2Plus/actions/workflows/build-apk.yml)から成功した実行を開き、Artifacts の `split-installer` をダウンロードして ZIP 内の `split-installer.apk` を取り出します。APK を「単体 APK」で本体に送信します。Actions では実行ごとに署名鍵が生成されるため、別の実行で作られた APK でインストール済みの補助アプリを上書き更新できません。

2. 本体で「分割APKインストーラー」を開きます。コントロールページの「分割インストールの準備」に表示される中継 URL を入力し、「接続・更新」を選びます。PC の LAN IP や配信ポートを変更した場合は URL も更新します。
3. 「分割 APK」で、同じアプリ・バージョン・署名のベース APK と、本体に合う必須の分割 APK をまとめて送信します。対応する APK 一式が入った ZIP 形式の `.apks` または `.apkm` も選べます。端末構成別の代替 APK が同梱されているアーカイブは、必要な APK だけを取り出して選択してください。本体に合う ABI、画面密度、必要な言語・機能の分割を含めます。上限は 64 APK と 128 MiB（アーカイブは展開前・展開後の両方）です。
4. 補助アプリで「インストール」を選択します。初回は Android の設定で、この補助アプリからのインストールを許可します。Android の確認画面で承認すると、結果がページに表示されます。

補助アプリは APK 一式を 1 つの [Android PackageInstaller セッション](https://developer.android.com/reference/android/content/pm/PackageInstaller.Session)に書き込みます。パッケージ名、バージョン、ベース APK の件数、分割名の重複を中継側で確認し、署名と端末との互換性を Android 側で検証します。

### 補助アプリを手元でビルドする

JDK 17、Android SDK の Platform 32 と Build Tools 35.0.0、`zip` が必要です。Android SDK のインストール先を `ANDROID_SDK_ROOT` または `ANDROID_HOME` に設定してから実行します。

```sh
sdkmanager "platforms;android-32" "build-tools;35.0.0"
./android/build.sh
```

APK は `android/build/split-installer.apk` に生成されます。同じ署名で更新できるよう、ビルド時に生成されたローカル署名鍵を保管してください。

## LAN 通信仕様

| 用途 | LAN 通信 |
| --- | --- |
| 接続 | PC の UDP 16751 から本体の UDP 16750 へ JSON `action: 10000`。本体から `10001` |
| 本体情報 | `action: 20000`、`controlCmd.mode: 32`。本体から `30410` |
| 画面取得 | 接続応答後、`action: 20000`、`mode: 9`、`type: 1`。本体から `30235` の `imagePath` を受け取り、本体の TCP 16741 から画像を取得 |
| 単体 APK | `action: 30200`、`customPlay.mediatype: 3`。プレイリストに `.apk`、パッケージ名、配信 URL を指定。本体から `30234` で転送進捗、`30231` の `installInfo.stat` で結果（`1` が成功） |
| 分割 APK | `action: 20000`、`mode: 7`、`type: 1` で補助アプリを起動。本体から配信サーバー（TCP 18787 が既定）の `/split/current` と `/split/{id}/apk/{index}` に GET。結果は `/split/{id}/result` に POST |

配信サーバーは指定した本体の IPv4 からの接続を受け付けます。アップロードされた APK は一時ファイルとして保持し、転送完了、失敗、取り消し、期限切れで閉じます。

## テスト

```sh
python3 -m unittest discover -v
```

シミュレーターで LAN の要求・応答、画像取得、APK 配信、分割ファイルの検証と結果通知を確認します。
