# 歩行支援AI - HUD View 詳細設計書

Detailed Design Document

| 項目 | 内容 |
| :--- | :--- |
| 文書番号 | HUD-DDS-001（案） |
| 版 | 2.0 |
| 作成日 | 2026 年 12 月 16 日（初版 1.0：2026 年 11 月 19 日） |
| ステータス | ドラフト（コードとの突き合わせ済み。未決事項は 14 章に記載） |
| 上位の文書 | HUD View 仕様書（`server_2.py` 前提の版）、基本設計書 HUD-DES-001（案）v2.0（`basic_design.md`） |
| 対象の実装 | `index.html`（2,622 行）、`server.py`（704 行）、`detector_module.py`、`map_nav_module.py`、`翻訳こんにゃく.py`、`Dockerfile`、`requirements.txt`、`test_yahoo.py` |
| 改訂の要点 | 未提供だった 3 モジュールの内部仕様を追加（6.3、7.4、9.7）。障害物検知が端末内（TensorFlow.js）に移った現行画面に合わせて 6 章を全面改訂。警報音・接近度・航空写真・天気・到着の自動終了・投影の反転を追加。ルート計算を OSRM ベースの実装に合わせて更新。コンテナ構成を 15 章に追加。未決事項の整理（14 章） |

本書は基本設計を、実装と照らして確かめられる細かさまで決める。仕様書・基本設計の内容は書き写さず、章番号で参照する（「仕様 F-04」「基本 7 章」のように書く）。

記載は提供されたソースコードの動作を正とする（基本 DES-01）。ファクトシートに書かれていてもコードに無い機能は「実装済み」としない。食い違いは基本 16.1 と基本付録 A に載せてある。

本書で扱う未決事項は 14 章に DD-xx として載せる。

---

## 1. 範囲

### 1.1 決めるもの

| 区分 | 決めること | 仕様・基本設計 |
| :--- | :--- | :--- |
| 状態 | 画面・接続ごと・モジュールごとの状態の変数 | 基本 11 章 |
| 通信 | WebSocket のメッセージの全フィールド | 基本 10 章 |
| 音声 | ウェイクワード・コマンド・候補番号の判定 | 仕様 F-03〜F-07、基本 4.4 |
| 障害物検知 | 端末内の検知、接近度、警報音、サーバー側の検知モジュール | 仕様 F-02、基本 5 章 |
| カメラ翻訳 | 撮影の条件、要求と応答、翻訳モジュール | 仕様 F-03、基本 6 章 |
| 検索 | 検索語の整形、検索、採点、絞り込み | 仕様 F-04、基本 7 章 |
| ルート案内 | 目的地の確定、ルート計算モジュール、代替ルート、リルート、地図の描画、到着 | 仕様 F-05・F-06、基本 8 章 |
| 施設詳細・終了 | 要求と応答、リセット | 仕様 F-07、基本 9 章 |
| 画面 | 要素の ID、受信時の更新の規則、天気、表示設定 | 基本 4 章 |
| 異常系 | エラーごとの動作 | 基本 13 章 |
| 配布 | コンテナ、依存パッケージ、起動 | 基本 2.3、14 章 |

### 1.2 決めないもの

- Gemini API・OSRM・Yahoo!ローカルサーチ・Nominatim・Open-Meteo の側の仕様
- TensorFlow.js・COCO-SSD・Ultralytics の内部
- 公開時の運用（認証・暗号化・監視。基本 DES-04）
- ファクトシートに書かれているが、提供されたコードに無い機能（Gemini によるクエリ展開・施設詳細、Nominatim による施設検索、Overpass ＋ A\*、`escapeHtml`）。基本付録 A と DD-16 を参照

### 1.3 利用者

歩行中の 1 人の利用者。同時に複数人が使うときは、接続ごとに状態が独立しているので、互いに影響しない。ただし、`detector_module.py` の前フレームの記録はプロセス全体で 1 つだけ（3.3）。

## 2. 開発の決まり

### 2.1 使うもの

| 区分 | 使うもの |
| :--- | :--- |
| サーバー | Python 3.11、FastAPI、Uvicorn（`uvicorn[standard]`、`websockets`）、OpenCV（`opencv-python-headless`）、NumPy、requests |
| サーバー側検知 | Ultralytics（`YOLO`）。**`requirements.txt` には含まれない**（DD-14） |
| 読み仮名 | `janome`（なければ `pykakasi`。どちらも無ければカタカナ→ひらがなの変換のみ） |
| 標準ライブラリ | `asyncio`、`difflib`、`functools.lru_cache`、`concurrent.futures.ThreadPoolExecutor`、`math`、`re`、`json`、`logging`、`base64` |
| 画面 | Vanilla JavaScript、MapLibre GL JS 3.6.2、TensorFlow.js 4.20.0、COCO-SSD 2.2.3、Web Speech API、Web Audio API、MediaDevices API、Geolocation API、DeviceOrientation、Wake Lock API、WebSocket |
| コンテナ | `python:3.11-slim`、`libgl1`、`libglib2.0-0` |

### 2.2 書き方の決まり

| 項目 | 決まり |
| :--- | :--- |
| 座標 | サーバーとメッセージでは `[緯度, 経度]`。地図（MapLibre）へ渡すときだけ `[経度, 緯度]` に入れ替える |
| 距離 | メートル。表示は 1 km 未満なら「◯◯m」、以上なら「◯.◯km」 |
| 重い処理 | HTTP 通信、画像の変換、外部の部品は `asyncio.to_thread` で別スレッドに出す |
| 外部の部品の読み込み | 検知は `detector_module_2` → `detector_module` → 代替の関数の順に、翻訳は `翻訳こんにゃく` → 代替の関数の順に、起動時に読み込む。ルート計算は呼び出しのたびに読み込む |
| 読み上げ | 読み上げの前に必ず前の音声を止める（割り込み）。候補の読み上げ中だけは、認識を止めずに番号の割り込みを受け付ける |
| 改行コード | 提供されたソースは CRLF |

## 3. 状態の詳細

### 3.1 画面の状態

| 変数 | 初期値 | 説明 |
| :--- | :--- | :--- |
| `currentLat` / `currentLon` | null / null | 現在地。`watchPosition` で更新。**取得できるまで null**（定期メッセージを送らない） |
| `prevGpsLat` / `prevGpsLon` | null | 歩いた向きの計算に使う前回の位置（2 m 以上動いたときに更新） |
| `hasInitialGpsLock` | false | 最初の位置を得たか（精度 1,000 m 超の位置は、最初の取得では捨てる） |
| `currentDestination` | `""` | 検索語または確定した目的地名 |
| `currentDestLat` / `currentDestLon` | null | 目的地の座標 |
| `isNavActive` | false | ナビ画面を表示中か |
| `isConfirmed` | false | 目的地を確定したか |
| `currentCandidates` | `[]` | 表示中の候補 |
| `currentAlternatives` | `[]` | 音声認識の別解釈（最大 5 件） |
| `navEpoch` | 0 | 世代番号。`resetAllUI` のたびに加算 |
| `detailsTarget` | `""` | 施設詳細の要求に使う目的地名。直前の目的地を退避しておく |
| `wakeResetDone` | false | 1 回の発話で、ウェイクワード検知時のリセットを 1 度だけ行うためのフラグ |
| `lastSpokenText` | `""` | 直前に読み上げた文。自分の音声の取り込み防止と、同じ文の再読み上げの防止に使う |
| `hasAnnouncedCandidates` | false | 候補の読み上げが済んだか |
| `isSpeaking` / `isSpeakingCandidateList` | false / false | 読み上げ中か。候補の読み上げ中か（番号の割り込み可） |
| `currentCandidateSpeechText` | `""` | 読み上げ中の候補の文（認識結果から取り除くため） |
| `isSpeechUnlocked` | false | 音声出力の解除が済んだか（iPhone Safari 対策） |
| `isCameraReadyForMic` | false | カメラの準備ができて、音声認識を始めてよいか |
| `isRecognizing` / `lastMicActivityTime` | false / 起動時刻 | 音声認識中か。最後に音声の反応があった時刻 |
| `isTranslatingPhoto` / `lastPhotoTriggerTime` / `lastSentImageSignature` | false / 0 / `""` | 翻訳の処理中か、前回のトリガーの時刻、前回送った画像の署名（長さ＋末尾 64 文字） |
| `currentRoute` | `[]` | 描画中のルート座標 |
| `smoothBearing` / `lastBearing` | null / 0 | 地図の向き（平滑化後） |
| `alarmEnabled` | true | 近接警報音が ON か |
| `localAiProximityLevel` / `visualLoomingLevel` / `currentProximityLevel` | 0.0 | 端末内検知の危険度、映像の接近の兆候、滑らかにした接近度 |
| `isLocalDangerActive` | false | 端末内検知が Lv.2 以上を検知中か |
| `cocoModel` / `isDetectingLocal` | null / false | 検知モデル、推論の実行中フラグ |
| `classStreakMap` | 空 | クラスごとの連続検出の回数 |
| `mirrorIdx` | `localStorage` の `arMirrorIdx`（なければ 0） | 投影の反転の番号（0 通常／1 左右／2 上下／3 180°） |
| `isAerialPhotoOn` | `localStorage` の `arAerialPhotoOn` が `'true'` か | 航空写真の表示 |
| `deviceHeading` / `gpsCourseHeading` / `visualYawOffset` / `manualSimOffset` / `targetRouteBearing` / `nextWaypointDist` | null / null / 0 / 0 / null / null | 向きの推定値。計算はするが、提供された画面のコードでは表示に使われていない（DD-15） |
| `lastWeatherFetchLat` / `lastWeatherFetchLon` / `lastWeatherFetchTime` | null / null / 0 | 地名・気温を前回取得した位置と時刻 |

