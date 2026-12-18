import os
import sys
import time
import base64
import json
import logging
import asyncio
import re
import math
import difflib
from functools import lru_cache
from concurrent.futures import ThreadPoolExecutor

import cv2
import requests
import numpy as np
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse

if sys.platform == "win32":
    from asyncio.proactor_events import _ProactorBasePipeTransport
    _old_call_connection_lost = _ProactorBasePipeTransport._call_connection_lost

    def _silenced_call_connection_lost(self, exc=None):
        try:
            _old_call_connection_lost(self, exc)
        except (ConnectionResetError, OSError):
            pass

    _ProactorBasePipeTransport._call_connection_lost = _silenced_call_connection_lost

try:
    from janome.tokenizer import Tokenizer
    tokenizer = Tokenizer()
except ImportError:
    tokenizer = None

try:
    import pykakasi
    kakasi = pykakasi.kakasi()
except ImportError:
    kakasi = None

# SEC-02: 環境変数から読み込み（コード内に直書きしない）
YAHOO_CLIENT_ID = os.environ.get("YAHOO_CLIENT_ID", "")
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "")
STORE_KEYWORDS = ["店", "歯科", "クリニック", "医院", "病院", "カーブス", "ビル", "サロン", "スクール", "教室", "薬局", "駐車場"]

DEFAULT_LAT = 33.2382
DEFAULT_LON = 131.6126
REROUTE_DISTANCE_M = 15.0
MAX_WS_MESSAGE_CHARS = 2_000_000
TRANSLATE_MIN_INTERVAL_S = 3.0
MAX_VARIANTS = 5
KANA_ONLY_RE = re.compile(r"^[ぁ-ゖァ-ヺー]+$")

try:
    from detector_module_2 import detect_objects
except ImportError:
    try:
        from detector_module import detect_objects
    except ImportError:
        def detect_objects(frame):
            return {"objects": [], "warning_msg": None}

try:
    from 翻訳こんにゃく import translate_image_text, FASTEST_MODEL as GEMINI_MODEL, _session as GEMINI_SESSION
except ImportError:
    GEMINI_MODEL = "gemini-2.5-flash-lite"
    GEMINI_SESSION = None
    def translate_image_text(frame):
        return {"original_text": "", "translated_text": "", "display_msg": "テキストは検出されませんでした"}

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("server")

if not YAHOO_CLIENT_ID:
    logger.warning("環境変数 YAHOO_CLIENT_ID が設定されていません。目的地検索が無効になります。")

app = FastAPI()


@app.get("/")
async def get():
    if os.path.exists("index.html"):
        with open("index.html", "r", encoding="utf-8") as f:
            return HTMLResponse(content=f.read())
    return HTMLResponse(content="<h1>エラー: index.htmlが見つかりません。</h1>", status_code=404)


def is_abstract_search(raw_text: str) -> bool:
    if not raw_text:
        return False
    abstract_keywords = ["近く", "ちかく", "周辺", "しゅうへん", "このあたり", "この辺", "おすすめ", "人気", "ラーメン", "カフェ", "コンビニ", "ファミレス", "居酒屋"]
    return any(kw in raw_text for kw in abstract_keywords)


WAKE_WORD_PATTERNS = [
    r"hey\s*beki", r"ヘイ\s*ベキ", r"ヘイベキ", r"ヘイビー", r"ヘビキ",
    r"hey", r"beki", r"ベキ", r"ヘイ", r"へいべき", r"べき", r"へい",
]

NOISE_PHRASE_PATTERNS = [
    r"近くの", r"ちかくの", r"周辺の", r"しゅうへんの", r"このあたりの", r"この辺の",
    r"おすすめの", r"人気の", r"美味しい", r"おいしい",
    r"に案内して", r"へ案内して", r"案内して", r"に行きたい", r"へ行きたい", r"行きたい",
    r"にナビして", r"へナビして", r"ナビして", r"探して", r"教えて",
    r"につれていって", r"へつれていって", r"つれていって",
    r"に連れて行って", r"へ連れて行って", r"連れて行って",
]


