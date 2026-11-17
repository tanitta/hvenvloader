# windows-codex接続のRedirectionGuard分離調査

通常SSHのRedirectionGuardを維持し、windows-codexが使うSSHサーバープロセスだけを分離すれば、既存junctionを利用できる。この端末の同一OpenSSHバイナリを別名でコピーし、独立したSYSTEMタスクから起動したループバック専用サーバーで読み取りに成功した。通常SSHのサービス、設定、ファイアウォール、IFEOは変更していない。常設配備とHermesの接続先切り替えは今回の調査に含めず、未実施である。

## windows-codexの実体とユーザー別除外

`windows-codex` はSSHクライアント側のHost別名であり、Windowsのアカウントではない。Hermesコンテナ内の `/home/hermes/.ssh/hermes-windows.conf` の出力と、作業コピー `D:/dev/trit-servers/services/hermes-ssh/windows.conf` が示す接続先は以下だった。

```text
Host windows-codex
    HostName 192.168.10.4
    Port 22
    User tanitta
    IdentityFile ~/.ssh/hermes-windows_ed25519
    UserKnownHostsFile ~/.ssh/hermes-windows_known_hosts
    StrictHostKeyChecking yes
```

現在のWindowsサービスはLocalSystemの `C:\Windows\System32\OpenSSH\sshd.exe`。一つの設定ファイルで22と2222を待ち受け、22ではtanittaの通常コマンド、2222では旧runnerのForceCommandを使う。`sshd -T -C user=tanitta,addr=192.168.10.5,laddr=192.168.10.4,lport=22` でも `ForceCommand none` と通常接続用の鍵ファイルを確認した。