### 3.2 サーバーの接続ごとの状態

| 変数 | 初期値 | 説明 |
| :--- | :--- | :--- |
| `current_destination` | `""` | 検索語または確定した目的地名 |
| `last_searched_dest` | null | 前回処理した検索語（整形後） |
| `last_is_confirmed` | null | 前回処理した確定フラグ |
| `cached_nav_res` | null | 直近の案内結果（候補またはルート） |
| `cached_yahoo` | `[]` | 直近の検索候補。確定時は選択された 1 件 |
| `last_is_abstract` | false | 周辺検索だったか |
| `last_nav_lat` / `last_nav_lon` | null | 前回ルートを計算した地点 |
| `nav_speak` | true | 案内文を読み上げ対象にするか |
| `last_det_res` | `{objects: [], warning_msg: null}` | 直近の検知結果 |
| `frame_counter` | 0 | 受信したメッセージの数（サーバー側検知の間引きに使う） |

### 3.3 モジュールの状態

| 場所 | 変数 | 説明 |
| :--- | :--- | :--- |
| `detector_module.py` | `_model` | YOLO のモデル。初回の呼び出しで `yolov8n.pt` を読み込む |
| `detector_module.py` | `_prev_tracks` | 前フレームの物体（クラス名・正規化した中心座標）。**プロセス全体で 1 つ**。接続ごとではないので、複数の接続が同時に画像を送ると静止判定が混ざる |
| `翻訳こんにゃく.py` | `GEMINI_API_KEY`、`FASTEST_MODEL`、`_session` | 環境変数のキー、起動時に選んだモデル名、接続を使い回す `requests.Session` |
| `server.py` | `tokenizer`、`kakasi`、`to_hiragana_generic` のキャッシュ（4,096 件） | 読み仮名の変換器 |

## 4. 通信メッセージの詳細

### 4.1 クライアント → サーバー

| 種類 | 送信のきっかけ | フィールド |
| :--- | :--- | :--- |
| 定期メッセージ | 1 秒ごと（`currentLat`・`currentLon` が null でないとき） | `image`（常に `null`）、`lat`、`lon`、`destination`、`is_confirmed`、`reset`、`alternatives`、`epoch` |
| 検索要求 | ウェイクワード＋発話の確定 | `image: null`、`lat`、`lon`、`destination`、`is_confirmed: false`、`reset: false`、`alternatives`、`epoch` |
| 手動検索 | 手動入力の確定 | 検索要求と同じ。ただし `alternatives` なし |
| 候補選択 | 番号の発話またはカードのクリック | `image: null`、`lat`、`lon`、`destination`（施設名）、`is_confirmed: true`、`reset: false`、`selected: {name, lat, lon}`、`epoch` |
| リセット | キャンセル・終了 | `image: null`、`lat`、`lon`、`destination: ""`、`is_confirmed: false`、`reset: true`、`epoch`（現在地が null のときは送らない） |
| 翻訳要求 | 翻訳トリガー語 | `translate_photo: true`、`image`（最大辺 640 px の JPEG）、`epoch` |
| 施設詳細要求 | 詳細語 | `ask_details: true`、`destination`（`detailsTarget`）、`lat`、`lon`、`epoch` |

定期メッセージのフィールド：

| フィールド | 値 |
| :--- | :--- |
| `image` | 常に `null`（端末内で検知するので、画像を送らない） |
| `lat` / `lon` | 現在地 |
| `destination` | ナビ中は `currentDestination`、待機中は `""` |
| `is_confirmed` | `isConfirmed` |
| `reset` | `!isNavActive`（待機中は毎回 true） |
| `alternatives` | ナビ中は `currentAlternatives`、待機中は `[]` |
| `epoch` | `navEpoch` |

```json
{
  "image": null,
  "lat": 33.2382,
  "lon": 131.6126,
  "destination": "コンビニ",
  "is_confirmed": false,
  "reset": false,
  "alternatives": ["コンビニ", "コンビ"],
  "epoch": 3
}
```

```json
{ "translate_photo": true, "image": "data:image/jpeg;base64,... (最大辺640px)", "epoch": 3 }
```

```json
{ "ask_details": true, "destination": "セブン-イレブン 大分駅前店", "lat": 33.2382, "lon": 131.6126, "epoch": 3 }
```

サーバーの受信の規則：

- JSON として読めない、または辞書でないメッセージは無視する。
- `lat` / `lon` が数値でなければ、既定値（33.2382、131.6126）を使う。
- `alternatives` は文字列だけを取り出し、前後の空白を除き、最大 5 件にする。

### 4.2 サーバー → クライアント

どの応答も `epoch` を含み、画面は現在の `navEpoch` と一致しないものを破棄する（基本 P4）。

#### 通常解析レスポンス（`type: "analysis_result"`）

翻訳要求と施設詳細要求を除く、読み取れたすべてのメッセージに対して 1 件返す。

| フィールド | 型 | 説明 |
| :--- | :--- | :--- |
| `detector_msg` | string \| null | サーバー側検知の警告文。現行の画面では常に null（画像が来ないため） |
| `detected_objects` | array | サーバー側検知の物体一覧。`detector_module.py` が返す項目（`label`、`distance`、`area_ratio`、`is_static`、`danger_level`、`risk_score`、`is_danger`）がそのまま入る。現行の画面では常に空 |
| `parsed_keyword` | string | 整形後の検索語、または確定した目的地名 |
| `nav_msg` | string | 案内メッセージ（確定後のみ。未確定は空文字） |
| `speech_msg` | string \| null | 読み上げる優先メッセージ（9.4） |
| `dest_lat` / `dest_lon` | float \| null | 目的地の緯度・経度 |
| `route_coords` | array | `[[lat, lon], ...]`（確定後のみ。未確定は空配列） |
| `action_icon` | string | 進行方向アイコンの種別。`map_nav_module` の結果なら `straight`／`left`／`right`／`slight_left`／`slight_right`／`uturn`／`arrive`。サーバーの代替ルートでは `straight`。画面は使っていない（DD-09） |
| `candidates` | array | `[{id: 1〜4, name, lat, lon, distance_str}]`（未確定のときだけ値が入る） |
| `epoch` | int | リクエスト元の世代番号 |

```json
{
  "type": "analysis_result",
  "detector_msg": null,
  "detected_objects": [],
  "parsed_keyword": "コンビニ",
  "nav_msg": "",
  "speech_msg": null,
  "dest_lat": null,
  "dest_lon": null,
  "route_coords": [],
  "action_icon": "straight",
  "candidates": [
    { "id": 1, "name": "セブン-イレブン 大分駅前店", "lat": 33.2390, "lon": 131.6130, "distance_str": "120m" }
  ],
  "epoch": 3
}
```

画面は、`arrived` というフィールドも見ている（`data.arrived === true` なら到着として扱う）が、**サーバーはこのフィールドを送らない**（DD-08）。

#### 翻訳レスポンス（`type: "translation_result"`）

| フィールド | 型 | 説明 |
| :--- | :--- | :--- |
| `original_text` | string | 抽出された原文 |
| `translated_text` | string | 日本語翻訳結果（エラー時はエラーの文。7.4） |
| `epoch` | int | リクエスト元の世代番号 |

#### 詳細情報レスポンス（`type: "detail_info"`）

| フィールド | 型 | 説明 |
| :--- | :--- | :--- |
| `speech_msg` | string | 読み上げる解説文 |
| `nav_msg` | string | バナー表示用の文（現状は `speech_msg` と同じ） |
| `epoch` | int | リクエスト元の世代番号 |

### 4.3 サーバーの受信の処理順

1. JSON として読めない、または辞書でないメッセージを無視する。
2. `translate_photo` が true なら、翻訳（7 章）を行って次へ。
3. 各フィールドを取り出す（4.1 の規則）。
4. `ask_details` が true なら、施設詳細（10 章）を返して次へ。
5. `reset` が true、または `destination` が空なら、接続ごとの状態をすべて初期化する。
6. そうでなければ、検索・確定・リルートのいずれかを行う（8・9 章）。
7. `image` があれば（`frame_counter` が奇数のとき）サーバー側の障害物検知（6.3）を行い、`analysis_result` を組み立てて返す（9.4）。

## 5. 音声コマンドの詳細

### 5.1 判定の順序

音声認識は、1 フレーズごとの認識（`continuous = false`、途中結果あり、別解釈は最大 5 件）。認識結果を受け取るたびに、次の順で処理する。

