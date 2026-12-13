# CHANGELOG

## 0.1.1

### 変更点

- TLS のルート証明書を Mozilla 同梱の集合から OS の証明書ストアへ切り替えた
  （`rustls-tls` → `rustls-tls-native-roots`）。プロキシが TLS を終端して証明書を
  差し替える環境で、その認証局を OS に信頼させれば接続できるようになる。
- プロキシ環境変数（`HTTPS_PROXY` / `HTTP_PROXY` / `ALL_PROXY` / `NO_PROXY`、大文字と
  小文字）を読むことを README に明記した。reqwest の既定動作で、未設定なら直接接続。
- 接続失敗のメッセージに原因を付けた。以前は URL だけを出していたため、証明書拒否を
  通信障害と見分けられなかった。
- `tests/proxy_tls.py` を追加した。証明書を差し替える CONNECT プロキシを立て、
  直接接続・信頼前・信頼後の 3 状態を実測する。現在ユーザーのルートストアに一時的な
  認証局を入れて必ず削除する。既定の試験には含めず `--proxy-tls` で有効化する。

### 新機能

- TLS を終端して証明書を差し替えるプロキシ配下で、OS に信頼させた認証局を使って
  接続できるようになった。
- プロキシ環境変数（`HTTPS_PROXY` / `HTTP_PROXY` / `ALL_PROXY` / `NO_PROXY`）での
  経由が有効になった。
- 接続失敗時に、証明書拒否などの原因がメッセージに出るようになった。
- `python tests/run_all.py --proxy-tls` で、プロキシ経由の 3 状態を 1 コマンドで
  確認できる。

### 注意点

- 証明書の検証は無効化していない。OS のストアに無い証明書は今も拒否する。
- 信頼するのは OS のストアだけ。Mozilla 同梱のルート集合は使わなくなったため、
  OS のストアが空の環境では TLS が通らない。
- `system-proxy`（OS のプロキシ設定そのもの）は読まない。環境変数のみ。
- `windows-gnu` ツールチェーンでビルドする場合、`windows-sys` の生成に `dlltool`
  が要る。MSVC ツールチェーンでは不要。
- `tests/proxy_tls.py` は現在ユーザーのルートストアに一時的な認証局を入れる。
  実行には `certutil` と Python の `cryptography` が必要で、Windows 以外では
  何もせずスキップする。

## 0.1.0

初回リリース。Pickle の端末向けクライアントを Rust で実装し、同じバイナリが
`pickle mcp` で MCP サーバーにもなる。

### 変更点

- リポジトリ直下に Rust クレートを配置し、`Cargo.toml` / `src/` / `tests/` /
  `README.md` / `LICENSE`（AGPL-3.0-or-later）/ `.gitignore` /
  `.github/workflows/release.yml` を揃えた。
- 依存クレートから `dirs` を外した。`dirs` は `option-ext`（MPL-2.0）を引き込み、
  AGPL-3.0-or-later と互換でなかったため。状態ファイルの解決順は自前で書き出した。
- 状態ファイルの探索を `--state` → `PICKLE_CLI_STATE` → `PICKLE_STATE` →
  `PICKLE_MCP_STATE` → OS 既定の順に統一した。
- 端末の物理メモリを実測して `api/session` に載せる。以前は常に 0 を送っていた。
- 送信本文の JSON を `--json-file` / `--json-body` / `--json-body -`（標準入力）から
  渡せるようにした。`--set` だけでは配列を表現できなかった。
- macOS のメモリ計測分岐が `collect::<String>` を使っており型が不成立だったのを修正した。
  他 OS の分岐は `#[cfg]` で除外されるため Windows ホストの試験では検出できず、
  リリース CI の macOS ジョブで初めて現れた。再発防止として、リリース CI に Linux
  2 ターゲットの `cargo check` を追加した（macOS と Windows の分岐は各 OS のビルド
  ジョブが担う）。根本的な対策は push ごとに全プラットフォームを型検査する別ジョブで、
  これは未実施。

### 新機能

- `pickle login` 1 コマンドでログインが完結する。番号を聞き、SMS を送り、コードを
  聞いて確定する。コードを間違えた場合は同じ `pending_id` で 3 回までやり直せる。
- 読み取り: `status` / `doctor` / `session` / `rooms` / `history`（delta・page・full）/
  `screen` / `events`（SSE の有界読み）。
- 書き込み: `send` / `react` / `read` / `mute` / `pin` / `room-create` / `leave` /
  `upload` / `upload-cancel`。
- エージェント操作: `answer` / `live-view` / `action`。
- 任意経路の `raw`。契約に無い経路は送る前に拒否し、変更系は `--confirm` を要求する。
- MCP サーバーモード（22 ツール）。`initialize` / `tools/list` / `tools/call` に加え、
  遅い呼び出しが後続を止めないよう別タスクで走らせる。
- `tests/run_all.py` で全 7 段の試験を 1 コマンドで回せる。

### 注意点

- 実アカウントでのログインが必要。`pickle login` は SMS を 1 通消費する。
- 書き込み系は実アカウントに届く。`send` は実際にメッセージを投稿し、`react` は実際に
  リアクションを付ける。宛先のルーム ID を `pickle rooms` で確認してから使う。
- `leave` は自分のキャラクター直結ルームでは 404 を返す（実測）。`GET` / `DELETE` は
  405 なので経路自体は存在するが、このルーム種別では `POST` が通らない。
- 添付アップロードはアカウントの添付枠を消費し、メッセージから参照されるまで
  ペンディングのまま残る。
- 通話（LiveKit）は実装していない。`session` の応答に `livekit_url` と `token` は
  入るが、短命の資格情報なので CLI は表示しない。
- `api/events` の `account` 以外のイベント名はアプリ側にも一覧が無い。
- クロスビルドしたバイナリの試験は実行していない。テストはホスト側ターゲットでのみ
  走らせ、クロス側はビルド成功までを確認している。