標準設定でのユーザー別RedirectionGuard除外はできない。IFEOは実行イメージに適用されるWindowsの設定で、認証ユーザーを選ぶOpenSSHの `Match User` とは別の仕組みである。OpenSSHの設定項目とMatch内で使える項目にRedirectionGuardはなく、実機でも `Match User tanitta` に `RedirectionGuard no` を記載した検証用設定を読み込ませると `Bad configuration option: RedirectionGuard` と拒否した。この検証ではエラー出力後にプロセスが終了しなかったため、検証用PIDだけを停止しており、自然終了時の終了コードは取得していない。[OpenSSHの設定仕様](https://man.openbsd.org/sshd_config)、[Windowsのプログラム別設定](https://learn.microsoft.com/en-us/defender-endpoint/customize-exploit-protection)

認証後のラッパーで解除する方法も、この実行環境では成立しなかった。SSHから起動した使い捨てPythonプロセスで `SetProcessMitigationPolicy(ProcessRedirectionTrustPolicy)` にFlags=0（解除）とFlags=2（監査）をそれぞれ渡したが、両方ともAPIがエラー5を返し、Flags=1とjunction読み取りエラー448が維持された。通常SSHに `Match User` とラッパーを足すだけでは解消しない。[RedirectionGuardのAPI仕様](https://learn.microsoft.com/en-us/windows/win32/api/winnt/ns-winnt-process-mitigation-redirection-trust-policy)

Host別名自体はサーバーの認可条件にならない。`Match User tanitta` は別名windows-codexを使わないtanittaの接続にも一致する。専用ポート・接続元・公開鍵・許可ユーザーによって入口を区別し、その入口をwindows-codexだけに使わせる必要がある。

## 実機でのプロセス分離比較

検証はWindows標準OpenSSH 9.5.6.4を使い、同じ接続先ユーザーtanitta、同じ検証鍵、同じ設定、同じ `127.0.0.1:49222` で順番に実施した。コピー元と別名版のsshdのSHA256はともに `4A150A2881A040F7FAAFF82B57A896B116BB4CD8073B91C6C58D0EDDA60CD6B7` で、バイナリへのパッチはない。

| 起動方法 | SSHセッションのPython | 既存hvenvloader junction |
| --- | --- | --- |
| 現在の通常SSH | Flags=1、強制 | CreateFileWと列挙が448 |
| 別ディレクトリのコピー、名前はsshd.exe、独立SYSTEMタスク | Flags=1、強制 | CreateFileWと列挙が448 |
| 同じコピーをsshd-codex-research.exeへ改名、独立SYSTEMタスク | Flags=0、強制なし | CreateFileW、列挙、同期スクリプト読み取りが成功 |

実体パス `D:\dev\hvenvloader` は全条件で読めた。別名版ではSYSTEMのリスナーと認証前プロセスがFlags=2（監査のみ）、認証後プロセスとコマンド側がFlags=0だった。通常サービスのPID 10604はFlags=1を維持した。監査モードは強制拒否を行わないが、今回の結果を「全プロセスがFlags=0」とは記述しない。

別ポート・別設定・別サービス名だけでは、実行ファイルが同じsshd.exeである限り現在のIFEO設定が適用される。さらに、別名版でも通常SSHから直接起動すれば、その親から強制設定を引き継ぐ可能性がある。検証ではTask Schedulerを使って通常SSHの子プロセスから切り離した。常設でもSCMなど独立した起動元を使い、リスナーだけでなく認証後のコマンドでもAPIで設定を確認する必要がある。

各サーバーはLocalSystemタスクから `-D -f <専用設定> -E <専用ログ>` で起動し、公開鍵認証後に既存の読み取りプローブを実行した。接続先は127.0.0.1だけに限定し、パスワード・転送・TTYを無効にした。クライアントは検証用HostKeyを専用known_hostsへ固定し、`StrictHostKeyChecking=yes` を維持した。

両条件でプローブ出力とサーバーログのコマンド終了0を確認した。ただし、Windowsの検証用SSHクライアントプロセスは出力後も残ったため、最後に接続を停止した。自動実行の接続終了まで含む運用確認は別に必要である。今回はHermesからこの専用サーバーへ接続した検証や、Codexセッション継続の検証はしていない。

## 常設する場合の構成と影響範囲

通常の `sshd`、22・2222、`IFEO\sshd.exe\MitigationOptions` は保持する。その上で、次の構成なら今回確認できた分離を常設へ移せる。

1. 管理者とSYSTEMだけが更新できる専用ディレクトリに、整合するOpenSSH一式と別名の `sshd-codex.exe` を置く。通常sshdのIFEOを削除する必要はない。実行パス別のIFEOもWindowsにはあるが、この調査では既存sshdのレジストリを編集する方式を検証していない。
2. 専用のLocalSystemサービス（候補名 `sshd-codex`、OWN_PROCESS）から専用設定を読んで起動する。ネイティブサービス化は候補で、今回の実機検証はSYSTEMタスクからの前面実行までである。上流9.5のサービス入口にはsshdという固定名があるが、OWN_PROCESSではWindows APIがその名前の一致を要求しない仕様になっている。インストーラーを再実行すると通常sshdにも作用し得るため、専用サービスの登録・起動・停止・再起動を個別に確認する。[OpenSSHのサービス入口](https://raw.githubusercontent.com/PowerShell/openssh-portable/v9.5.0.0/contrib/win32/win32compat/wmain_sshd.c)、[Windowsのサービス名の扱い](https://learn.microsoft.com/en-us/windows/win32/api/winsvc/nf-winsvc-registerservicectrlhandlerw)
3. LAN向け専用ポート（候補2223、確認時にリスナーなし）を `192.168.10.4` にだけバインドする。専用ファイアウォール規則で接続元をHermesの `192.168.10.5` に限定し、`AllowUsers tanitta@192.168.10.5`、公開鍵のみ、転送無効を維持する。旧runnerの2222は流用しない。新規リスナーは認証前から強制保護を持たないので、鍵認証だけでなく到達元も絞る。
4. 専用HostKey、AuthorizedKeysFile、PidFile、ログを分ける。専用のクライアント鍵を使うと鍵の利用目的も分かれる。既存鍵を再利用する場合、同じ鍵の保持者は別名以外からも専用ポートを利用できる。
5. Hermesのwindows-codexだけを専用ポートへ向け、ホスト鍵を `[192.168.10.4]:2223` に対応するknown_hostsへ固定する。現在のknown_hostsはポート22用の `192.168.10.4` エントリなので、そのまま新ポートの検証済み鍵にはならない。変更対象は接続設定と鍵情報で、カードのdestination名を変える必要はない。管理用の作業コピーは `D:/dev/trit-servers/services/hermes-ssh/`、現用設定はHermesの永続ホームにあり、稼働設定と管理正本の同期も必要になる。

この分離で保護が変わる範囲は、専用リスナーと、その認証処理・セッション・子コマンド全体である。hvenvloaderの一つのjunctionだけを許可する仕組みではなく、Codexから起動するGit、Python、Houdini等のjunction走査にも影響する。DACL、Windowsユーザーの権限、他のプロセス保護設定を解除するものではない。

同じtanittaアカウントを使い続けるので、ファイル・認証・ユーザープロファイルは共有される。プロセス設定の分離であって、同じ管理者アカウント内での権限隔離ではない。接続先の切り替え後も既存SSH接続と実行中のCodexは元の保護を維持するため、効果が出るのは専用リスナーへ新しく接続した実行からとなる。

## 運用負担と採用判断

| 項目 | 増える作業 |
| --- | --- |
| Windows更新 | コピーは標準OpenSSHの自動更新に追随しない。更新後に関連バイナリをまとめて更新し、改名版のハッシュ・署名・版を照合する |
| 起動・復旧 | 専用サービスの自動起動、停止、再起動、再起動後の設定継続とプロセス残留を確認する |
| 鍵とアクセス | HostKeyの固定・更新、専用クライアント鍵の保管・ローテーション、接続元IPとファイアウォールの管理 |
| ログ | 専用ログの保存先、サイズ・保持期間、認証失敗や接続不良の確認先を追加する |
| 更新後の回帰確認 | 通常22でFlags=1と448、専用側で強制なしと読み取り成功、認可していないユーザー・鍵・接続元の拒否を確認する |
| Hermes連携 | 実際のwindows-codex接続で、終了コード・標準入出力・切断・Codex継続とHoudini起動を確認する |

既存junctionを複数の開発ツールでそのまま使う必要があるなら、専用プロセスは実機で成立した候補になる。hvenvloaderの同期元だけが対象なら、前調査の実体パス指定を維持する方が管理対象は少ない。管理者によるjunction再作成でも強制設定下の走査を許可できるが、そのリンクを使う全経路に影響するため「windows-codexだけの例外」にはならない。

戻す場合はwindows-codexの接続設定を22へ戻し、専用セッションを終了して専用サービス・ファイアウォール規則を撤去する。通常sshdの設定・IFEOを戻す操作は不要な構成にする。

## 証拠と調査後の状態

証拠は [windows-codex-evidence](windows-codex-evidence/) に保存した。`dedicated-ssh-success.txt` は別名版での読み取り成功、`same-name-ssh-result.txt` は同名コピーでの448、`process-separation.txt` はプロセスごとの設定、`session-reset-result.txt` と `session_policy_probe.py` は継承後の解除失敗、`normal-ssh-preserved.json` は調査後の通常サービスと設定値を示す。`dedicated-sshd-config.txt` は一時検証専用で、その鍵は削除済みである。

通常サービスはPID 10604を維持し、設定ファイルのSHA256は `8B60B9E31E88C51AA2E3F6417C87A509307D26175F7BDD37747C063A77E533C1`、sshd.exeのIFEOは元の19バイト（末尾0x10）のままである。一時ポート49222のリスナーと検証用サーバープロセスは0件、一時タスクは削除済み。秘密鍵2本も削除した。

検証用の `C:\ProgramData\HvenvloaderJunctionResearch-20261118` には、非稼働のOpenSSHコピー・公開鍵・設定・ログが残っている。ディレクトリ削除は自動承認レビューから `blocked by policy` と拒否され、詳細な理由は示されなかったため、それ以上削除を進めていない。ディレクトリは管理者とSYSTEMだけがアクセスでき、サービス登録や自動起動タスクは残していない。

到達点は、標準のユーザー別除外が使えないことと、通常保護を維持した専用SSHプロセスで既存junctionを読めることの確認である。常設サービス、LANからの接続、HermesとCodexの一連の動作は未配備・未検証であり、採用時に上記の確認が残る。今回の調査を完了するための追加質問はない。