1. 認識テキストから、直前の読み上げ文（`lastSpokenText`）を取り除く（自分の音声の誤認識を避けるため）。
2. 候補の提示中（候補があり、未確定）なら、**ウェイクワードや確定を待たずに**番号を判定する。番号が見つかれば、読み上げを止めて、その候補を確定して終了する。番号が無く、候補を読み上げ中なら、以降は処理しない。
3. トップバーに「🎤 認識中: 「…」」を出し、4 秒後に案内文へ戻す。
4. 翻訳トリガー語を含む場合は、ウェイクワードなしで翻訳を行って終了する（7 章。実行中、または前回から 4 秒以内なら何もしない）。
5. ウェイクワードを検知する（認識結果の第 1 候補で見つからなければ、第 2 候補以降で探す）。
6. ウェイクワードを検知し、その発話でまだリセットしておらず、航空写真の切り替えの発話でなければ、`cancelAllOperations` を実行する。
7. 確定した結果（`isFinal`）になるまで、以降は処理しない。
8. 航空写真の切り替えの語を含めば、ウェイクワードなしでも切り替えて終了する。
9. ウェイクワードなしの確定結果は、候補の提示中（候補があり、未確定）のときだけ番号を判定する。
10. ウェイクワードありの確定結果は、次の優先順で判定する。

| 優先 | 判定 | 動作 |
| :--- | :--- | :--- |
| 1 | 「警報オフ」「警報音オフ」「ミュート」 | 警報音を OFF（ON のとき切り替え）。「接近警報音をオフにしました。」 |
| 2 | 「警報オン」「警報音オン」 | 警報音を ON。「接近警報音をオンにしました。」 |
| 3 | 「正面補正」「正面リセット」「キャリブレーション」 | `recalibrateHeading()`。「正面方向をリセットしました。」 |
| 4 | 「ミラー反転」「左右反転」「上下反転」「投影切り替え」 | `cycleMirrorMode()`。「投影: …に切り替えました。」 |
| 5 | 終了語を含む | `exitNavigation()`、「ナビゲーションを終了しました。」を読み上げ |
| 6 | 詳細語を含む | 「詳細情報を調べています。少々お待ちください。」を読み上げ、`ask_details` を送信（現在地が取れているとき） |
| 7 | ウェイクワードの後ろに発話がある | 目的地・周辺検索を開始（8 章）。現在地が取れていなければ「現在地を取得中です。少々お待ちください。」 |
| 8 | 後ろに発話がない | `exitNavigation()` |

### 5.2 語句

| 種別 | 語句 |
| :--- | :--- |
| 翻訳トリガー語 | 「なんて書いている／書いてる／書いてある」（「何て」「何が」、ひらがな表記、「描いて」の表記ゆれを含む）、「読んで」「読み上げて」「翻訳して」「写真撮って」 |
| 航空写真 | ON：「航空写真オン／を オン／on／にして」「衛星写真オン／on／にして」。OFF：「航空写真オフ／をオフ／おふ／off」「衛星写真オフ／おふ／off」「通常地図」。ON/OFF の読み上げは「航空写真に変更しました。」「既存のマップに戻しました。」 |
| 終了語 | 「終了」「案内終了」「ナビ終了」「ストップ」「やめて」「おわり」 |
| 詳細語 | 「詳しく教えて」「位置について」「ここについて」 |
| 候補番号 | 1（1／一／いち）、2（2／二／に）、3（3／三／さん）、4（4／四／よん／し）。「番」「ばん」と、末尾の「です」「にして」「お願いします」等を許容。ひらがな 1 文字は「番」が必須 |

### 5.3 ウェイクワードと検索語の取り出し

- **ウェイクワードの検出（`findWakeWord`）**：全角英数字を半角にし、句読点と空白を除き、小文字にした文字列で、登録パターン（約 30 種）を部分一致で探す。「Hey Beki」「ヘイベキ」「ヘイビー」「ヘビキ」「へいべき」「ヒビキ」「ひびき」「平引き」「ベキ」「hey vickie」「beki」などの聞き間違いを含む。最も前で見つかったパターン（同位置なら長いほう）の直後以降を、検索語の候補とする。
- **検索語の抽出（`extractKeyword`）**：空白を除き、末尾の「案内して」「行きたい」「ナビして」「探して」「教えて」「連れて行って」「案内」「まで」等と、先頭の助詞（に・へ・まで・を・が・の）を除く。
- **別解釈の収集（`collectAlternatives`）**：認識結果の第 2 候補以降から同じ処理で検索語を作り、重複を除いて最大 5 件集める。
- **候補の読み上げの混入の除去（`stripCandidateSpeechEcho`）**：候補を読み上げている間は、読み上げ文を「。」「、」で区切った 3 文字以上の断片が認識結果に含まれていれば取り除く。

### 5.4 音声認識の制御

| 項目 | 内容 |
| :--- | :--- |
| 言語・設定 | `ja-JP`、`continuous = false`、`interimResults = true`、`maxAlternatives = 5` |
| 再開始 | 認識の終了（`onend`）から 140 ms 後、エラーから 250 ms 後。読み上げ中は再開始しない（候補の読み上げ中を除く） |
| 読み上げとの関係 | 読み上げの開始前に認識を止める（候補の読み上げのときを除く）。読み上げの終了から 200 ms 後に再開始 |
| 無音ハングの復旧 | 3.5 秒ごとに監視。認識が止まっている、または最後の反応から 10 秒を超えたら、認識を作り直す |
| マイクの許可なし | トップバーに「⚠️ マイクが許可されていません（HTTPS接続と権限を確認）」を出し、再開始しない |

## 6. 障害物検知の詳細

### 6.1 端末内の検知（現行の方式）

| 項目 | 内容 |
| :--- | :--- |
| 部品 | COCO-SSD（`base: "mobilenet_v2"`）。カメラの準備後に `initLocalObjectDetector` で読み込む。部品の読み込みに失敗、またはライブラリが未読み込みなら、「異常なし」の表示のまま検知しない |
| 推論の間隔 | 250 ms（推論中、または映像が未準備のときは飛ばす） |
| 検出 | `detect(video, 5, 0.48)`（最大 5 件、信頼度 0.48 以上） |
| 対象のクラス | person（歩行者）、bicycle（自転車）、car（車）、motorcycle（バイク）、bus（バス）、truck（トラック）、dog（犬）、traffic light（信号機）、stop sign（一時停止標識）、fire hydrant（消火栓）、chair（椅子）、couch（ソファ）、dining table（テーブル）、bench（ベンチ）、potted plant（植木鉢）、suitcase（スーツケース）、backpack（リュック）。上記以外は捨てる |
| 面積フィルタ | 検出枠の面積／映像の面積（`areaRatio`）が 0.015 未満、または 0.80 超は捨てる |
| 連続検出 | 同じクラスが連続 2 フレーム以上で見つかったものだけを採用（`REQUIRED_STREAK = 2`）。見つからなかったクラスの記録は消す |
| 正面の判定 | 枠の中心の横位置（0〜1）が 0.22〜0.78 のとき「正面」 |
| 乗り物 | bicycle・car・motorcycle・bus・truck |

危険レベルと危険度（`risk`。初期値は `areaRatio × 2.3`（乗り物）または `× 1.6`）：

| レベル | 条件 | 危険度 |
| :--- | :--- | :--- |
| Lv.3 | （乗り物で面積 0.14 以上）または 面積 0.34 以上 | `max(risk, 0.95)` |
| Lv.2 | （乗り物で面積 0.06 以上）または （正面で面積 0.15 以上） | `max(risk, 0.68)` |
| Lv.1 | 面積 0.04 以上 | `max(risk, 0.35)` |
| Lv.0 | それ以外 | そのまま |

- `localAiProximityLevel` は、採用した物体の危険度（最大 1.0）の最大値。`isLocalDangerActive` は、Lv.2 以上があるときだけ true。
- 警告文は、Lv.2 以上のうち危険度が最大のものについて、枠の中心の位置から「左前方」（0.38 未満）、「右前方」（0.62 超）、「正面」を選び、`{方向}に{ラベル}` とする。
- 画面の更新（`renderLocalDetectorUI`）：待機・ナビの両方の障害物カードで、警告文があれば赤色に、なければ「異常なし」にする。タグは `[Lv.n] ラベル (信頼度%)`（Lv.0 は接頭辞なし）。Lv.3 は強調色、Lv.2 は危険色、Lv.1 は黄色。
- **この警告文と検知結果は、音声で読み上げない**（警報音とカードの表示のみ）。

### 6.2 接近度と警報音

映像の接近の兆候（`computeVisualMetrics2D`。66 ms ごとに、80×45 のグレー画像を前回と比べる）：

| 項目 | 内容 |
| :--- | :--- |
| 向きの変化 | 画面の 5 列×3 行の小領域（幅 10・高さ 7 px。開始位置は x = 12 + 11×列、y = 10 + 9×行。コントラストが足りない領域は除く）ごとに、前回の画像との横ずれ（最大 ±10 px）を求め、中央値が 0.22 px 以上なら `yawDelta = 中央値 × (64 / 80)` 度（視野角 64°） |
| 接近の兆候（`loomingScore`） | `|yawDelta| < 0.8` のときだけ求める。中央の領域（x 22〜58、y 10〜35）の明るさの差の平均が 22.0 を超えたとき `min(1.0, (平均 − 22.0) / 30.0)`。それ以外は 0 |
| 更新 | 新しい値が現在より大きければ置き換え、小さければ 66 ms ごとに 0.05 ずつ下げる（0 まで） |

警報音（50 ms ごとの処理）：

