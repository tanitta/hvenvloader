# hvenvloaderジャンクションの読み取り拒否調査

2026-11-17、Windows端末TRIT38。発端はカード `t_c9aea7fe`。

2026-11-18の追加調査は [windows-codexだけを専用SSHプロセスへ分離する方法](2026-11-18-windows-codex-isolation.md) に記録した。通常SSHのRedirectionGuardを維持したまま、別名の一時SSHサーバー経由で既存junctionを読めることを確認した。

## 判明した原因

この端末では、OpenSSH配下の実行プロセスにRedirectionGuardの強制設定があり、既存のhvenvloaderジャンクションをたどる際にWindowsがエラー448を返す。同じユーザーのローカル対話トークンでは同じパスを読める。実体パスは両方の実行経路で読める。アクセス権の不足やリンク先の消失では説明できず、プロセスのRedirectionGuard設定とジャンクションの信頼判定の組み合わせによる拒否と判断する。

Microsoftは、強制設定が有効なプロセスが非管理者作成のジャンクションをたどる場合に拒否すること、作成・更新時の権限情報を管理者専用の代替データストリームへ保存することを説明している。このジャンクションの作成者・作成時のトークンと信頼メタデータそのものは取得していない。「誰がいつ非管理者で作成したか」は未確定である。[Microsoft MSRCの説明](https://www.microsoft.com/en-us/msrc/blog/2025/06/redirectionguard-mitigating-unsafe-junction-traversal-in-windows/)

## 対象と当時の記録

| 対象 | パス・内容 |
| --- | --- |
| 元のプロジェクトランチャー | `D:\dev\houdini-assetto-corsa-testbed\houdini.bat` |
| 当時のHVENVLOADER | `C:\Users\tanitta\Documents\houdini22.0\packages\hvenvloader` |
| ジャンクションの実体 | `D:\dev\hvenvloader` |
| 読めない同期スクリプト | 上記ジャンクション配下の `scripts\python\hvenvloader\package_sync.py` |
| Houdini実行ファイル | `C:\Program Files\Side Effects Software\Houdini 22.0.466\bin\houdini.exe` |
| ユーザー設定 | `C:/Users/tanitta/Documents/houdini22.0` |

当時のCodex記録は `C:\Users\tanitta\.codex\sessions\2026\11\17\rollout-2026-11-17T21-36-59-01a1e982-b20c-7b61-8d46-0a3b0ac553e6.jsonl`。12:37:27.312 UTCのコマンド出力に変更前ランチャー全文、12:42:57.331 UTCにジャンクションの列挙エラーがある。カードIDとの対応は依頼文とこの記録の作業内容に基づく。

調査開始時には前カードがランチャーのHVENVLOADERを実体パスへ変更済みだった。その変更を保持し、当時の出力から元版を `D:\dev\workroom\hvenvloader-junction-investigation\original\houdini.bat` に復元した。元のプロジェクトと仮想環境は変更していない。復元版のSHA256は `D89F2210E639D68E4B80819C5B4E3E916B181BB216A872D2A294A14B7FFD09BC`。そのHVENVLOADER一行だけを実体パスに替えた版のSHA256は `18F337675290F557092C4BA56BB0C4F2BBCA25C6BF4278273484C5925770BEDE` で、調査時点のプロジェクトランチャーと一致した。

## ジャンクション・権限・実行環境

`fsutil reparsepoint query` は成功した。タグは `0xa0000003`（Mount Point）、Substitute Nameは `\??\D:\dev\hvenvloader`。PowerShellでも `LinkType=Junction` とリンク先を取得できる。リンク自身のメタデータ参照とリンク先への走査は結果が異なる。作成日時は2026-09-02 14:29:11 JST。C:からD:への参照で、実体は通常のディレクトリである。

`icacls <junction> /L` ではtanitta、Administrators、SYSTEMに継承されたフルコントロールがあり、CodexSandboxUsersに読み取り・実行がある。実体にはAdministratorsとSYSTEMのフルコントロール、Authenticated Usersの変更権限、Usersの読み取り・実行がある。通常のDACL上の読み取り拒否は確認していない。

WindowsのDisplayVersionは25H2、ビルドは26200.9974。レジストリのProductNameは `Windows 10 Pro` と報告されるため、OSの識別にはDisplayVersionとビルドを併記する。Windows PowerShell 5.1、検証Python 3.13.7、Windows標準OpenSSHのsshd.exeはFileVersion 9.5.6.4（ProductVersion `OpenSSH_9.5p2 for Windows`）。HoudiniのPythonとは別のPythonで同期処理とファイルアクセスを検証した。

現在のコマンド実行は `sshd.exe → sshd.exe → cmd.exe → Codexラッパー → node.exe → codex.exe → powershell.exe → python.exe`。`GetProcessMitigationPolicy(ProcessRedirectionTrustPolicy)` を直接呼び、サービスのsshd PID 10604からコマンドのPythonまで `Flags=1`（Enforce=true、Audit=false）を確認した。今回のPowerShellの `Get-ProcessMitigation` 出力にはこの項目が表示されず、それだけでは強制設定の有無を判断できなかった。[API仕様](https://learn.microsoft.com/en-us/windows/win32/api/winnt/ns-winnt-process-mitigation-redirection-trust-policy)

`HKLM\SOFTWARE\Microsoft\Windows NT\CurrentVersion\Image File Execution Options\sshd.exe` の `MitigationOptions` は19バイトで、先頭18バイトが0、最後が0x10。OpenSSH公式変更のRedirectionGuard設定値と一致する。設定を追加したインストーラーやWindows更新の日時は調べておらず、特定の更新を発端とは断定しない。[OpenSSH公式変更 #808](https://github.com/PowerShell/openssh-portable/pull/808/files)

## 再現結果

| 実行条件 | RedirectionGuard | 既存ジャンクション | 実体パス |
| --- | --- | --- | --- |
| 現在のSSH配下、tanitta、High、NETWORKログオン | 強制、Flags=1 | 列挙失敗448、CreateFileW失敗448 | 列挙・読み取り成功 |
| 一時タスクから同じtanittaの対話トークン、Medium | 無効、Flags=0 | 列挙・読み取り成功 | 列挙・読み取り成功 |
| SSH配下でHighトークンが新規作成した別ジャンクション、C:→同じD:実体 | 強制、Flags=1 | 列挙・読み取り成功 | 同じ実体 |

ローカル比較にはTask SchedulerのInteractive/RunLevel Limitedを使い、同一ユーザーの非昇格対話トークンで `probe.py` を実行した。タスク名は `HvenvloaderJunctionInvestigation-20261117`、終了コード0を確認して登録を削除した。ローカルの任意のターミナルすべてが成功するという検証ではない。実行元のプロセス設定に依存する。

新規ジャンクションは `%TEMP%\hvenvloader-junction-investigation-20261117-high` に作成し、リンクの同一性を確認してリンクだけ削除した。これにより、C:→D:という別ボリューム参照そのものが一律に拒否されるわけではないことも確認した。元のジャンクションは変更していない。

### エラー全文と発生箇所

PowerShellの例外メッセージ全文は以下。対象パス、スタック、完全修飾エラーIDは `powershell-error.txt` に保存した。

```text
信頼されていないマウントポイントが含まれているため、パスをスキャンできません。
System.IO.IOException
FullyQualifiedErrorId: DirIOError,Microsoft.PowerShell.Commands.GetChildItemCommand
HResult: -2147024448 (0x800701C0)
```

発生箇所は `System.IO.DirectoryInfo.EnumerateDirectories()` から呼ばれるWindowsのファイルシステム列挙。Pythonの `os.listdir()` でも `[WinError 448]`、同期スクリプトへのネイティブ `CreateFileW` でも448を確認した。Pythonの通常の `open()` とスクリプト起動はCRT経由で `[Errno 22] Invalid argument` になり、PowerShellの `Get-Content` は「パスが存在しない」と見せる。これらの表面上の文言だけでパス消失と判断しない。

### ランチャーからの再現

復元版ランチャーの関連部分は以下。通常の `if exist` は拒否を表示せず偽になるため、同期スクリプトの実行そのものが省略される。

```bat
set "HVENVLOADER=C:\Users\tanitta\Documents\houdini22.0\packages\hvenvloader"
set "HVENVLOADER_PACKAGE_SYNC=%HVENVLOADER%\scripts\python\hvenvloader\package_sync.py"
if exist "%VENV_PYTHON%" (
    if exist "%HVENVLOADER_PACKAGE_SYNC%" (
        "%VENV_PYTHON%" "%HVENVLOADER_PACKAGE_SYNC%" "%PYTHON_SITE_PACKAGES%" "%HVENVLOADER_EDITABLE_PACKAGE_DIR%"
        set "HVENVLOADER_SYNCED=1"
    )
)
```

隔離ディレクトリにpipなしの空の `.venv` を作り、元版とHVENVLOADER一行を実体へ替えた比較版を実行した。起動直前に環境変数表示と読み取りプローブだけを追加したtrace版では、元版は `HVENVLOADER_SYNCED` 未定義、比較版は `1`。いずれも同じSSH経路でFlags=1だった。末尾へ `--help` を渡してhoubridgeの起動直前までを検証し、この比較ではHoudiniを起動していない。証拠は `original-launcher-trace.txt` と `direct-launcher-trace.txt`。

追加観測として、改変していない復元版から `houdini.bat --headless` も実行した。hython PID 68228が起動し、houbridgeのbootstrapは `{"pid":68228,"port":12694}` を出力したが、ポートへの接続・セッション登録は完了しなかった。数分応答を待って調査用hythonだけを停止した後、親コマンドが `houdini_transport_failed / hcommand exited with status 1 / Unable to connect to Houdini port 12694` を返した。これは停止操作後の結果であり、エラー448や元の障害の根拠として扱わない。Houdini内での全体動作は未検証で、セッション登録が進まなかった理由は別途調査が必要である。既存のHoudiniプロセスは停止していない。

## 再確認手順

同梱の `probe.py` は保護設定を変更せず、この端末の2パスを列挙・読み取りし、ネイティブエラーと自身・親の設定を出力する。末尾の数値引数には追加で調べるPIDを指定できる。

```powershell
$probe = 'D:/dev/hvenvloader/docs/investigations/2026-11-17-untrusted-junction/probe.py'
& D:/dev/houdini-assetto-corsa-testbed/.venv/Scripts/python.exe $probe
Get-ChildItem -LiteralPath C:/Users/tanitta/Documents/houdini22.0/packages/hvenvloader
fsutil reparsepoint query C:\Users\tanitta\Documents\houdini22.0\packages\hvenvloader
icacls C:\Users\tanitta\Documents\houdini22.0\packages\hvenvloader /L
```

同じプローブをローカル対話経路でも実行してFlagsと結果を比較する。ランチャーの比較用ファイル・空の仮想環境・追加の生ログは `D:\dev\workroom\hvenvloader-junction-investigation` に残した。この仮想環境には元プロジェクトのNVHPを入れていないため、同期処理への到達と読み取り条件の比較に限って使う。

## 対処方法と影響範囲

1. このプロジェクトでは、前カードの実体パス指定 `HVENVLOADER=D:\dev\hvenvloader` を維持する。検証ではこれだけで同期処理へ進んだ。変更の影響はそのランチャーの同期スクリプト参照に限定され、Windowsの保護設定を弱めない。ただし、Houdiniのグローバルpackage設定は依然として既存ジャンクションを参照し得るため、他の参照元まで修復したことにはならない。
2. 今後のランチャー生成では、管理正本である生成処理に「メタデータから実体を取得し、実体を読めることを確認して参照先に使う」処理と、同期元が読めない場合の明示的な診断を追加する案がある。現在の `if exist` による無言のフォールバックはeditableパッケージの未検出を招き得る。これは提案であり、本カードでは実装していない。
3. 既存ジャンクションを管理者トークンで作り直す方法も候補になる。別名の新規ジャンクションでは強制設定下でも成功した。ただし、元リンクを使う全プロセスに影響し、切り替え中は参照が切れる。対象の再確認と利用中プロセスとの調整をしてから行う。本カードでは元リンクを作り直していない。
4. ローカル対話経路での実行は回避策になる場合があるが、SSH自動実行の解消にはならない。現在のSSH実行はすでにHighトークンなので、単に管理者で再実行するだけでは解消を期待できない。DACL変更、SymlinkEvaluation変更、sshd全体の保護無効化は今回の対処として不要である。

元ジャンクションの作成者と信頼メタデータの内容、sshdの設定導入日時、ヘッドレスhoubridge登録の別障害は未解明である。ファイル読み取り拒否の現在の発生条件と、実体パス指定による同期処理への復帰は確認済みで、ユーザーへの追加質問はない。本カードの変更はこの調査資料のみである。