def clean_noise_strictly(raw_text: str) -> str:
    if not raw_text or not isinstance(raw_text, str):
        return ""
    text = raw_text.strip()
    text = re.sub(r"[\(（][^\)）]*[\)）]", "", text)
    before_noise = text

    for p in WAKE_WORD_PATTERNS:
        text = re.sub(r"^[\s,，、.]*" + p, "", text, flags=re.IGNORECASE)
    for p in NOISE_PHRASE_PATTERNS:
        text = re.sub(p, "", text)

    if text != before_noise:
        text = re.sub(r"^[にへとをがの\s,，、.]+", "", text)
        text = re.sub(r"[にへとをがの\s,，、.]+$", "", text)

    return text.strip()


def katakana_to_hiragana(text: str) -> str:
    res = []
    for char in text:
        code = ord(char)
        if 0x30A1 <= code <= 0x30F6:
            res.append(chr(code - 0x60))
        else:
            res.append(char)
    return "".join(res)


@lru_cache(maxsize=4096)
def to_hiragana_generic(text: str) -> str:
    if not text:
        return text

    if tokenizer:
        try:
            tokens = tokenizer.tokenize(text)
            readings = []
            for t in tokens:
                r = t.reading
                if r == '*':
                    r = t.surface
                readings.append(r)
            katakana_str = "".join(readings)
            return katakana_to_hiragana(katakana_str)
        except Exception:
            pass

    if kakasi:
        try:
            result = kakasi.convert(text)
            return "".join([item['hira'] for item in result])
        except Exception:
            pass

    return katakana_to_hiragana(text)


def reading_of(text: str) -> str:
    compact = re.sub(r"[\s ・]", "", text or "")
    if not compact:
        return ""
    if KANA_ONLY_RE.match(compact):
        return katakana_to_hiragana(compact)
    return to_hiragana_generic(compact)


def build_query_variants(keyword: str, alternatives=None) -> list:
    variants = []
    for t in [keyword] + list(alternatives or []):
        if not isinstance(t, str):
            continue
        c = clean_noise_strictly(t) or t.strip()
        if c and c not in variants:
            variants.append(c)
    return variants[:MAX_VARIANTS]


def calculate_distance_meters(lat1, lon1, lat2, lon2):
    R = 6371000
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    delta_phi = math.radians(lat2 - lat1)
    delta_lambda = math.radians(lon2 - lon1)
    a = math.sin(delta_phi / 2)**2 + math.cos(phi1) * math.cos(phi2) * math.sin(delta_lambda / 2)**2
    c = 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))
    return R * c


def deduplicate_candidates(candidates):
    unique_candidates = []
    seen_names = set()

    for c in candidates:
        name = c["name"].strip()
        if name in seen_names:
            continue

        is_too_close = False
        for uc in unique_candidates:
            dist = calculate_distance_meters(c["lat"], c["lon"], uc["lat"], uc["lon"])
            if dist < 150:
                is_too_close = True
                break

        if is_too_close:
            continue

        seen_names.add(name)
        unique_candidates.append(c)

    return unique_candidates


def filter_candidates_by_intent(candidates, search_hira, raw_query=""):
    if not candidates or not search_hira:
        return candidates

    is_station_query = search_hira.endswith("えき") or (raw_query or "").endswith("駅")

    if not is_station_query:
        return candidates

    station_only_candidates = []
    for c in candidates:
        name = c["name"].strip()
        has_store_word = any(kw in name for kw in STORE_KEYWORDS)
        if not has_store_word:
            station_only_candidates.append(c)

    if station_only_candidates:
        return station_only_candidates

    return candidates


def _match_factor(name_hira: str, search_hira: str) -> float:
    norm_name_hira = re.sub(r'^(じぇーあーる|jr|JR|ＪＲ)\s*', '', name_hira).strip()
    norm_search_hira = re.sub(r'^(じぇーあーる|jr|JR|ＪＲ)\s*', '', search_hira).strip()

    len_diff = abs(len(name_hira) - len(search_hira))

    if name_hira == search_hira or norm_name_hira == norm_search_hira:
        return 0.0
    if name_hira.startswith(search_hira) or norm_name_hira.startswith(norm_search_hira):
        return 1.0 + (len_diff * 0.1)
    if search_hira in name_hira or norm_search_hira in norm_name_hira:
        if name_hira.endswith(search_hira) or norm_name_hira.endswith(norm_search_hira):
            return 3.0 + (len_diff * 0.3)
        return 6.0 + (len_diff * 0.5)
    return 15.0 + len_diff