| 項目 | 内容 |
| :--- | :--- |
| 接近度の更新 | `isLocalDangerActive` が false なら、各値を 0 にして表示も 0%。true なら `目標 = max(端末内検知の危険度, 映像の接近の兆候)`、`接近度 = 前回 × 0.45 + 目標 × 0.55` |
| 表示 | 接近度のバー（幅 = %）と「接近度 N%」。75% 以上は赤、55% 以上は黄、それ未満は緑（ラベルはシアン） |
| 鳴らす条件 | 警報音が ON、接近度が 0.55 以上、音声の読み上げ中でない、`AudioContext` が動作中 |
| 間隔 | `380 − ((接近度 − 0.55) / 0.45) × 285` ms（接近度を 0.55〜1.0 に丸めて計算。約 380〜95 ms） |
| 音 | 正弦波。周波数 `900 + 接近度 × 650` Hz。長さ 0.055 秒（接近度 0.85 以上）または 0.075 秒。音量は 0.001 から 0.24 まで 8 ms で立ち上げ、指数的に減衰 |
| 切り替え | ボタン（「警報音: ON/OFF」）または音声（5.1）。ON にしたときは、確認の音（接近度 0.68）を 1 回鳴らす |

### 6.3 サーバー側の検知（`detector_module.py`。現行の画面からは未使用）

#### 6.3.1 サーバーでの呼び出し

| 項目 | 内容 |
| :--- | :--- |
| 読み込み | `detector_module_2`（提供されていない）→ `detector_module` → 代替の関数（`{"objects": [], "warning_msg": None}` を返す） |
| 間引き | メッセージを処理するたびに `frame_counter` を加算し、`image` があって奇数のときだけ、デコードして `detect_objects` を呼ぶ |
| 結果の保持 | 結果が辞書なら `last_det_res` を更新する。偶数のとき、検知に失敗したとき、画像が無いときは、前回の結果を使う |
| 例外 | ログに残し、前回の結果を使い続ける |
| 応答 | `detector_msg` ← `warning_msg`、`detected_objects` ← `objects` |

現行の画面は `image: null` を送るので、この処理は呼ばれず、`detector_msg` は常に null になる（DD-10）。

#### 6.3.2 `detect_objects(frame)` の仕様

| 項目 | 内容 |
| :--- | :--- |
| 入力の検査 | `frame` が NumPy 配列で、空でなく、3 次元・3 チャンネルであること。そうでなければ `{"objects": [], "warning_msg": None, "max_danger_level": 0, "error": "入力画像が正しくありません"}` |
| モデル | `YOLO("yolov8n.pt")`（`MODEL_PATH`）。初回の呼び出しで読み込む。推論は `model(frame, verbose=False)`（`imgsz` の指定なし） |
| 信頼度 | 0.40 未満は捨てる |
| ラベル | 約 30 クラスの日本語名（人、自転車、車、バイク、バス、電車、トラック、信号機、消火栓、一時停止標識、ベンチ、鳥、猫、犬、馬、リュック、傘、バッグ、スーツケース、椅子、ソファ、植木鉢、テーブル、トイレ、テレビ、ノートパソコン、携帯電話、ボトル、カップ、本）。無いクラスは英語名のまま |
| 画面占有率（`area_ratio`） | 枠の面積／映像の面積（最大 1.0、小数第 3 位） |
| 距離の概算 | 物体の想定高さ（`OBJECT_HEIGHTS_M`。22 クラス。人 1.7、自転車 1.1、車 1.5、バイク 1.2、バス 3.0、電車 3.5、トラック 3.0、信号機 0.8、消火栓 0.6、一時停止標識 0.7、ベンチ 0.8、椅子 0.9、ソファ 0.9、植木鉢 0.6、テーブル 0.8、スーツケース 0.6、リュック 0.5、傘 0.9、犬 0.5、猫 0.3、ボトル 0.25、カップ 0.12。単位 m）と、垂直画角 50°（`CAMERA_VERTICAL_FOV`）から求めた焦点距離 `(映像の高さ / 2) / tan(25°)` を使い、`想定高さ × 焦点距離 / 枠の高さ` を `DISTANCE_CORRECTION_FACTOR`（1.0）で補正して小数第 1 位にする。想定高さが無いクラス、または不正な値なら `None` |
| 静止判定（`_check_is_static`） | 前フレームの同じクラスの物体のうち、中心（正規化した座標）が最も近いものとの距離が 0.035 未満なら静止。前フレームに同じクラスが無ければ、構造上動かないクラス（ベンチ、椅子、ソファ、植木鉢、テーブル、消火栓、一時停止標識、信号機、トイレ、テレビ、スーツケース）なら静止 |
| 並べ替え | `(危険レベル, 接近スコア, 占有率)` の降順 |

#### 6.3.3 危険レベルの判定（`_evaluate_danger_level`）

- 大きさのスコア：`clamp((占有率 − 0.03) / 0.25, 0, 1)`。距離のスコア：`clamp((3.2 − 距離) / 2.6, 0, 1)`（距離が無ければ 0）。基礎の危険度は両者の大きいほう。
- 静止している場合：基礎の危険度が 0.08 を超えれば `min(1, 基礎 × 1.25 + 0.12)`、そうでなければ基礎のまま。動いている場合は `基礎 × 0.85`。
- 大きい：占有率 0.22 以上、または距離 1.2 m 以下。中程度：占有率 0.11 以上、または距離 2.0 m 以下。注意：占有率 0.05 以上、または距離 3.0 m 以下。

| レベル | 条件 | 接近スコア |
| :--- | :--- | :--- |
| Lv.3（最高） | 静止 かつ 大きい | `max(スコア, 0.92)` |
| Lv.2（警戒） | （静止 かつ 中程度）、または （移動中 かつ 占有率 0.30 以上）、または 距離 0.9 m 以下 | `max(スコア, 0.65)` |
| Lv.1（注意） | 上記以外で「注意」に当てはまる | `min(スコア, 0.45)` |
| Lv.0（安全） | それ以外 | `min(スコア, 0.20)` |

`is_danger` は Lv.2 以上。戻り値は次のとおり。

| フィールド | 説明 |
| :--- | :--- |
| `objects` | `[{label, distance, area_ratio, is_static, danger_level, risk_score, is_danger}]` |
| `warning_msg` | 最大レベルが 2 以上のとき、先頭の物体について `[Lv.n] 動かない（または移動中）・ラベル（距離 m。距離が無ければ占有率 %）`。それ以外は null |
| `max_danger_level` | 0〜3 |
| `error` | 例外時のみ（`物体検知エラー: …`）。サーバーは参照しない |

音声アナウンス用の文は作らない（警報音と表示のみという設計）。単体で動かす場合は、`python detector_module.py`（Web カメラの映像に結果を重ねて表示。`q` で終了）。

## 7. カメラ翻訳の詳細

### 7.1 画面の処理（`captureAndTranslate`）

1. 翻訳中なら実行しない（トリガー側で、前回から 4 秒以内も実行しない）。
2. サーバー未接続なら「サーバーに接続されていません。」、カメラ未準備なら「カメラの準備ができていません。」を読み上げて終了する。
3. 動画が止まっていれば再生し、2 フレーム待つ。
4. 動画の最大辺が 640 を超える場合は、最大辺 640 に縮小して Canvas に描く。描くときに `blur(0.35px) contrast(1.06)` をかけ、JPEG の品質は 0.82。
5. 直前に送った画像と同じ署名なら、カメラのトラックを止めて取り直し（`startCameraStream`）、350 ms 待って撮り直す。
6. 翻訳カードを「翻訳しています...」にする。
7. `{translate_photo: true, image, epoch}` を送る。

### 7.2 サーバーの処理

1. `image` を OpenCV 画像にデコードする（失敗時は None）。`image` が無ければ None。
2. 別スレッドで `translate_image_text(frame)` を呼ぶ（部品が読み込めなければ代替の関数が、空の結果を返す）。
3. `{type: "translation_result", original_text, translated_text, epoch}` を返す。`original_text`・`translated_text` が無いときは空文字にする。

### 7.3 画面の受信処理

- 読み込み中の表示を解除し、翻訳カードに訳と「原文: …」のタグを出す。
- 訳があれば「「…」と書いてあります。」を読み上げ、なければカードに「文字が見つかりませんでした」を出して同じ文を読み上げる。

### 7.4 翻訳モジュール（`翻訳こんにゃく.py`）

