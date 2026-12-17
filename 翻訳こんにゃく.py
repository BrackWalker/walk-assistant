import os
import re
import time
import socket
import base64
import cv2
import requests
import urllib3.util.connection as urllib3_cn

# 施設・学内Wi-FiでのIPv6接続待ちを回避しIPv4を強制
def _allowed_gai_family():
    return socket.AF_INET

urllib3_cn.allowed_gai_family = _allowed_gai_family

# APIキーはコードに書かず、環境変数から読み込む
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "")

# TCP/SSL接続を使い回して通信オーバーヘッドを削減するSession
_session = requests.Session()
_session.headers.update({"Content-Type": "application/json"})
# SEC-02: URLクエリ(?key=...)ではなくヘッダーでAPIキーを送信
if GEMINI_API_KEY:
    _session.headers.update({"x-goog-api-key": GEMINI_API_KEY})

HAS_ALPHABET_RE = re.compile(r"[A-Za-z]")


def detect_fastest_gemini_model() -> str:
    """APIキーで実際に使える最速のflash-lite系モデルを特定する"""
    default_model = "gemini-2.5-flash-lite"
    if not GEMINI_API_KEY:
        return default_model

    try:
        url = "https://generativelanguage.googleapis.com/v1beta/models"
        res = _session.get(url, timeout=4)
        if res.status_code == 200:
            models = res.json().get("models", [])
            valid_names = []
            for m in models:
                methods = m.get("supportedGenerationMethods", [])
                name = m.get("name", "").replace("models/", "")
                if "generateContent" in methods and "flash" in name.lower():
                    if not any(ng in name.lower() for ng in ["tts", "image", "audio", "thinking", "exp", "preview"]):
                        valid_names.append(name)

            if valid_names:
                # タイムアウトを防ぐため最速のflash-liteを最優先で選択
                lites = sorted([n for n in valid_names if "lite" in n.lower()], reverse=True)
                normals = sorted([n for n in valid_names if "lite" not in n.lower()], reverse=True)
                chosen = (lites + normals)[0]
                print(f"[Gemini初期化] 最速モデルを選択: {chosen}", flush=True)
                return chosen
    except Exception as e:
        print(f"[Gemini初期化] モデル一覧取得スキップ: {e}", flush=True)

    return default_model


FASTEST_MODEL = detect_fastest_gemini_model()


def resize_image(frame, max_side=960):
    h, w = frame.shape[:2]
    if max(h, w) <= max_side:
        return frame
    scale = max_side / float(max(h, w))
    return cv2.resize(frame, (int(w * scale), int(h * scale)), interpolation=cv2.INTER_AREA)


def parse_labeled_response(reply_text: str) -> tuple[str, str]:
    """Geminiの返答から原文と日本語訳を抽出する"""
    orig = ""
    trans = ""
    for line in reply_text.splitlines():
        line_s = line.strip()
        if line_s.startswith("原文:"):
            orig = line_s[3:].strip()
        elif line_s.startswith("原文："):
            orig = line_s[3:].strip()
        elif line_s.startswith("翻訳:"):
            trans = line_s[3:].strip()
        elif line_s.startswith("翻訳："):
            trans = line_s[3:].strip()

    if not trans and reply_text.strip() and reply_text.strip() != "なし":
        trans = reply_text.strip()
    return orig, trans


def translate_image_text(frame, target_lang="ja"):
    if frame is None:
        return {
            "original_text": "",
            "translated_text": "カメラ画像を取得できませんでした",
            "display_msg": "画像なし"
        }

    if not GEMINI_API_KEY:
        return {
            "original_text": "",
            "translated_text": "APIキーが未設定です（環境変数を確認してください）",
            "display_msg": "設定エラー"
        }

    t0 = time.time()
    try:
        # 精度と通信速度のバランスが良い960px・JPEG品質80に設定
        resized_frame = resize_image(frame, max_side=960)
        ok, buffer = cv2.imencode(".jpg", resized_frame, [int(cv2.IMWRITE_JPEG_QUALITY), 80])
        if not ok:
            raise RuntimeError("JPEG変換失敗")

        img_b64 = base64.b64encode(buffer).decode("utf-8")
        prompt = (
            "画像内にはっきりと写っている主要な文字を読み取り、日本語に翻訳してください。\n"
            "不鮮明な文字を推測で作らないでください。\n"
            "以下の2行のみ出力してください。\n"
            "原文: 元のテキスト\n"
            "翻訳: 日本語訳\n"
            "※文字がなければ「なし」とのみ出力。"
        )

        url = f"https://generativelanguage.googleapis.com/v1beta/models/{FASTEST_MODEL}:generateContent"
        payload = {
            "contents": [{
                "parts": [
                    {"inlineData": {"mimeType": "image/jpeg", "data": img_b64}},
                    {"text": prompt}
                ]
            }],
            "generationConfig": {
                "temperature": 0.0,
                "maxOutputTokens": 256
            }
        }

        # 通信遅延でも途中で切れないよう受信タイムアウトを15秒に設定
        res = _session.post(url, json=payload, timeout=(5.0, 15.0))
        if res.status_code != 200:
            raise RuntimeError(f"HTTP {res.status_code}: {res.text[:120]}")

        res_json = res.json()
        reply = res_json["candidates"][0]["content"]["parts"][0]["text"].strip()
        orig, trans = parse_labeled_response(reply)
        elapsed = time.time() - t0

        print(f"[Gemini高速翻訳完了: {elapsed:.2f}秒] 原文: {orig} -> 訳文: {trans}", flush=True)

        if not orig and not trans:
            return {"original_text": "", "translated_text": "", "display_msg": "---"}

        return {
            "original_text": orig,
            "translated_text": trans,
            "display_msg": f"【検出】{orig}\n【翻訳】{trans}" if orig else trans
        }

    except Exception as e:
        elapsed = time.time() - t0
        print(f"[翻訳タイムアウト/エラー: {elapsed:.2f}秒] {e}", flush=True)
        return {
            "original_text": "",
            "translated_text": "読み取りがタイムアウトしました。もう一度お試しください。",
            "display_msg": "通信エラー"
        }