def score_candidate(item, readings, hit_variants, cur_lat, cur_lon, is_abstract):
    dist_km = calculate_distance_meters(cur_lat, cur_lon, item["lat"], item["lon"]) / 1000.0

    if is_abstract:
        return dist_km

    name = item["name"].strip()
    name_no_paren = re.sub(r"[\(（][^\)）]*[\)）]", "", name).strip()
    name_reads = {reading_of(name)}
    if name_no_paren:
        name_reads.add(reading_of(name_no_paren))
    yomi = item.get("yomi")
    if yomi:
        name_reads.add(katakana_to_hiragana(re.sub(r"[\s ・]", "", str(yomi))))
    name_reads = [n for n in name_reads if n]

    best = 99.0
    for vi, r in enumerate(readings):
        if not r:
            continue
        for nr in name_reads:
            mf = _match_factor(nr, r)
            ratio = difflib.SequenceMatcher(None, nr, r).ratio()
            mf = min(mf, (1.0 - ratio) * 15.0)
            if vi > 0:
                mf += 0.5
            best = min(best, mf)

    bonus = 1.5 * (len(hit_variants) - 1)
    return (dist_km * 0.2) + (best * 1.5) - bonus


def search_destination_via_yahoo(keyword: str, lat: float, lon: float,
                                 is_abstract: bool = False, alternatives=None) -> tuple:
    variants = build_query_variants(keyword, alternatives)
    if not variants or not YAHOO_CLIENT_ID:
        return [], keyword

    primary = variants[0]
    readings = [reading_of(v) for v in variants]
    logger.info(f"Yahoo search variants: {list(zip(variants, readings))}")

    url = "https://map.yahooapis.jp/search/local/V1/localSearch"
    headers = {
        "User-Agent": f"YahooAppID: {YAHOO_CLIENT_ID}",
        "Client-Id": YAHOO_CLIENT_ID
    }

    def fetch_yahoo(query_text, extra_params=None):
        params = {
            "appid": YAHOO_CLIENT_ID,
            "query": query_text,
            "lat": lat,
            "lon": lon,
            "results": 10,
            "output": "json"
        }
        if is_abstract:
            params["dist"] = 5
            params["sort"] = "dist"
        if extra_params:
            params.update(extra_params)
        params = {k: v for k, v in params.items() if v is not None}

        try:
            res = requests.get(url, headers=headers, params=params, timeout=5.0)
            if res.status_code == 200:
                features = res.json().get("Feature", [])
                results = []
                for item in features:
                    name = item.get("Name", "")
                    coords_str = item.get("Geometry", {}).get("Coordinates", "")
                    if name and coords_str:
                        parts = coords_str.split(",")
                        if len(parts) < 2:
                            continue
                        prop = item.get("Property")
                        yomi = prop.get("Yomi", "") if isinstance(prop, dict) else ""
                        results.append({
                            "name": name,
                            "lat": float(parts[1]),
                            "lon": float(parts[0]),
                            "yomi": yomi
                        })
                return results
            else:
                logger.warning(f"Yahoo Search HTTP {res.status_code}: {query_text}")
        except requests.exceptions.Timeout:
            logger.warning(f"Yahoo Search Timeout (5s): {query_text}")
        except Exception as e:
            logger.error(f"Yahoo Search Error: {e}")
        return []

    jobs = []
    seen_q = set()
    for i, v in enumerate(variants):
        for q in (readings[i], v):
            if q and q not in seen_q:
                seen_q.add(q)
                jobs.append((i, q, None))
    jobs = jobs[:8]

    merged = {}

    def run_jobs(job_list):
        def _run(job):
            return job[0], fetch_yahoo(job[1], job[2])
        with ThreadPoolExecutor(max_workers=4) as ex:
            for vi, items in ex.map(_run, job_list):
                for it in items:
                    key = (it["name"], round(it["lat"], 4), round(it["lon"], 4))
                    if key not in merged:
                        merged[key] = {"item": it, "hits": set()}
                    merged[key]["hits"].add(vi)

    run_jobs(jobs)

    if not merged:
        national = {"lat": None, "lon": None, "dist": None, "sort": None}
        run_jobs([(i, q, national) for (i, q, _) in jobs[:3]])

    entries = list(merged.values())
    if not entries:
        return [], primary

    entries.sort(key=lambda e: score_candidate(e["item"], readings, e["hits"], lat, lon, is_abstract))
    candidates = [e["item"] for e in entries]

    intent_filtered = filter_candidates_by_intent(candidates, readings[0], primary)
    unique_candidates = deduplicate_candidates(intent_filtered)

    return unique_candidates, primary