| 項目 | 内容 |
| :--- | :--- |
| 起動時の処理 | ネットワークを IPv4 に固定する（`urllib3` の `allowed_gai_family` を差し替え。**同じプロセスの Yahoo!・OSRM への通信にも効く**）。`GEMINI_API_KEY` を環境変数から読む。モデル一覧（`models`）を 4 秒で取得し、`generateContent` に対応し、名前に `flash` を含み、`tts`・`image`・`audio`・`thinking`・`exp`・`preview` を含まないものから、`lite` を優先して名前の降順で先頭を選ぶ（`FASTEST_MODEL`）。キー未設定・取得失敗時は `gemini-2.5-flash-lite` |
| 画像の準備 | 最大辺 960 px に収め（縮小は `INTER_AREA`）、JPEG 品質 80 で Base64 にする |
| 要求 | `generateContent` へ画像とプロンプトを POST（`temperature` 0.0、`maxOutputTokens` 256、接続 5 秒・受信 15 秒）。キーは URL の `key=` に付ける。プロンプトは、はっきり写っている主要な文字を読み取って日本語に訳すこと、不鮮明な文字を推測で作らないこと、「原文: …」「翻訳: …」の 2 行だけを出すこと、文字が無ければ「なし」とだけ出すこと |
| 応答の解釈（`parse_labeled_response`） | 行頭が「原文:」「原文：」「翻訳:」「翻訳：」の行から取り出す。訳が空で、応答が「なし」以外なら、応答全体を訳とする |
| 戻り値 | `{original_text, translated_text, display_msg}`。`display_msg` は、原文があれば `【検出】…\n【翻訳】…`、なければ訳（サーバーは使わない） |
| 文字が無い | 原文・訳ともに空のとき、`{"", "", "---"}` |
| 画像が None | 訳に「カメラ画像を取得できませんでした」、`display_msg` は「画像なし」 |
| キー未設定 | 訳に「APIキーが未設定です（環境変数を確認してください）」、`display_msg` は「設定エラー」 |
| HTTP エラー・タイムアウト・例外 | 訳に「読み取りがタイムアウトしました。もう一度お試しください。」、`display_msg` は「通信エラー」（原因の区別なし） |
| ログ | 所要時間と原文・訳を標準出力に出す |

エラーの文も `translated_text` に入るため、画面はそれを「「…」と書いてあります。」と読み上げる（DD-07）。

## 8. 検索の詳細

### 8.1 再検索の要否

次のいずれかのとき、検索（または確定の処理）をやり直す。

- 整形後の検索語が前回と異なる。
- `is_confirmed` が前回と異なる。
- 案内結果のキャッシュ（`cached_nav_res`）が無い。

### 8.2 検索語の整形（`clean_noise_strictly`）

1. 括弧書きを除く。
2. 先頭のウェイクワード（「hey beki」「ヘイベキ」「ヘイビー」「ヘビキ」「hey」「beki」「ベキ」「ヘイ」「べき」「へい」など）を除く。
3. 「近くの」「周辺の」「おすすめの」「人気の」「美味しい」「案内して」「行きたい」「ナビして」「探して」「教えて」「連れて行って」等の定型句を除く。
4. 何かを除いたときは、前後の助詞（に・へ・と・を・が・の）と区切り文字を除く。
5. 結果が空なら、元の文字列を使う。

### 8.3 周辺検索の判定（`is_abstract_search`）

発話に「近く」「ちかく」「周辺」「しゅうへん」「このあたり」「この辺」「おすすめ」「人気」「ラーメン」「カフェ」「コンビニ」「ファミレス」「居酒屋」のいずれかを含めば、周辺検索とする。

### 8.4 検索語の一覧と読み仮名

- 検索語の一覧（`build_query_variants`）：主の検索語と別解釈を、それぞれ 8.2 の整形にかけ、重複を除き、最大 5 件（`MAX_VARIANTS`）にする。
- 読み仮名（`reading_of`）：空白と「・」を除き、ひらがな・カタカナだけならそのままひらがなに変換する。そうでなければ `janome` の読みを使い、失敗時は `pykakasi`、それも無ければカタカナ→ひらがなの変換のみ。結果は 4,096 件までキャッシュする。

### 8.5 Yahoo!ローカルサーチの検索（`search_destination_via_yahoo`）

| 手順 | 内容 |
| :--- | :--- |
| 1 | 各検索語について、読みと元の文字列の両方を検索語とする（重複除外）。最大 **8** 件のジョブにする |
| 2 | 4 並列で実行する。1 回の取得は最大 10 件、タイムアウト 5 秒。周辺検索のときは現在地から半径 5 km（`dist=5`）、距離順（`sort=dist`） |
| 3 | 名前と緯度経度（小数 4 桁）が同じ結果をまとめ、どの検索語でヒットしたかを記録する |
| 4 | 1 件も無ければ、緯度経度と距離の指定を外し、先頭 3 ジョブだけ再検索する（全国検索） |
| 5 | スコア（8.6）の昇順に並べる |
| 6 | 駅検索のフィルタ（8.7）をかける |
| 7 | 重複を排除する（8.8） |

HTTP のエラーやタイムアウトはログに残し、その分は空の結果として扱う。0 件のときは `([], 主の検索語)` を返す。Yahoo! の Client ID が空なら検索しない（ソースに直接書かれた値。DES-03）。動作確認には `test_yahoo.py`（15.3）を使う。

### 8.6 候補のスコア（小さいほど上位）

- 周辺検索のとき：現在地からの距離（km）をそのままスコアにする。
- それ以外のとき：`距離(km) × 0.2 + 名前の一致度 × 1.5 − 1.5 × (ヒットした検索語の数 − 1)`

名前の一致度は、各検索語の読みと、候補名の読み（括弧書きを除いたもの、Yahoo!の読みを含む）の組み合わせのうち最小のものを採用する。個々の値は、次の 2 つのうち小さいほうにする。

| 指標 | 値 |
| :--- | :--- |
| 一致の種類 | 完全一致 0.0／前方一致 1.0＋文字数差×0.1／末尾の部分一致 3.0＋文字数差×0.3／部分一致 6.0＋文字数差×0.5／それ以外 15.0＋文字数差（先頭の「JR」「じぇーあーる」は無視して比べる） |
| 編集距離 | `(1 − SequenceMatcher の類似度) × 15` |

第 2 候補以降の検索語でヒットした場合は、一致度に 0.5 を加える。

### 8.7 駅検索のフィルタ

検索語の読みが「えき」で終わる、または元の語が「駅」で終わるときは、候補名に次の語を含むものを除く。除いて 0 件になるときは、除かずに全候補を使う。

「店」「歯科」「クリニック」「医院」「病院」「カーブス」「ビル」「サロン」「スクール」「教室」「薬局」「駐車場」

### 8.8 重複の排除

並べ替えた順に見て、同じ名前、または既に残した候補から **150 m 未満**のものを除く（コードに直接書かれた値。ファクトシートは 80.0 m の `DEDUP_DISTANCE_M` と記す。DD-16）。

### 8.9 候補の整形（`generate_navigation_response`）

先頭から最大 4 件を `{id: 1〜4, name, lat, lon, distance_str}` に整形する。`distance_str` は 1 km 未満なら「◯◯m」、以上なら「◯.◯km」。

## 9. ルート案内の詳細

### 9.1 目的地の決め方（確定メッセージを受けたとき）

1. `selected` に名前・緯度・経度があり、名前が `destination` と一致する場合は、その 1 件を候補として使う。
2. そうでなく、キャッシュ済みの候補に同名のものがあれば、それを使う。
3. どちらでもなければ、再検索する。

### 9.2 ルートの計算と代替（`build_confirmed_nav`）

別スレッドで `get_navigation_instruction(dest_name, lat, lon, True, candidates, is_abstract)` を呼ぶ。結果が辞書で、`success` が真、かつ `route_coords` が空でなければ、その結果を使う。そうでなければ（例外を含む）、次の簡易案内に切り替える。

| 項目 | 簡易案内の内容 |
| :--- | :--- |
| ルート | 現在地、中間点、目的地の 3 点を結ぶ直線 |
| 案内文 | 「目的地「〇〇」まで約△△です。道路に沿って進んでください。」 |
| `action_icon` | `straight` |
| 目的地の選び方 | 名前の完全一致、次に部分一致、なければ先頭の候補 |

### 9.3 自動リルート

再検索が要らないとき、次の条件をすべて満たすと、ルートを計算し直す。

- `is_confirmed` が true。
- 候補（`cached_yahoo`）がある。
- 前回の計算地点が記録されている。
- 前回の計算地点から **30.0 m を超えて** 移動している（球面距離）。

計算し直すときは、前回の計算地点を更新し、`nav_speak` を false にして `build_confirmed_nav` を呼ぶ。`nav_speak` が false の間は、案内文を `speech_msg` に入れないので、読み上げられない。次に再検索が起きると、`nav_speak` は true に戻る。再計算のとき以外は `cached_nav_res` をそのまま返すので、`nav_msg` に含まれる「約〇〇m 先を右折」の距離は、再計算まで更新されない（DD-06）。

### 9.4 応答の組み立て

| 項目 | 内容 |
| :--- | :--- |
| 案内情報 | 目的地が設定されていれば、キャッシュから `nav_msg`、`dest_lat`、`dest_lon`、`route_coords`、`action_icon`、`candidates` を取り出す。確定済みで結果に `dest_name` があれば、`current_destination` をその名前に更新する |
| 未確定のとき | `nav_msg` は空文字、`route_coords` は空配列にする |
| `parsed_keyword` | `current_destination` |

`speech_msg` は、次の優先順で 1 つだけ選ぶ。

1. `detector_msg`（サーバー側検知の警告。現行の画面では常に null）
2. 確定済みで、案内文があり、`nav_speak` が true のとき、`nav_msg`
3. 未確定で、目的地があり、候補が 0 件のとき、「「〇〇」の候補が見つかりませんでした。」
4. 上記以外は null

### 9.5 画面の処理（`ws.onmessage`）

