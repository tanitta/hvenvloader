# Houdini venv Loader (hvenvloader)

## 保存して再起動（Windows）

`venv > Save and Restart` で現在のHIPを保存し、このHoudiniの終了後にプロジェクトの
`houdini.bat`から同じHIPを開きます。新規シーンは保存先を選択します。
キャンセル・保存失敗の場合は終了しません。メモリ上だけのキャッシュは復元されません。

既存プロジェクトでは、先に `venv > uv > Write Houdini launcher` でランチャーを更新してください。
起動時に記録したランチャーの場所を使い、記録がなければ `$JOB/houdini.bat` を使います。
プロジェクトの `.venv` が必要です。終了待ちは最大2分で、他のHoudiniには影響しません。
ランチャー起動前の `PATH` と `PYTHONPATH` を記録して再利用し、Houdini/Pythonの環境設定を
初期化してから起動し直します。`$JOB` は保持します。独自のパッケージ環境変数は引き継がれるため、
必要な起動設定はランチャーやパッケージ設定で管理してください。

カスタムBATを使う場合、保存したHIPのパスを標準テンプレートと同じように `"%HVENVLOADER_RESTART_HIP%"` で起動コマンドに渡してください。別のスクリプトがこの環境変数を直接読み取る構成では、保存したHIPを開けることを確認してから、BATに `REM HVENVLOADER_RESTART_SUPPORTED=1` を独立した行として追加してください。再起動への対応を確認できない場合、Save and Restart は保存や終了の前に処理を中止します。

[English](README.md) | [日本語](README.ja.md)