def fetch_place_details(place_name: str, lat: float, lon: float,
                        cur_lat=None, cur_lon=None,
                        override_dist_str: str = "") -> tuple[str, str]:
    """Yahoo!ローカルサーチ＋Geminiで店舗・施設の詳細情報（画面表示用, 音声用）を生成する"""
    place_name = (place_name or "現在地").strip()
    address = ""
    tel = ""
    genre_str = ""
    dist_str = ""

    # 案内中や候補一覧から渡された距離文字列があればそれを優先して揃える
    if override_dist_str:
        clean_dist = str(override_dist_str).strip()
        dist_str = clean_dist if clean_dist.startswith("約") else f"約{clean_dist}"
    elif cur_lat is not None and cur_lon is not None:
        try:
            d = calculate_distance_meters(float(cur_lat), float(cur_lon), float(lat), float(lon))
            if d >= 5:
                dist_str = f"約{int(d)}m" if d < 1000 else f"約{d/1000:.1f}km"
        except Exception:
            pass

    if YAHOO_CLIENT_ID and place_name != "現在地":
        try:
            url = "https://map.yahooapis.jp/search/local/V1/localSearch"
            headers = {
                "User-Agent": f"YahooAppID: {YAHOO_CLIENT_ID}",
                "Client-Id": YAHOO_CLIENT_ID
            }
            params = {
                "appid": YAHOO_CLIENT_ID,
                "query": place_name,
                "lat": lat,
                "lon": lon,
                "results": 3,
                "output": "json"
            }
            res = requests.get(url, headers=headers, params=params, timeout=5.0)
            if res.status_code == 200:
                features = res.json().get("Feature", [])
                if features:
                    feat = features[0]
                    prop = feat.get("Property", {}) if isinstance(feat.get("Property"), dict) else {}
                    address = prop.get("Address", "") or ""
                    tel = prop.get("Tel1", "") or ""
                    genres = prop.get("Genre", [])
                    if isinstance(genres, list):
                        genre_str = " / ".join(g.get("Name", "") for g in genres if isinstance(g, dict) and g.get("Name"))
        except Exception as e:
            logger.warning(f"Yahoo detail lookup error: {e}")

    lines = []
    if dist_str:
        lines.append(f"距離: {dist_str}")
    if genre_str:
        lines.append(f"ジャンル: {genre_str}")
    if address:
        lines.append(f"住所: {address}")
    if tel:
        lines.append(f"電話: {tel}")

    ai_summary = ""
    api_key = GEMINI_API_KEY or os.environ.get("GEMINI_API_KEY", "")
    if api_key and GEMINI_SESSION is not None:
        try:
            prompt = (
                f"歩行者向け音声案内アプリとして、次の施設・店舗について日本語で簡潔に紹介してください。\n"
                f"施設名: {place_name}\n"
                f"ジャンル: {genre_str or '不明'}\n"
                f"住所: {address or '不明'}\n"
                f"条件:\n"
                f"- 2文以内（80文字前後）で、特徴や利用しやすいポイントが分かるように説明してください。\n"
                f"- 不確かな営業時間や電話番号は推測で作らないでください。\n"
                f"- 記号や箇条書きは使わず、自然な話し言葉にしてください。"
            )
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_MODEL}:generateContent"
            payload = {
                "contents": [{"parts": [{"text": prompt}]}],
                "generationConfig": {"temperature": 0.3, "maxOutputTokens": 180}
            }
            res = GEMINI_SESSION.post(url, json=payload, timeout=(4.0, 10.0))
            if res.status_code == 200:
                ai_summary = res.json()["candidates"][0]["content"]["parts"][0]["text"].strip()
        except Exception as e:
            logger.warning(f"Gemini detail summary error: {e}")

    if ai_summary:
        lines.append("")
        lines.append(ai_summary)

    if lines:
        detail_text = "\n".join(lines)
    else:
        detail_text = f"{place_name} の詳細情報は現在取得できませんでした。"

    speech_parts = [place_name]
    if genre_str:
        speech_parts.append(genre_str)
    if dist_str:
        speech_parts.append(f"ここから{dist_str}")
    if ai_summary:
        speech_parts.append(ai_summary)
    elif address:
        speech_parts.append(f"住所は{address}です")
    else:
        speech_parts.append("の詳細情報は現在見つかりませんでした")

    speech_msg = "。".join(speech_parts)
    if not speech_msg.endswith("。"):
        speech_msg += "。"

    return detail_text, speech_msg