- 到着の判定（確定済み・ナビ表示中）：`arrived` が true、または `speech_msg`・`nav_msg` に「到着」を含むとき、`handleDestinationArrived` を実行して終了（9.8）。
- 候補（未確定のとき）：候補カードを描き、初回だけ「候補が N 件あります。1 番、〇〇、およそ △△。…番号を教えてください。」を、番号の割り込みを受け付ける形で読み上げる。
- ルート（確定済みのとき）：進行方向バナーを出し、`nav_msg` を表示して、矢印を「⬆」にし、地図を更新する。確定前、またはルートが空のときは、バナーと地図のルートを消す。
- 読み上げ：`speech_msg` が `detector_msg` と異なり、前回読み上げた文とも異なるときだけ読み上げる（DD-01）。

### 9.6 地図の描画（`updateMap`）

| 処理 | 内容 |
| :--- | :--- |
| 現在地マーカー | 現在地が取れるたびに更新する。ナビ画面でないときは、地図の中心を現在地へ移すだけ（ズーム 17.5） |
| 目的地マーカー | 赤（`#EA4335`）。目的地の座標が無ければルートと一緒に消す |
| 到着 | 確定済みで、現在地から目的地まで `ARRIVAL_THRESHOLD_M`（15 m）以内なら、到着として処理（9.8） |
| ルートスナップ | 現在地をルートの線分に投影し、垂線距離が `SNAP_M`（25 m）以内なら、投影点を現在地マーカーの位置にする。超えるときは、現在地からルートへつなぐ線を足す |
| 進行方向 | 表示位置から前方 `LOOKAHEAD_M`（20 m）先の点への方位角を求める（1 m 未満の移動では更新しない） |
| 平滑化 | 前回の向きと、`lerpAngle` により係数 0.4 で線形補間する（最短の回転方向） |
| ルート線 | GeoJSON の `LineString`。`route_coords` は `[緯度, 経度]` なので、`[経度, 緯度]` に入れ替える。縁取り（`route-outline`、太さ 11）と線（`route`、太さ 7）の 2 層。色は、通常が縁取り `#185ABC`・線 `#4285F4`、航空写真が縁取り `#000000`・線 `#00F3FF` |
| 地図の移動 | `easeTo`（ズーム 17.5、ピッチ 45、上余白は地図の高さの 35%・最大 80 px、300 ms、向きは平滑化後の値） |
| ルートが無いとき | 目的地が分かれば、現在地から目的地への直線の方位を使う |

### 9.7 ルート計算モジュール（`map_nav_module.py`）

#### 9.7.1 `get_navigation_instruction(destination_name, current_lat, current_lon, is_confirmed=False, raw_candidates=None, is_abstract=False)`

| 手順 | 内容 |
| :--- | :--- |
| 1 | 目的地名が空なら `_fail`（「目的地が指定されていません。」） |
| 2 | `raw_candidates` の各要素から、`name`（無ければ目的地名）、`lat`、`lon`（無ければ**現在地**）を取り出し、名前の重複を除いて候補にする。現在地からの距離（Haversine）と表示用の距離も付ける |
| 3 | 候補が 0 件なら `_fail`（「「〇〇」の場所が見つかりませんでした。」） |
| 4 | `is_abstract` が true、`is_confirmed` が false、候補が 2 件以上のとき、先頭 4 件の選択肢（`is_selection: true`）を返す。**サーバーは常に `is_confirmed = True` で呼ぶので、この分岐は使われない** |
| 5 | 目的地名に合う候補を選ぶ（完全一致 → 部分一致 → 先頭）。`fetch_osrm_route` でルートを求める |
| 6 | `{success: True, is_selection: False, nav_msg, dest_name, candidates: [], dest_lat, dest_lon, route_coords, action_icon}` を返す。例外時は `_fail`（「…のナビ作成中にエラーが発生しました。」） |

`_fail` の戻り値：`success: False`、`is_selection: False`、`nav_msg`（失敗の文）、`dest_name`、`candidates: []`、`dest_lat`・`dest_lon: None`、`route_coords: []`、`action_icon: "straight"`。サーバーは `success` が偽のとき、9.2 の簡易案内に切り替える。

#### 9.7.2 ルートの取得（`fetch_osrm_route`）

- 次のサーバーを順に試す：`https://routing.openstreetmap.de/routed-foot/route/v1/foot`、`https://router.project-osrm.org/route/v1/foot`。
- 要求：`{base}/{経度},{緯度};{経度},{緯度}?overview=full&geometries=geojson&steps=true`、タイムアウト 3.0 秒。
- ステータス 200 で、`routes[0].geometry.coordinates` が 2 点以上あれば採用する。座標を `[緯度, 経度]` に入れ替え、距離は `routes[0].distance`（無ければ Haversine）。`legs[0].steps` を案内文の生成に渡す。
- どちらも失敗したら、現在地と目的地の **2 点**の直線と、「目的地「〇〇」まで約△△です。道路に沿って進んでください。」、`straight` を返す（この場合も `success: True`。サーバーの 3 点の代替には切り替わらない。DD-13）。

#### 9.7.3 案内文の生成（`_parse_next_maneuver`）

| 条件 | 案内文 | アイコン |
| :--- | :--- | :--- |
| 残り距離が 15.0 m 以下 | 「目的地「〇〇」の付近に到着しました。」 | `arrive` |
| `steps` が 2 件未満 | 「目的地「〇〇」まで約△△です。道路に沿って進んでください。」 | `straight` |
| 次の step が `arrive` | 「あと約△△で目的地「〇〇」に到着します。」（△△ は現在の step の距離） | `arrive` |
| それ以外 | 現在の step の距離が 10 m 以下なら「まもなく{動作}です。」、そうでなければ「約△△先を{動作}です。」。末尾に「（目的地まで残り約□□）」 | 動作に応じる |

動作とアイコン（次の step の `maneuver.modifier`。不明は「直進」・`straight`）：

| `modifier` | 動作 | アイコン |
| :--- | :--- | :--- |
| `left` | 左折 | `left` |
| `slight left` | 斜め左方向 | `slight_left` |
| `sharp left` | 大きく左折 | `left` |
| `right` | 右折 | `right` |
| `slight right` | 斜め右方向 | `slight_right` |
| `sharp right` | 大きく右折 | `right` |
| `uturn` | Uターン | `uturn` |
| `straight` | 直進 | `straight` |

距離の表示（`format_distance`）：1 km 未満は「◯◯m」、以上は「◯.◯km」。

### 9.8 到着と自動終了

- 画面は、確定済みで、現在地が目的地から 15 m 以内になったとき、または応答に「到着」を含む文があるときに、`handleDestinationArrived` を実行する。
- `handleDestinationArrived`：ナビ中で確定済みのときだけ動く。`exitNavigation()` で待機へ戻したあと、「〇〇 の周辺に到着しました。案内を終了します。」（サーバーの文があればそれ）を読み上げる。
- サーバーの案内文は再計算のときだけ更新されるため、「付近に到着しました」の文が応答に載るのは、ちょうど再計算した時点に限られる（DD-06）。実際の到着の判定は、画面の 15 m の距離判定が中心になる。

## 10. 施設詳細・ナビ終了の詳細

### 10.1 施設詳細

1. 画面が、ウェイクワードの検知で `cancelAllOperations` を実行する。このとき、直前の目的地を `detailsTarget` に退避する。
2. 画面が「詳細情報を調べています。少々お待ちください。」を読み上げ、`{ask_details: true, destination: detailsTarget, lat, lon, epoch}` を送る。
3. サーバーは、対象を `destination`、なければ `current_destination`、それもなければ「現在地」とする。
4. 固定文「〇〇 周辺の案内情報です。」を `speech_msg` と `nav_msg` に入れ、`detail_info` として返す。
5. 画面が、`nav_msg` をバナーの文言に反映し、`speech_msg` を読み上げる。

ファクトシートは、手順 4 で `gemini-2.5-flash` が 2〜3 文の解説を作ると記す。提供された `server.py` には無い（基本付録 A、DD-16）。

### 10.2 ナビ終了・キャンセル

| 関数 | 処理 |
| :--- | :--- |
| `resetAllUI` | `navEpoch` を加算し、読み上げの停止、地図ルートの消去（目的地マーカー・目的地座標・向きの記録を含む）、進行方向バナーと候補リストの非表示を行う |
| `cancelAllOperations` | `detailsTarget` に目的地を退避し、`resetAllUI`、画面の状態のクリア、リセットメッセージの送信を行う |
| `exitNavigation` | `cancelAllOperations` のあと、待機ダッシュボードを表示し、手動入力を空にし、トップバーを案内文に戻す |

サーバーは、`reset` が true または `destination` が空のメッセージを受けると、接続ごとの状態をすべて初期化する（3.2 の初期値に戻す。ただし `last_is_abstract`・`last_det_res`・`frame_counter` は初期化しない）。

## 11. 画面の詳細

### 11.1 要素の ID

