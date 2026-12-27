[English](README.md) | [简体中文](README.zh-CN.md) | 日本語

# MMDKit

Unreal Engine 5.8 で MMD 動画を作るための Python ツールキットです。

PMX モデルと VMD カメラを読み込み、設定ファイルからマテリアル、ライト、カメラ、ポストエフェクトを作ります。髪やスカートの物理を録画してベイクし、結果をチェックして、ムービーレンダーキューの準備まで行います。

> [!NOTE]
> 開発中のため、設定ファイルの形式はバージョンによって変わることがあります。ログ、コメント、`docs/` の文書は今のところ中国語のみです。

## 対応バージョン

| | バージョン | |
|---|---|---|
| OS | Windows x64 | Windows 11 で動作確認 |
| Unreal Engine | 5.8 | 5.8.3 と 5.8.4 で動作確認。ほかのバージョンには対応していません |
| Python | 3.11 以降 | 3.11 と 3.12 で動作確認。3.10 は `pip install tomli` が必要です。Unreal の中では付属の Python を使います |
| モデル | PMX 2.0 / 2.1 | マテリアル情報の読み込みに使います。モデル本体はバイナリ FBX 7.x で Unreal にインポートします |
| カメラ | VMD | 30 fps。シーケンスのフレームレートに自動で変換します |
| 髪とスカートの物理 | ポストプロセスのアニメーションブループリントで動くプラグイン | 動作確認は [Miyura](https://github.com/amamegurine/Miyura) のみ。モーションがベイク済みなら不要です |
| ffmpeg | 新しめのバージョン | 任意。連番画像を動画にするときに使います |

有効にする Unreal のプラグイン：Python Editor Script Plugin、Editor Scripting Utilities、Sequencer Scripting、Movie Render Queue

- [特長](#特長)
- [使い方](#使い方)
- [エージェントに任せる](#エージェントに任せる)
- [ステップ](#ステップ)
- [オフラインツール](#オフラインツール)
- [設定](#設定)
- [既知の問題](#既知の問題)
- [テスト](#テスト)
- [関連プロジェクト](#関連プロジェクト)
- [ライセンス](#ライセンス)

## 特長

- マテリアル、ライト、ポストエフェクト、レンダー設定は TOML に書きます。スタイルファイルを替えると画作りが変わります
- `--dry-run` を付けると、書き込む前に変更内容を確認できます。同じステップを繰り返しても重複して作られません
- リアルタイム物理の髪とスカートを録画し、急な飛びや腕のすり抜けをチェックしてから、通常のアニメーションとして書き出します。リアルタイム物理にはいつでも戻せます
- 特定のカットだけ物理がおかしいときは、そのカットだけ録り直して、カメラの切り替わりでつなげます
- カットごとにキャラクター、背景、キーライトの向きを変えられます
- Unreal をバックグラウンドで動かし、曲全体を再生しながら録画したり、確認用の小さな画像を出したりできます
- Python の標準ライブラリだけで動きます

モデル、モーション、カメラ、音楽、物理プラグインは含まれていません。

## 使い方

1. `projects/_template` を `projects/<曲名>` にコピーして、`project.toml` を書きます。
2. 設定をチェックします。

   ```bash
   python tools/check_project.py projects/<曲名>/project.toml
   ```

3. Unreal の出力ログ（入力欄は Cmd）で各ステップを実行します。先に変更内容を確認します。

   ```text
   py "<MMDKit>/scripts/ue_run.py" "<project.toml>" materials --dry-run
   py "<MMDKit>/scripts/ue_run.py" "<project.toml>" materials
   ```

   `camera`、`lighting`、`focus`、`post` も同じように実行します。

4. Unreal の物理を使う場合は、録画、チェック、ベイクをします。ベイクの前にエディターを閉じてください。

   ```bash
   python tools/ue_headless.py <project.toml> record
   python tools/check_takes.py <project.toml>
   python tools/ue_headless.py <project.toml> bake --save
   ```

5. `go` を実行し、ムービーレンダーキューを開いて「レンダリング（ローカル）」を押します。
6. 出力された画像をチェックして、ffmpeg のコマンドを表示します。

   ```bash
   python tools/finish_frames.py <project.toml>
   ```

全体の手順と各段階の確認項目は [docs/workflow.md](docs/workflow.md)（中国語）にあります。

## エージェントに任せる

リポジトリには `AGENTS.md` とスキル（`.claude/skills/mmd-video`）が入っています。このフォルダーを Claude Code で開いて、次のように頼んでください。

```text
mmd-video で動画を作って。UE プロジェクトは <パス>、モデル、モーション、カメラ、音楽は <パス> にあります。
```

ほかのエージェントは `AGENTS.md` を読めば、同じ手順にたどり着けます。

途中で何度か止まって結果を見せ、レンダーキューの準備ができたら終わります。本番のレンダリングを勝手に始めることはありません。

## ステップ

エディターでは `ue_run.py <project.toml> <ステップ>`、バックグラウンドでは `ue_headless.py <project.toml> <ステップ>` を使います。

| ステップ | 内容 | 書き込み |
|---|---|---|
| `check` | 設定、PMX のマテリアル、マテリアルの割り当てをチェック | なし |
| `character` | インポートしたキャラクターのボーン、マテリアルスロット、モーフ、アニメーションの長さをチェック | なし |
| `materials` | ランプ、マスターマテリアル、インスタンス、輪郭線 | あり |
| `camera` | VMD カメラ、カメラカット、音声、アニメーショントラック | あり |
| `lighting` | キャラクター用ライト、ライティングチャンネル、カットごとの変化 | あり |
| `focus` | 全フレームのフォーカス | あり |
| `post` | ポストプロセスボリューム、リムライト、マスク、接地影 | あり |
| `shots` | カットごとにキャラクターと背景を表示・非表示 | あり |
| `particles` | Niagara パーティクル：髪やスカートからこぼれる光、物の表面のきらめき、散って消える光 | あり |
| `record` | 全フレームを再生してボーンを録画（バックグラウンドのみ） | キャッシュのみ |
| `bake` | 録画をアニメーションに書き出して切り替え | あり |
| `physics` | ベイク済みとリアルタイム物理の確認・切り替え | 切り替え時 |
| `stills` | 曲を再生して確認用の画像を保存（バックグラウンドのみ） | 画像のみ |
| `preflight` | レンダリング前のチェック | なし |
| `render` | レンダーキューに追加 | キュー |
| `go` | チェック、キューへの追加、キューのチェック | キュー |

`shots`、`bake`、`physics` は `--save` を付けたときだけシーケンスとレベルを保存します。`bake` で作ったアニメーションは必ず保存されます。
`particles` は `--save` を付けたときだけシーケンスを保存します。パーティクルのアセットは必ず保存されます。作成時はエンジン付属の NiagaraToolsets プラグインが必要です。バックグラウンドでは自動で読み込みます。レンダリングには不要です。
どのステップも本番のレンダリングは始めません。

## オフラインツール

| ツール | 内容 |
|---|---|
| `tools/check_project.py` | 設定をチェックし、マテリアルの割り当てを表示 |
| `tools/check_fbx.py` | インポート前にキャラクターの FBX をチェック |
| `tools/ue_headless.py` | Unreal のステップをバックグラウンドで実行。読み取りだけなら複数同時に動かせます |
| `tools/check_takes.py` | 急な飛びと腕のすり抜けを探し、複数の録画を比較 |
| `tools/plan_key_light.py` | 顔とカメラの向きから、カットごとのキーライトの向きを決定 |
| `tools/contact_sheet.py` | 確認用の画像を 1 ページに並べ、暗い顔に印を付ける |
| `tools/finish_frames.py` | 抜けや壊れた画像を探し、ffmpeg のコマンドを表示 |
| `tools/classify_ue_log.py` | Unreal のログにあるシェーダー関連のメッセージを分類 |
| `tools/ue_mcp_scan.py` | Unreal の MCP サーバーからエディターの機能を調べる（読み取りのみ） |

## 設定

| 層 | 場所 | 内容 |
|---|---|---|
| コア | `mmdkit/` | ファイルの読み込み、計算、Unreal の操作 |
| スタイル | `styles/*.toml` | ランプ、マテリアルモデル、分類ルール、ライト、ポストエフェクト、レンダー設定 |
| プロジェクト | `projects/<曲名>/project.toml` | パス、Unreal のアセット、ボーン名、フレームレート、使うスタイル、このモデル用の修正 |

そのほかの文書（すべて中国語）：

- [制作の流れ](docs/workflow.md)
- [新しい曲、モデル、スタイルで書く項目](docs/new_project_checklist.md)
- [キャラクターのインポート](docs/character_import.md)
- [アーキテクチャ](docs/architecture.md)
- [Unreal 5.8 向けの拡張](docs/ue58_extensions.md)
- [Unreal 5.8 の機能一覧](docs/ue58_features.md)
- [Unreal での動作確認リスト](docs/ue_validation_checklist.md)

## 既知の問題

- フレームレートは整数のみです。23.976 や 29.97 には対応していません
- 録画とベイクをするには、モーションのサンプリングレートを `timing.fps` と同じにする必要があります
- 確認用の画像はシーンキャプチャーで作るため、最終レンダリングとは少し違います
- VMD カメラを使わない場合は、切り替わりのフレームを `camera.cuts` に書いてください。カメラがほとんど動かない切り替わりは自動では見つけられません
- エージェント用のスキルで動画を 1 本通して作ったことはまだありません

## テスト

```bash
python tests/run_tests.py
```

Unreal は不要です。`mmdkit/ue/` のコードは[動作確認リスト](docs/ue_validation_checklist.md)に沿ってエディターで確認します。

## 関連プロジェクト

- [Miyura](https://github.com/amamegurine/Miyura)：髪とスカートの物理。Unreal 用のプラグインもあります。録画とベイクの動作確認に使いました
- [mmd-kinematics](https://github.com/amamegurine/mmd-kinematics)：PMX と VMD から IK を含むボーンの姿勢を計算する Python ライブラリ。Blender や Unreal を開く必要はありません。MMDKit はこれに依存していません

## ライセンス

このリポジトリのコードと文書は [MIT](LICENSE) です。

モデル、モーション、カメラ、音楽の権利はそれぞれの作者にあります。使う前に規約を読み、公開するときはクレジットを書いてください。これらのファイルをこのリポジトリにコミットしないでください。