def pick_target_candidate(candidates, dest_name):
    if not candidates:
        return None
    for c in candidates:
        if c['name'] == dest_name:
            return c
    for c in candidates:
        if dest_name and (dest_name in c['name'] or c['name'] in dest_name):
            return c
    return candidates[0]


def generate_navigation_response(dest_name, current_lat, current_lon, is_confirmed, candidates):
    try:
        formatted_candidates = []
        for idx, c in enumerate(candidates[:4], 1):
            dist_m = calculate_distance_meters(current_lat, current_lon, c['lat'], c['lon'])
            dist_str = f"{int(dist_m)}m" if dist_m < 1000 else f"{dist_m/1000:.1f}km"
            formatted_candidates.append({
                "id": idx,
                "name": c['name'],
                "lat": c['lat'],
                "lon": c['lon'],
                "distance_str": dist_str
            })

        if not is_confirmed or not formatted_candidates:
            return {
                "nav_msg": "",
                "dest_name": dest_name,
                "dest_lat": None,
                "dest_lon": None,
                "route_coords": [],
                "action_icon": "straight",
                "candidates": formatted_candidates
            }

        target = pick_target_candidate(formatted_candidates, dest_name)

        dist_m = calculate_distance_meters(current_lat, current_lon, target['lat'], target['lon'])
        dist_str = f"{int(dist_m)}m" if dist_m < 1000 else f"{dist_m/1000:.1f}km"

        route_coords = [
            [current_lat, current_lon],
            [(current_lat + target['lat']) / 2, (current_lon + target['lon']) / 2],
            [target['lat'], target['lon']]
        ]

        return {
            "nav_msg": f"目的地「{target['name']}」まで約{dist_str}です。道路に沿って進んでください。",
            "dest_name": target['name'],
            "dest_lat": target['lat'],
            "dest_lon": target['lon'],
            "route_coords": route_coords,
            "action_icon": "straight",
            "candidates": []
        }
    except Exception as e:
        logger.error(f"Navigation Response Error: {e}")
        return {
            "nav_msg": "", "dest_name": dest_name, "dest_lat": None, "dest_lon": None,
            "route_coords": [], "action_icon": "straight", "candidates": []
        }


async def build_confirmed_nav(dest_name, lat, lon, candidates, is_abstract):
    try:
        from map_nav_module import get_navigation_instruction
        nav_res = await asyncio.to_thread(
            get_navigation_instruction, dest_name, lat, lon, True, candidates, is_abstract
        )
        if isinstance(nav_res, dict) and nav_res.get("success") and nav_res.get("route_coords"):
            return nav_res
        logger.warning(f"Map Nav Module returned no route: {nav_res}")
    except Exception as e:
        logger.error(f"Map Nav Module error, using fallback: {e}")
    return generate_navigation_response(dest_name, lat, lon, True, candidates)


def base64_to_cv2(b64_string: str):
    try:
        if "," in b64_string:
            b64_string = b64_string.split(",")[1]
        img_data = base64.b64decode(b64_string)
        np_arr = np.frombuffer(img_data, np.uint8)
        return cv2.imdecode(np_arr, cv2.IMREAD_COLOR)
    except Exception as e:
        logger.warning(f"Image decode error: {e}")
        return None