| 領域 | ID |
| :--- | :--- |
| 開始画面 | `startOverlay` |
| 共通トップバー | `micStatus`、`alarmToggleBtn`、`mirrorToggleBtn`（「正面補正」ボタンは ID なし） |
| 待機ダッシュボード | `startDashboard`、`digitalClockMain`、`digitalClockSec`、`compactDateDisplay`、`cityWeatherDisplay`、`startDangerCard`（`startDetectorMsg`、`startProxLabel`、`startProxBar`、`startObjectTags`）、`startTransCard`（`startTransMsg`、`startTransTags`） |
| ナビダッシュボード | `navDashboard`、`navBanner`（`navArrow`、`navMsg`）、`destDisplay`、`candidateList`、`manualDest`、`aerialToggleBtn`、`map`、`navDangerCard`（`navDetectorMsg`、`navProxLabel`、`navProxBar`、`navObjectTags`）、`navTransCard`（`navTransMsg`、`navTransTags`） |
| 撮影・解析用（非表示） | `video`、`canvas`、`flowCanvas`（80×45）。動きの検出の確認用の点（`camTrackDot`）は、コードが参照するが、提供された HTML には要素が無い |

待機画面の時計は、デジタル時計（`HH:MM` と秒）と日付・曜日で、1 秒ごとに更新する。v1.0 にあったアナログ時計・カレンダー表は無い。

### 11.2 地名と気温（`updateLocalCityAndWeather`）

- 位置を取得するたびに呼ぶが、前回の取得から 1 km 未満、かつ 10 分未満なら取得しない。
- 地名：Nominatim の逆ジオコーディング（`format=jsonv2`、`accept-language=ja`）の `city`、`town`、`village`、`ward`、`suburb`、`province` の順に最初のもの。取れなければ「現在地」。
- 気温：Open-Meteo の `current_weather` の `temperature`（四捨五入）。「: +12°C」の形で地名のあとに付ける。取れなければ付けない。
- 位置情報が許可されていなければ「位置情報未許可」、Geolocation 非対応なら「GPS非対応」と表示する。

### 11.3 使う Web API の設定

| API | 設定 |
| :--- | :--- |
| 音声認識 | 5.4 |
| 音声合成 | `ja-JP`、速度 1.1、音量 1.0。日本語の音声（`ja-JP` を優先）を探して使う。読み上げの前に前の音声を止め、50 ms 後に開始。終了が通知されないときの保険として、`max(3000, 文字数 × 180 + 2000)` ms で完了扱いにする |
| 起動の処理 | 開始画面のタップで、`AudioContext` の再開・音声合成の解除・「起動しました。ご用件をどうぞ。」の読み上げ・画面の常時点灯（Wake Lock。失敗は無視）を行う。以降のタップでも、音声の解除を試みる |
| カメラ | 背面カメラ（`environment`、`ideal`）、理想 1280×720、連続オートフォーカスを要求、音声なし |
| 位置情報 | `getCurrentPosition` と `watchPosition`（高精度モード、`maximumAge` 0、タイムアウト 15 秒）。取得のたびに `updateMap` と地名・気温の更新を呼ぶ。最初の取得で精度 1,000 m 超のものは捨てる |
| 方位 | `deviceorientationabsolute`・`deviceorientation`。iOS は `webkitCompassHeading`、それ以外は `360 − alpha`。縦画面のときは 270° を加える（DD-15） |
| 地図 | MapLibre GL JS。スタイルは `https://tiles.openfreemap.org/styles/liberty`。航空写真は国土地理院の `seamlessphoto` タイル（256 px、最大ズーム 18）をルート線の下に重ね、明るさ 0.9・コントラスト 0.15。初期の中心は東京駅付近（139.7671、35.6812）、ズーム 15、ピッチ 45 |
| 表示設定の保存 | `localStorage` に `arMirrorIdx`、`arAerialPhotoOn` |

### 11.4 受信時の更新の規則（`ws.onmessage`）

1. `epoch` があり、現在の `navEpoch` と違うものは破棄する（すべての `type` が対象）。
2. `translation_result`：7.3 のとおり。
3. `detail_info`：`nav_msg` があればバナーの文言に反映、`speech_msg` があれば読み上げる。
4. `analysis_result`：ナビ画面を表示中のときだけ処理する（待機中は何もしない）。到着の判定、目的地表示の更新、候補・ルート・読み上げの更新を、9.5 のとおり行う。**障害物の項目（`detector_msg`・`detected_objects`）は表示に使わない**（端末内の検知の表示が正）。

### 11.5 投影・地図の表示切り替え

| 項目 | 内容 |
| :--- | :--- |
| 投影の反転 | 「通常」「左右反転」「上下反転」「180°反転」を順に切り替える（ボタンまたは音声）。`body` に `mirror-x`／`mirror-y`／`mirror-xy` を付け外しする。番号を `localStorage` に保存し、次回の起動で復元 |
| 航空写真 | ボタン（「航空写真: ON/OFF」）または音声で切り替える。ON のとき、航空写真のレイヤーを表示し、ルート線の色を切り替える（9.6）。状態を `localStorage` に保存。スタイルの再読み込み（`style.load`）のたびに、レイヤーを作り直して状態を適用する |
| 正面補正 | 向きの推定値のリセット（DD-15）。ボタンまたは音声 |
| キー操作 | 左右の矢印キーで `manualSimOffset` を ±15° 動かす（開発・シミュレーション用。入力欄の操作中は無効） |

## 12. エラー処理の詳細

| 事象 | 対応 |
| :--- | :--- |
| 不正な JSON・辞書でないメッセージ | 無視して次のメッセージを待つ。応答は返さない |
| `lat` / `lon` が数値でない | 既定値（33.2382、131.6126）を使う |
| 画像のデコードの失敗 | None として扱い、その回の検知を行わない |
| `detect_objects` の例外 | ログに残し、前回の検知結果を使い続ける |
| `ultralytics` が無い／`detector_module` が読み込めない | 代替の関数（空の結果）に切り替わる。ログは出ない（DD-14） |
| 端末内の検知モデルが読み込めない | `console.warn` を出し、検知なしのまま動く |
| Yahoo!検索のタイムアウト・HTTP エラー・例外 | ログに残し、空の結果として扱う。全ジョブが空なら全国検索に切り替える |
| 候補が 0 件 | 「「〇〇」の候補が見つかりませんでした。」を読み上げる |
| ルート計算の失敗・ルートが空・例外 | 3 点の直線ルートと簡易の案内文に切り替える（9.2） |
| OSRM の全サーバーが失敗 | 部品の中で 2 点の直線ルートと簡易の案内文を返す（9.7.2） |
| 翻訳対象の文字が無い | 「文字が見つかりませんでした。」を表示・読み上げ |
| 翻訳の部品のエラー・キー未設定 | エラーの文が訳文として表示・読み上げられる（7.4、DD-07） |
| サーバー未接続での翻訳要求 | 「サーバーに接続されていません。」を読み上げ |
| カメラ未準備での翻訳要求 | 「カメラの準備ができていません。」を読み上げ |
| カメラの取り直しの失敗 | `console.warn` を出し、そのまま送る |
| 位置情報のエラー | `console.warn` を出す。まだ位置が無ければ「位置情報未許可」を表示 |
| 地名・気温の取得の失敗 | `console.warn` を出し、地名は「現在地」、気温は表示なし |
| 音声認識のエラー | `console.warn` を出す。マイクの許可なし以外は、250 ms 後に再開始する |
| ルートの描画の例外 | `console.warn` を出し、描画を飛ばす |
| WebSocket の切断（サーバー側） | 切断をログに残して終了。ほかの例外もログに残す |
| WebSocket の切断（画面側） | 再接続の処理も、切断の通知もない。ページの再読み込みが要る（基本 DES-04） |

## 13. 設定値一覧

| 項目 | 値 | 場所 |
| :--- | :--- | :--- |
| サーバーのポート | 8000（`0.0.0.0`） | `server.py`、`Dockerfile` |
| 既定の位置（サーバー） | 33.2382、131.6126 | `server.py`（画面側は初期値 null） |
| 定期メッセージの送信間隔 | 1,000 ms（画像なし） | `index.html` |
| 翻訳用フレーム | 最大辺 640 px、JPEG 品質 0.82 | `index.html` |
| 翻訳トリガーの間隔の制限 | 4,000 ms | `index.html` |
| 翻訳モジュールの画像 | 最大辺 960 px、JPEG 品質 80、`maxOutputTokens` 256、タイムアウト 接続 5 秒・受信 15 秒 | `翻訳こんにゃく.py` |
| 端末内検知の間隔・信頼度・連続 | 250 ms／0.48／2 回 | `index.html` |
| 端末内検知の面積フィルタ | 0.015 未満・0.80 超を除外 | `index.html` |
| 接近度の解析 | 80×45、66 ms、視野角 64°、中央値のしきい値 0.22、差分のしきい値 22.0 | `index.html` |
| 警報音の開始・間隔・周波数 | 接近度 0.55 以上、約 380〜95 ms、900〜1,550 Hz | `index.html` |
| サーバー側検知の間引き | `frame_counter` が奇数のとき（画像があるときのみ） | `server.py` |
| サーバー側検知の信頼度・画角 | 0.40／垂直 50° | `detector_module.py` |
| 静止判定のしきい値 | 中心の移動が画面幅の 0.035 未満 | `detector_module.py` |
| 危険判定の占有率 | 大 0.22、中 0.11、注意 0.05、移動中の Lv.2 0.30 | `detector_module.py` |
| 危険判定の距離 | 大 1.2 m、中 2.0 m（`DANGER_DISTANCE_M`）、注意 3.0 m、Lv.2 の至近 0.9 m | `detector_module.py` |
| リルートの距離（`REROUTE_DISTANCE_M`） | 30.0 m | `server.py` |
| 検索語の最大数（`MAX_VARIANTS`） | 5 | `server.py` |
| Yahoo!検索 | 1 回 10 件、5 秒、最大 8 ジョブ、4 並列、周辺検索は半径 5 km | `server.py` |
| 重複の排除 | 同名、または 150 m 未満 | `server.py` |
| 候補の最大件数 | 4 | `server.py` |
| 読み変換のキャッシュ | 4,096 件（`lru_cache`） | `server.py` |
| OSRM | 2 サーバー、各 3.0 秒、到着の判定 15.0 m | `map_nav_module.py` |
| `SNAP_M` / `LOOKAHEAD_M` / `ARRIVAL_THRESHOLD_M` | 25 m／20 m／15 m | `index.html` |
| 方位の補間係数 | 0.4 | `index.html` |
| 地図 | ズーム 17.5、ピッチ 45、`easeTo` 300 ms | `index.html` |
| 地名・気温の再取得 | 1 km 以上動く、または 10 分経過 | `index.html` |
| 読み上げの速度 | 1.1 | `index.html` |
| 認識テキストの表示の保持 | 4,000 ms | `index.html` |
| 音声認識の再開始・監視 | 140 ms（終了時）／250 ms（エラー時）／3.5 秒ごとに監視・10 秒無反応で作り直し | `index.html` |