[![License](https://img.shields.io/badge/License-Apache%202.0-blue.svg)](https://github.com/tanitta/hvenvloader/blob/main/LICENSE)

## 概要

hvenvloader は、Python プロジェクトのワークフローで Houdini を使うための Houdini Package です。主に次の機能を提供します。

- プロジェクトローカルの Python 仮想環境 `.venv` に入っている Python package を Houdini から読み込む。
- `.venv` に Python package としてインストールされた Native venvloader Houdini Package (NVHP) を読み込む。
- プロジェクトの `.venv` を使って Houdini を起動する launcher (`houdini.bat` または `houdini.sh`) を作成する。
- uv プロジェクトの初期化、NVHP の作成、よく使う uv 操作のための shelf tool を提供する。

## インストール

1. [uv](https://docs.astral.sh/uv/) をインストールし、Houdini から `uv` コマンドを実行できるようにします。
2. このリポジトリを `$HOUDINI_USER_PREF_DIR/packages/hvenvloader` に clone します。
3. `hvenvloader.json` を `$HOUDINI_USER_PREF_DIR/packages/hvenvloader.json` にコピーします。
4. Houdini を再起動します。

`hvenvloader.json` は、この package を Houdini に登録するためのファイルです。詳細は [Houdini packages | Houdini help](https://www.sidefx.com/docs/houdini/ref/plugins.html) も参照してください。

## プロジェクト設定

1. Houdini project を作成または開き、`$JOB` を project root directory に設定します。
2. `venv > Init Project` shelf tool を実行します。
3. shelf tool は `$JOB` で `uv init --no-workspace --package --build-backend setuptools` と `uv sync` を実行して、install 可能な `src/` layout の project と `.venv` を作成し、project root に launcher を書き込みます。
   - Windows では `houdini.bat`
   - それ以外の platform では `houdini.sh`
4. Houdini を閉じます。
5. 通常の Houdini shortcut ではなく、project root に生成された launcher から Houdini を起動します。

生成された launcher は project の一部です。project の `.venv` と同じ場所に置いたまま、その project で作業するときに使用してください。

## チュートリアル

- [hvenvloader で NetworkX を Houdini から使う](Examples/networkx/README.md)

## Shelf Tools

- `venv > Init Project` は `uv init --no-workspace --package --build-backend setuptools` で install 可能な setuptools package として project を初期化でき、`uv sync` を実行して project launcher を書き込みます。**Install this project into the venv** はデフォルトでオンです。オフにすると `uv init --no-workspace --no-package` を使用します。import package 名は project directory 名から `uv` が決定します。
- `venv > Create NVHP` は、NVHP JSON と標準的な Houdini asset directory を含む Python package を作成する dialog を開きます。
- `venv > Export NVHP` は、NVHP package directory を通常の Houdini Package layout に書き出す dialog を開きます。
- `venv > Manage Regular Packages` は、NVHP ではない通常の Houdini Package を `<project-root>/packages` で管理します。package directory の junction（Windows 以外では symbolic link）作成、copy、または既存 directory の維持を選択でき、その隣に package JSON を配置します。
- `venv > uv` は、`uv init`、`uv sync`、`uv add`、`uv remove`、`uv lock`、`uv tree`、launcher 生成を行うための簡単な UI を開きます。`uv init` には同じ project install option があり、local package の追加と `uv add --editable` にも対応しています。

## コマンドラインインターフェース

Houdini を起動せずにコマンドラインからも操作できます:

```bash
python -m hvenvloader init /path/to/project             # uv init --no-workspace --package --build-backend setuptools + uv sync + ランチャー生成
python -m hvenvloader init --launcher --force /path/to/project  # ランチャーの書き出しのみ（uv init/sync は行わない）
python -m hvenvloader nvhp create MyPkg /parent/dir   # NVHP プロジェクトフォルダを作成
python -m hvenvloader nvhp export /parent/dir/MyPkg/src/MyPkg /export/dir
python -m hvenvloader launcher write /path/to/project
python -m hvenvloader uv /path/to/project add numpy  # プロジェクトディレクトリで uv を実行
```

`python -m hvenvloader` を使うには `scripts/python` を `PYTHONPATH` に追加してください。ランチャーを生成するには、`HVENVLOADER_HOUDINI_EXE` に Houdini の実行ファイルを指定してください。未設定の場合やファイルが存在しない場合は生成を中止します。設定ディレクトリは `HOUDINI_USER_PREF_DIR` で指定できます。

## Launcher の挙動

### 既存プロジェクトの更新

標準テンプレートを更新したら、`venv > uv > Write Houdini launcher` でランチャーを再生成してください。`houdini.user.bat` や `houdini.user.sh` がある場合はそちらが優先されるため、先に新しい標準テンプレートの変更を取り込んでください。Windows で現在の `$JOB` を保存する場合は `venv > Init Project` で **Write launcher** と **Save current $JOB in launcher** を選びます。Save and Restart では再起動直前の `$JOB` を引き継ぎます。

CLI で既存のランチャーを上書きするには `--force` が必要です。`init --launcher --force` はランチャーだけを再生成します。`init --no-launcher` は新規プロジェクトの初期化と同期だけを実行します。CLI で再生成したランチャーには Shelf で保存した `$JOB` は残りません。

### 起動前の確認

ランチャーと同じディレクトリの `.venv` を使います。`uv init --no-workspace` で新しいプロジェクトが親の `pyproject.toml` に自動登録されるのを防ぎます。親がすでに子を workspace のメンバーに指定している場合は、uv のロックファイルを共有します。hvenvloader 経由の同期やパッケージ追加では `UV_PROJECT_ENVIRONMENT` に子の `.venv` を指定します。

workspace 内では、プロジェクト直下の `.python-version` に Houdini と同じ Python バージョンを指定してください。hvenvloader 経由の `uv sync`、`add`、`remove`、`run` ではこの指定を使い、指定がなければ既存の `.venv` のメジャー・マイナーバージョンを使います。CLI から uv に直接渡した `--python` や `UV_PYTHON` は優先されます。`uv run` で起動したプログラムの引数は、そのままプログラムに渡します。

Houdini の実行ファイルと同じディレクトリに `hython3.13.exe` などのバージョン付き hython が 1 種類だけある場合、ランチャー生成時と起動時に Python のメジャー・マイナーバージョンを照合します。標準ランチャーはバージョンが一致しない場合、`.venv` の Python が見つからない場合、パッケージの同期に失敗した場合に起動を中止します。

### テンプレートのカスタマイズ

Windowsのランチャーテンプレートを自分で変更したい場合は、**hvenvloader本体のディレクトリ**にある
`houdini.bat` を同じ場所へ `houdini.user.bat` という名前でコピーして編集してください。
shelfとCLIのランチャー生成は、`houdini.user.bat` があれば優先し、無ければ標準の `houdini.bat` を使用します。
プロジェクトへの出力名は常に `houdini.bat` です。`@HOUDINI_EXE@`、`@HOUDINI_USER_PREF_DIR@`、
`@HVENVLOADER@` は標準テンプレートと同様に置換されます。変更を既存プロジェクトに反映するには
`venv > uv > Write Houdini launcher` または `python -m hvenvloader launcher write <project> --force` で再生成してください。
Linux/macOSでは同じ場所に `houdini.user.sh` を置くと標準の `houdini.sh` より優先され、
プロジェクトには `houdini.sh` として出力されます。両方のユーザー定義テンプレートはGit管理の対象外です。

`houdini.bat` と `houdini.sh` は project root 用の launcher です。次のような directory layout を想定しています。

```text
project-root/
  .venv/
  .hvenvloader/
    editable_packages/
  packages/                 # 任意、通常の Houdini Package と JSON
  houdini.bat or houdini.sh
  your_project.hip
```

launcher から Houdini を起動すると、次の処理を行います。

1. launcher file からの相対位置で project の `.venv` を探します。
2. `PYTHONPATH` を `.venv` の `site-packages` directory に設定します。
3. `HOUDINI_PACKAGE_DIR` を、存在する `<project-root>/packages`、`.venv` の `site-packages`、存在する `<project-root>/.hvenvloader/editable_packages` overlay の順で組み立てます。
4. インストール済み Python package 内の `hpackage.json` を Houdini package search directory へ同期し、Houdini が discovery できるようにします。editable local install では元の JSON 内容を保持し、生成済みの静的 overlay と source package directory への directory link を使います。
5. `HVENVLOADER_LAUNCHER=1` を設定し、launcher を使わない場合の fallback が実行されないようにします。
6. project の virtual environment を利用できる状態で Houdini を起動します。

launcher に渡した引数は順序を保って Houdini に渡します。例: `houdini.bat "scene with spaces.hip"` または `./houdini.sh "scene with spaces.hip"`。既存 project では `venv > uv > Write Houdini launcher` で launcher を更新してください。

手動でテンプレートをコピーする場合は、`@HOUDINI_EXE@`、`@HOUDINI_USER_PREF_DIR@`、`@HVENVLOADER@` をそれぞれ Houdini の実行ファイル、設定ディレクトリ、hvenvloader 本体のディレクトリに置き換えてください。

launcher 実行時の project root は、常に launcher 自身が置かれている directory です。shelf tool は UI の project root の初期値に `$JOB` を使います。`.hvenvloader/` directory は hvenvloader が管理する生成物専用であり、その `editable_packages/` の内容は再生成または削除されることがあるため、通常は version control の対象外にしてください。任意の `<project-root>/packages/` directory には通常の Houdini Package を配置します。従来どおり手動で管理することも、`venv > Manage Regular Packages` で導入・削除することもできます。

Windows の `venv > Init Project` では、**Save current $JOB in launcher** が初期状態でオンです。**Write launcher** を選んで実行すると、Houdini で `$JOB` に値が設定されている場合に `houdini.bat` へ保存します。既存の BAT を更新するには、**Write launcher** を選び直して実行し、上書きを承認します。**Save current $JOB in launcher** をオフにすると、`$JOB` の設定行を含めずに再生成できます。

### 通常の Houdini Package の管理

`venv > Manage Regular Packages` は、選択した package JSON を内容未変更のまま `<project-root>/packages/<PackageName>.json` にコピーします。JSON と package directory を同じ場所に配置するため、`$HOUDINI_PACKAGE_PATH/<PackageName>` を使う package JSON を絶対 path なしで利用できます。

package directory には次の3つの導入 mode があります。

- **Junction** は、Windows では source directory を指す junction、その他の platform では symbolic link を `<project-root>/packages/<PackageName>` に作成します。local 開発ではこの mode を推奨します。
- **Copy** は、`.git`、`.venv`、Python bytecode、`__pycache__` を除外して source directory をコピーします。更新時は以前のコピーを置換するため、source 側で削除された file が導入先に残りません。
- **None** は、既存の `<project-root>/packages/<PackageName>` を変更しません。この directory が既に存在する場合に、JSON だけを導入します。

dialog は出力先の状態を表示し、source directory 直下の package JSON を自動検出します。導入情報は `<project-root>/.hvenvloader/local_packages.json` に記録され、**Remove Managed** は記録された JSON と directory だけを削除します。None mode の directory は削除しません。導入、更新、削除後は Houdini を再起動してください。

JSON のコピー元とコピー先には別のファイルを指定してください。`packages` が共有ディレクトリへのリンクの場合、インストール時にリンク先を記録します。後からリンク先を変更すると、更新や削除を中止します。元のリンク先に戻してから再実行してください。

旧バージョンで共有ディレクトリに導入し、リンク先の記録がない場合は、**Manage Regular Packages** で対象を選びます。表示されたパスが導入時の共有ディレクトリと一致する場合だけ **Confirm Location** を押してください。登録済みの JSON と導入先を照合してからリンク先を記録します。

**Copy** で導入したディレクトリを差し替えたり、ファイルを追加・編集したりすると、更新と削除を中止します。旧バージョンの記録にコピー内容のハッシュがない場合は、コピー元と照合します。照合できない場合は、導入先のディレクトリを `packages` の外に退避し、必要な変更をコピー元に反映してから再実行してください。Windows では登録時と同じ大文字・小文字でパッケージ名を指定してください。

hvenvloader の更新後、既存 project では launcher を再生成してください。古い launcher を使い続ける場合、`.venv` 内の旧 editable overlay path を使う可能性があります。

## Launcher を使わない場合の挙動

通常起動では、Houdini の Python バージョンに応じて `python3.11libs/ready.py` または `python3.13libs/ready.py` を実行します。同じ `.venv` を使い続ける限り、HIP を保存したり読み込み直したりしても import 済みのモジュールを保持します。

HIP の保存・読み込み・クリア時に `$JOB` が別の環境を指していたら、hvenvloader が追加した旧環境の検索パスを外します。読み込み済みの拡張モジュールやオブジェクトへの参照は残ることがあるため、別の `.venv` を有効にするには Houdini の再起動が必要です。

Python の検索パスには `$JOB/.venv` の `site-packages`、`.pth` に書かれたパス、メタデータから判別できる editable のソースを追加します。`.pth` の import 行は実行しません。NVHP の Houdini 設定やアセットを読み込む場合は、生成したランチャーを使用してください。

## 使い方

1. Python package を project の `.venv` にインストールします。
2. `.venv` 内の Python package と NVHP の両方が必要な場合は、project root の launcher から Houdini を起動します。
3. project の `.hip` file を開きます。

通常の Houdini shortcut から起動した場合でも、`ready.py` fallback により `$JOB/.venv` にインストールされた Python package は利用できます。ただし、それらの package が提供する NVHP file は読み込まれません。

## Native venvloader Houdini Package (NVHP) の作成

hvenvloader は、project の `.venv` にインストールされた Python package 内に配布されている NVHP `.json` file を読み込めます。実用例として [HoudiniUnityAnimationClip](https://github.com/tanitta/HoudiniUnityAnimationClip) を参照してください。

最も簡単な始め方は、Houdini で `venv > Create NVHP` を実行することです。この shelf tool は dialog を開き、保存場所、project name、Python import name、Houdini environment variable name、Python requirement、作成する標準 Houdini directory を指定できます。実行すると、Python package layout、`pyproject.toml`、`hpackage.json` が作成されます。

既存プロジェクトで **Overwrite existing files** または `nvhp create --force` を使うと、`pyproject.toml`、`hpackage.json`、生成対象の `README.md` を上書きします。既存の `__init__.py` と `.gitkeep` は保持します。生成先のプロジェクト内でリンクや junction を経由する場合は書き込みを中止します。

NVHP は意図的に hvenvloader 専用の format です。単体で通常の Houdini Package として導入できる source layout ではありません。Python import package root を Houdini package root として扱うため、`__init__.py` と `hpackage.json` は `src/<package>/` の直下に並びます。Python code は Houdini の `scripts/python` convention ではなく、通常の Python package として import します。

重要な convention は、NVHP を提供する各 Python import package が `hpackage.json` という file を含むことです。launcher は `.venv` の metadata と package directory を scan し、`<package>/hpackage.json` を見つけると、その JSON を `HOUDINI_PACKAGE_DIR` 経由で Houdini が discovery できるようにします。

通常のインストールでは、`hpackage.json` を `site-packages/<package>.json` にコピーし、ファイル名とハッシュを同じディレクトリの `_hvenvloader_regular_packages.state` に記録します。`uv remove` で削除したり editable に切り替えたりすると、次の同期で記録と一致する JSON だけを削除します。旧バージョンが作った記録のない JSON や手で編集した JSON は残ります。editable の NVHP と同名の JSON が `site-packages` に残っていると、Houdini が両方の設定を読み込むため、ランチャーは競合するパスを表示して起動を中止します。通常のインストールが残っていないか確認し、不要になった JSON を `site-packages` の外に退避してから再実行してください。

editable インストールでは `.dist-info/direct_url.json` と `top_level.txt` を参照してソースを探します。起動時に `<project-root>/.hvenvloader/editable_packages/` に `<package>.json` とソースへのディレクトリリンクを作ります。このディレクトリを `HOUDINI_PACKAGE_DIR` に追加し、最後の editable NVHP を削除したら次の同期で片付けます。Python の検索パスには `.pth` のパス行に加えて、メタデータから特定できる `src/` 構成とフラット構成の import 元を追加します。

editable のインストール記録があるのにソースが見つからない場合、ランチャーは前回の同期結果を残して起動を中止します。ソースを元の場所に戻すか、移動先から editable で再インストールしてください。依存関係が不要になった場合は `uv remove` で削除してください。

NVHP はこの `.venv` layout に依存するため、uv で install し、生成された hvenvloader launcher から Houdini を起動してください。source checkout を通常の Houdini Package として直接導入する使い方はサポートしません。この割り切りにより、Houdini、`uv run`、test、build script の間で import の挙動を揃えます。

通常の Houdini Package として配布したい場合は、`venv > Export NVHP` を使います。exporter は `src/MyHoudiniPackage/` のような NVHP package directory と export directory を受け取り、次の layout を書き出します。

```text
export/
  MyHoudiniPackage.json
  MyHoudiniPackage/
    otls/
    toolbar/
    scripts/
      python/
        MyHoudiniPackage/
          __init__.py
```

export される top-level JSON は `hpackage.json` を内容未変更でコピーします。Python source file (`*.py`) は directory structure を保ったまま Houdini の `scripts/python/<package>/` にコピーします。module tree 内の non-Python file はそこにはコピーしません。Houdini asset directory は exported package folder の直下に残します。`otls`、`scripts`、`toolbar`、`python_panels`、`usd` など、Houdini asset directory として予約されている top-level 名は Houdini asset directory として扱います。NVHP の Python subpackage にはそれらの名前を使わないでください。

エクスポート先にはソースと別のディレクトリを選んでください。上書きできるのは、既存の `<package>.json` と `<package>/scripts/python/<package>/__init__.py` がそろっている場合です。ソースを含むディレクトリやリンクは上書きできません。出力は一時ディレクトリに作成してから置き換えます。

次の layout を starting point として使えます。

```text
my-houdini-package/
  pyproject.toml
  README.md
  src/
    MyHoudiniPackage/
      __init__.py
      hpackage.json
      otls/
        my_asset.hda
```

shelf tool を使わない場合は、この構成を手動で作成することもできます。

`hpackage.json` は、インストールされた Python package directory を Houdini に指し示す必要があります。例:

```json
{
  "hpath": "$MYHOUDINIPACKAGE",
  "env": [
    {
      "MYHOUDINIPACKAGE": "$HOUDINI_PACKAGE_PATH/MyHoudiniPackage"
    }
  ]
}
```

この package file により、Houdini はインストール済み package directory を Houdini path として解決できます。そのため、`otls`、`scripts`、`toolbar`、`python_panels` などの標準的な Houdini subdirectory を `src/MyHoudiniPackage/` の下に置けます。

NVHP JSON と Houdini asset を Python package data として含めてください。setuptools を使う最小構成の `pyproject.toml` は次のようになります。

```toml
[build-system]
requires = ["setuptools"]
build-backend = "setuptools.build_meta"

[project]
name = "MyHoudiniPackage"
version = "0.1.0"
description = "My native venvloader Houdini package."
requires-python = ">=3.10"
dependencies = []

[tool.setuptools]
package-dir = {"" = "src"}

[tool.setuptools.packages.find]
where = ["src"]

[tool.setuptools.package-data]
MyHoudiniPackage = [
  "hpackage.json",
  "otls/**/*",
  "scripts/**/*",
  "toolbar/**/*",
  "python_panels/**/*",
]
```

package を publish した後、または Git repository から利用できるようにした後、project root で Houdini project に追加します。

```shell
uv add "MyHoudiniPackage @ git+https://github.com/owner/MyHoudiniPackage.git"
uv sync
```

その後、生成された project launcher (`houdini.bat` または `houdini.sh`) から Houdini を再起動します。起動時に hvenvloader は Python package を import 可能にし、`hpackage.json` を Houdini package search directory から `MyHoudiniPackage.json` として見えるようにします。