@app.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket):
    await websocket.accept()
    logger.info("WebSocket connected.")

    current_destination = ""
    last_searched_dest = None
    last_is_confirmed = None
    cached_nav_res = None
    cached_yahoo = []
    last_is_abstract = False
    last_nav_lat = None
    last_nav_lon = None
    nav_speak = True

    last_det_res = {"objects": [], "warning_msg": None}
    frame_counter = 0
    last_translate_at = 0.0

    try:
        while True:
            try:
                data_str = await websocket.receive_text()
                if len(data_str) > MAX_WS_MESSAGE_CHARS:
                    logger.warning("Oversized WebSocket message ignored.")
                    continue
                data = json.loads(data_str)
                if not isinstance(data, dict):
                    continue
            except (json.JSONDecodeError, TypeError):
                continue
            except RuntimeError:
                break

            client_epoch = data.get("epoch", 0)

            if data.get("translate_photo"):
                now_mono = time.monotonic()
                if now_mono - last_translate_at < TRANSLATE_MIN_INTERVAL_S:
                    trans_res = {
                        "original_text": "",
                        "translated_text": "翻訳の間隔が短すぎます。少し待ってからもう一度お試しください。",
                        "error": True,
                    }
                else:
                    last_translate_at = now_mono
                    photo_b64 = data.get("image")
                    photo_frame = await asyncio.to_thread(base64_to_cv2, photo_b64) if photo_b64 else None
                    trans_res = await asyncio.to_thread(translate_image_text, photo_frame)
                try:
                    await websocket.send_text(json.dumps({
                        "type": "translation_result",
                        "original_text": trans_res.get("original_text", ""),
                        "translated_text": trans_res.get("translated_text", ""),
                        "error": bool(trans_res.get("error", False)),
                        "epoch": client_epoch
                    }, ensure_ascii=False))
                except RuntimeError:
                    break
                continue

            raw_incoming_dest = data.get("destination", "")
            if isinstance(raw_incoming_dest, str):
                raw_incoming_dest = raw_incoming_dest.strip()
            else:
                raw_incoming_dest = ""

            is_confirmed = bool(data.get("is_confirmed", False))
            reset_flag = bool(data.get("reset", False))
            ask_details = bool(data.get("ask_details", False))
            selected = data.get("selected")

            raw_alts = data.get("alternatives", [])
            if isinstance(raw_alts, list):
                alternatives = [a.strip() for a in raw_alts if isinstance(a, str) and a.strip()][:MAX_VARIANTS]
            else:
                alternatives = []

            try:
                lat = float(data.get("lat", DEFAULT_LAT))
                lon = float(data.get("lon", DEFAULT_LON))
            except (ValueError, TypeError):
                lat, lon = DEFAULT_LAT, DEFAULT_LON

            if ask_details:
                target_place = raw_incoming_dest if raw_incoming_dest else (current_destination if current_destination else "現在地")
                detail_mode = data.get("detail_mode", "split" if is_confirmed else "full")
                cur_lat = data.get("current_lat", lat)
                cur_lon = data.get("current_lon", lon)
                override_dist = str(data.get("distance_str", "") or "")
                detail_text, speech_msg = await asyncio.to_thread(
                    fetch_place_details, target_place, lat, lon, cur_lat, cur_lon, override_dist
                )
                try:
                    await websocket.send_text(json.dumps({
                        "type": "detail_info",
                        "place_name": target_place,
                        "detail_mode": detail_mode,
                        "detail_text": detail_text,
                        "speech_msg": speech_msg,
                        "nav_msg": speech_msg,
                        "epoch": client_epoch
                    }, ensure_ascii=False))
                except RuntimeError:
                    break
                continue

            if reset_flag or not raw_incoming_dest:
                current_destination = ""
                last_searched_dest = None
                last_is_confirmed = None
                cached_nav_res = None
                cached_yahoo = []
                last_nav_lat = None
                last_nav_lon = None
                nav_speak = True
            else:
                parsed_dest = clean_noise_strictly(raw_incoming_dest)
                target_dest = parsed_dest if parsed_dest else raw_incoming_dest

                need_search = (
                    target_dest != last_searched_dest
                    or is_confirmed != last_is_confirmed
                    or cached_nav_res is None
                )

                if need_search:
                    last_searched_dest = target_dest
                    last_is_confirmed = is_confirmed
                    nav_speak = True

                    sel_ok = (
                        is_confirmed
                        and isinstance(selected, dict)
                        and selected.get("name") == raw_incoming_dest
                        and isinstance(selected.get("lat"), (int, float))
                        and isinstance(selected.get("lon"), (int, float))
                    )
                    reuse_cached = is_confirmed and any(
                        c["name"] == raw_incoming_dest for c in cached_yahoo
                    )

                    if sel_ok:
                        cached_yahoo = [{
                            "name": selected["name"],
                            "lat": float(selected["lat"]),
                            "lon": float(selected["lon"]),
                        }]
                        current_destination = raw_incoming_dest
                    elif reuse_cached:
                        current_destination = raw_incoming_dest
                    else:
                        last_is_abstract = is_abstract_search(raw_incoming_dest)
                        cached_yahoo, refined_keyword = await asyncio.to_thread(
                            search_destination_via_yahoo,
                            target_dest, lat, lon, last_is_abstract, alternatives
                        )
                        current_destination = refined_keyword if refined_keyword else target_dest

                    last_nav_lat, last_nav_lon = lat, lon

                    if not is_confirmed:
                        cached_nav_res = generate_navigation_response(
                            current_destination, lat, lon, False, cached_yahoo
                        )
                    else:
                        cached_nav_res = await build_confirmed_nav(
                            current_destination, lat, lon, cached_yahoo, last_is_abstract
                        )

                elif (
                    is_confirmed
                    and cached_yahoo
                    and last_nav_lat is not None
                    and calculate_distance_meters(lat, lon, last_nav_lat, last_nav_lon) > REROUTE_DISTANCE_M
                ):
                    last_nav_lat, last_nav_lon = lat, lon
                    nav_speak = False
                    cached_nav_res = await build_confirmed_nav(
                        current_destination, lat, lon, cached_yahoo, last_is_abstract
                    )

            frame_b64 = data.get("image")
            frame_counter += 1

            if frame_b64 and (frame_counter % 2 == 1):
                frame = await asyncio.to_thread(base64_to_cv2, frame_b64)
                if frame is not None:
                    try:
                        det_res = await asyncio.to_thread(detect_objects, frame)
                        if isinstance(det_res, dict):
                            last_det_res = det_res
                    except Exception as e:
                        logger.error(f"Vision error: {e}")

            detector_msg = last_det_res.get("warning_msg")
            detected_objects = last_det_res.get("objects", [])

            nav_msg, speech_msg, dest_lat, dest_lon, route_coords, action_icon, candidates = None, None, None, None, [], "straight", []

            if cached_nav_res and current_destination:
                nav_msg = cached_nav_res.get("nav_msg")
                dest_lat = cached_nav_res.get("dest_lat")
                dest_lon = cached_nav_res.get("dest_lon")
                route_coords = cached_nav_res.get("route_coords", [])
                action_icon = cached_nav_res.get("action_icon", "straight")
                candidates = cached_nav_res.get("candidates", [])

                if is_confirmed and cached_nav_res.get("dest_name"):
                    current_destination = cached_nav_res.get("dest_name")

            if not is_confirmed:
                nav_msg = ""
                route_coords = []

            if detector_msg:
                speech_msg = detector_msg
            elif nav_msg and current_destination and is_confirmed and nav_speak:
                speech_msg = nav_msg
            elif (not is_confirmed and current_destination
                  and cached_nav_res is not None and not candidates):
                speech_msg = f"「{current_destination}」の候補が見つかりませんでした。"

            response = {
                "type": "analysis_result",
                "detector_msg": detector_msg,
                "detected_objects": detected_objects,
                "parsed_keyword": current_destination,
                "nav_msg": nav_msg if is_confirmed else "",
                "speech_msg": speech_msg,
                "dest_lat": dest_lat,
                "dest_lon": dest_lon,
                "route_coords": route_coords if is_confirmed else [],
                "action_icon": action_icon,
                "candidates": candidates,
                "epoch": client_epoch
            }

            try:
                await websocket.send_text(json.dumps(response))
            except RuntimeError:
                break

    except (WebSocketDisconnect, ConnectionResetError, OSError):
        logger.info("WebSocket disconnected.")
    except Exception as e:
        logger.error(f"WebSocket Error: {e}")


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=int(os.environ.get("PORT", "8000")), ws_max_size=MAX_WS_MESSAGE_CHARS)
```[cite: 7]

変更点は `fetch_place_details` への `override_dist_str: str = ""` 追加（と `if override_dist_str:` の優先分岐）および、`websocket_endpoint` の `if ask_details:` 内で `override_dist = str(data.get("distance_str", "") or "")` を渡している2箇所のみです[cite: 7]。