## 14. 詳細設計の未決事項

仕様書との差分は基本 16.1、設計全体の未決事項は基本 16.2 を見る。ここには、実装の細かい動作で確かめたいものだけを置く。

### 14.1 v1.0 の事項の状況

| ID | 事項 | 状況 |
| :--- | :--- | :--- |
| DD-01 | 同じ文を続けて読み上げない処理（`lastSpokenText`）のため、同じ警告・案内が続いても 2 回目以降は読み上げられない | **継続**。サーバー側の危険警告が現行の画面では無いので、影響は案内文に限られる |
| DD-02 | 待機中は定期メッセージの `reset` が毎秒 true になり、サーバーの状態が毎秒初期化される | **継続**（画像を送らなくなったので、通信量はさらに小さい）。意図した動作かの確認が要る |
| DD-03 | 施設詳細の対象は直前の目的地（`detailsTarget`）。未設定のときは「現在地」になる | **継続** |
| DD-04 | `frame_counter` は画像なしのメッセージでも進み、推論の間隔が一定にならない | **解消（実質）**：現行の画面は画像を送らず、サーバー側の検知が動かないため。サーバー側の検知を復活させる場合（DES-11）は再検討 |
| DD-05 | 認識結果から読み上げ文を取り除く処理は、利用者の発話が読み上げ文を含むときに、発話の一部を消す | **継続**。候補の読み上げの断片の除去（5.3）が加わった。実地で確かめる |

### 14.2 v2.0 で追加した事項

| ID | 事項 |
| :--- | :--- |
| DD-06 | 案内文（次の曲がり角までの距離、「到着」の文）は、30.0 m を超えて動いて再計算したときだけ更新される。歩きながら表示が古くなる。更新の頻度（または画面側での距離の再計算）をどうするか |
| DD-07 | 翻訳の部品のエラー・キー未設定・タイムアウトの文が `translated_text` に入るため、画面が「「読み取りがタイムアウトしました。」と書いてあります。」と読み上げる。エラーを訳と区別して返す形にするか |
| DD-08 | 画面は `data.arrived` を見るが、サーバーは送らない。到着は、画面の 15 m の判定と、案内文の「到着」の文字で決まる。フィールドを実装するか、画面から外すか |
| DD-09 | 画面は `action_icon` を使わず、矢印は常に「⬆」。曲がり角のアイコン（`left`・`right` など）を画面に反映するか |
| DD-10 | 現行の画面はサーバーへ画像を送らないため、`frame_counter`・`last_det_res`・`detector_msg`・`detected_objects`・サーバー側の危険警告の優先（9.4 の 1）が、実質使われない。残すか、整理するか（基本 DES-11 と同じ問題） |
| DD-11 | 候補リストの描画（`renderCandidates`）が、検索結果の名前を `innerHTML` に埋め込む（エスケープなし）。`innerText` またはエスケープ処理にするか |
| DD-12 | 端末内検知の警告文は読み上げず、警報音とカード表示のみ。視覚に頼れない利用者向けに、方向つきの音声警告を追加するか（`detector_module.py` は「音声アナウンスなし」の方針で作られている） |
| DD-13 | OSRM が全部失敗したとき、部品の中の 2 点の直線ルートが `success: True` で返るため、サーバーの 3 点の代替（中間点つき）に切り替わらない。代替ルートの作り方が 2 か所に分かれている。どちらかにまとめるか |
| DD-14 | `requirements.txt` に `ultralytics` が無く、`detector_module` の読み込みが `ImportError` になって、ログなしで代替の関数に切り替わる（サーバー側の検知が静かに無効になる）。依存に追加するか、サーバー側の検知を外すか。コンテナには `yolov8n.pt`（約 6.5 MB）が同梱される |
| DD-15 | 画面は、端末の方位・歩いた向き・映像の左右の動きから向きを推定し、「正面補正」やキー操作の値も持つが、提供された画面のコードでは、これらを地図の向きや矢印に使っていない（地図の向きはルート上の前方の点から決まる）。使う予定か、整理するか。`camTrackDot` の要素も無い |
| DD-16 | ファクトシートの記述（Gemini によるクエリ展開・施設詳細、Nominatim による施設検索、Overpass ＋ A\*、80 m の重複排除、ジョブ上限 14、`escapeHtml`、`google-genai`）が、提供されたコードに無い。最新版のコードを受け取ったら、8・9・10 章を更新する |
| DD-17 | `server.py` の末尾に文法エラーとなる余分な文字列（` ```[cite: 11] `）がある。このままでは起動せず、`test_yahoo.py` も動かない（基本 DES-10）。修正後に、起動と 1 通りの通しを確認する |
| DD-18 | 翻訳モジュールが、`urllib3` の `allowed_gai_family` をプロセス全体で IPv4 固定に差し替える。同じプロセスの Yahoo!・OSRM への通信（IPv6 のみの環境）にも影響する。意図した範囲か |
| DD-19 | 翻訳モジュールが、Gemini の URL に API キーを付けて呼ぶ。通信のログやエラー文（`res.text` の先頭 120 文字）にキーが残る恐れがある。ヘッダーでの受け渡しにするか |
| DD-20 | `detector_module.py` の前フレームの記録（`_prev_tracks`）がプロセス全体で 1 つのため、複数の接続が同時に使うと静止判定が混ざる（サーバー側の検知を復活させる場合） |
| DD-21 | `detect_objects` が `error` キーを返しても、サーバーは参照せず、利用者にも通知されない |
| DD-22 | 定期メッセージは現在地が取れるまで送らないため、位置情報を拒否した場合、リセット以外のサーバーとのやり取りが始まらない（検索・翻訳のうち、現在地が要る操作は「現在地を取得中です」の読み上げで止まる。翻訳は現在地が無くても動く） |

## 15. 配布・起動の詳細

### 15.1 `Dockerfile`

| 項目 | 内容 |
| :--- | :--- |
| ベース | `python:3.11-slim` |
| OS パッケージ | `libgl1`、`libglib2.0-0`（`--no-install-recommends`。インストール後に apt のキャッシュを削除） |
| 作業ディレクトリ | `/app` |
| 手順 | `requirements.txt` をコピーして `pip install --no-cache-dir -r requirements.txt` → 残りを `COPY . .`（`yolov8n.pt`、`index.html` などを含む） |
| ポート | `EXPOSE 8000` |
| 起動 | `uvicorn server:app --host 0.0.0.0 --port 8000 --proxy-headers` |
| 環境変数 | `GEMINI_API_KEY` は、`docker run -e` などで渡す（イメージに入れない）。Dockerfile には記載がない |
| 備考 | ヘルスチェック、非 root での実行、マルチステージ化は無い。`COPY . .` には除外設定（`.dockerignore`）が提供されていない |

### 15.2 `requirements.txt`

`fastapi`、`uvicorn[standard]`、`websockets`、`opencv-python-headless`、`numpy`、`requests`、`janome`、`pykakasi`（バージョンの指定なし）。`ultralytics` は含まれない（DD-14）。

### 15.3 `test_yahoo.py`

`server` から `YAHOO_CLIENT_ID` を読み込み（`server.py` の文法エラーが解消するまで動かない。DD-17）、`https://map.yahooapis.jp/search/local/V1/localSearch` に、検索語「アフリカンサファリ」「あふりかんさふぁり」「九州自然動物公園」を、「位置あり（緯度 33.2382、経度 131.6126）」と「全国（位置なし）」の 2 通りで照会し（結果 10 件、タイムアウト 8 秒）、ステータスと名称を標準出力に出す。自動の判定（合否）は無い。

---

詳細設計書で扱う処理の、部品の間のやり取りは、基本設計書の 4.4（起動）、5〜9 章（シーケンス図）に載せている。

文書の更新履歴：v1.0（2026-11-19）初版。v2.0（2026-12-16）3 モジュールの内部仕様、端末内検知・警報音・接近度、地図・航空写真・天気、到着の自動終了、コンテナ構成を追加。未決事項を整理。
