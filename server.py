import os
import sys
import io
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
from gtts import gTTS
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

YAHOO_CLIENT_ID = os.environ.get(
    "YAHOO_CLIENT_ID",
    "dmVyPTIwMjUwNyZpZD1yME52WEJwUzVDJmhhc2g9TlRrek5HUXlPREJtTjJZek4yTTJNZw"
)
STORE_KEYWORDS = ["店", "歯科", "クリニック", "医院", "病院", "カーブス", "ビル", "サロン", "スクール", "教室", "薬局", "駐車場"]
PUBLIC_OFFICE_KEYWORDS = ["庁舎", "総務部", "市役所", "県庁", "区役所", "役場", "警察署", "消防署", "税務署", "ハローワーク", "労働局", "法務局"]

GENRE_GC_MAP = {
    "ラーメン": "0106",
    "らーめん": "0106",
    "カフェ": "0115",
    "喫茶": "0115",
    "コーヒー": "0115",
    "ファミレス": "0114",
    "居酒屋": "0110",
    "コンビニ": "0402003",
    "スーパー": "0401",
    "ドラッグストア": "0403",
    "薬局": "0403",
    "銀行": "0408",
    "郵便局": "0409",
    "病院": "0404",
    "駅": "0301",
}

DEFAULT_LAT = 33.2382
DEFAULT_LON = 131.6126
REROUTE_DISTANCE_M = 30.0
RESEARCH_SHIFT_DISTANCE_M = 100.0
MAX_VARIANTS = 5
KANA_ONLY_RE = re.compile(r"^[ぁ-ゖァ-ヺー]+$")
SPACE_RE = re.compile(r"[\s\u3000]+")

try:
    from detector_module import detect_objects
except ImportError:
    def detect_objects(frame):
        return {"objects": [], "warning_msg": None}

try:
    from 翻訳こんにゃく import translate_image_text
except ImportError:
    def translate_image_text(frame):
        return {"original_text": "", "translated_text": "", "display_msg": "テキストは検出されませんでした"}

try:
    from map_nav_module import get_navigation_instruction
except ImportError:
    get_navigation_instruction = None

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("server")

app = FastAPI()


def strip_spaces(text: str) -> str:
    if not isinstance(text, str):
        return ""
    return SPACE_RE.sub("", text).strip()


def synthesize_speech_mp3_b64(text: str) -> str | None:
    """テキストを日本語MP3に変換し、Base64文字列を返す（失敗時はNone）"""
    if not text or not str(text).strip():
        return None
    try:
        clean = str(text).strip()[:220]
        buf = io.BytesIO()
        tts = gTTS(text=clean, lang="ja")
        tts.write_to_fp(buf)
        buf.seek(0)
        raw_mp3 = buf.read()
        if not raw_mp3:
            return None
        return base64.b64encode(raw_mp3).decode("ascii")
    except Exception as e:
        logger.warning(f"gTTS synthesis failed: {e}")
        return None


@app.get("/")
async def get():
    try:
        with open("index.html", "r", encoding="utf-8") as f:
            return HTMLResponse(
                content=f.read(),
                headers={
                    "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
                    "Pragma": "no-cache",
                },
            )
    except FileNotFoundError:
        return HTMLResponse(content="<h1>エラー: index.htmlが見つかりません。</h1>", status_code=404)


def is_abstract_search(raw_text: str) -> bool:
    if not raw_text:
        return False
    abstract_keywords = [
        "近く", "ちかく", "周辺", "しゅうへん", "このあたり", "この辺", "おすすめ", "人気",
        "ラーメン", "らーめん", "カフェ", "コンビニ", "ファミレス", "居酒屋", "スーパー", "薬局", "ドラッグストア", "銀行", "郵便局", "病院"
    ]
    return any(kw in raw_text for kw in abstract_keywords)


def detect_genre_code(keyword: str) -> str | None:
    for kw, gc in GENRE_GC_MAP.items():
        if kw in keyword:
            return gc
    return None


WAKE_WORD_PATTERNS = [
    r"hey\s*beki", r"ヘイ\s*ベキ", r"ヘイベキ", r"ヘイビー", r"ヘビキ",
    r"平気", r"へいき", r"ヘイキ", r"兵気", r"閉気", r"平機", r"兵機", r"平静", r"へいせい",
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

    return strip_spaces(text)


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
    compact = re.sub(r"[\s\u3000・]", "", text or "")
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
        c = clean_noise_strictly(t) or strip_spaces(t)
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
            if dist < 80:
                is_too_close = True
                break

        if is_too_close:
            continue

        seen_names.add(name)
        unique_candidates.append(c)

    return unique_candidates


def filter_candidates_by_intent(candidates, search_hira, raw_query="", is_abstract=False):
    if not candidates:
        return candidates

    if is_abstract:
        non_public = [
            c for c in candidates
            if not any(pk in c["name"] for pk in PUBLIC_OFFICE_KEYWORDS)
        ]
        if non_public:
            candidates = non_public

    if not search_hira:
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


def score_candidate(item, readings, hit_variants, cur_lat, cur_lon, is_abstract, core_keyword=""):
    dist_km = calculate_distance_meters(cur_lat, cur_lon, item["lat"], item["lon"]) / 1000.0
    name = item["name"].strip()
    genre = item.get("genre", "")

    if is_abstract:
        core = re.sub(r"(?:屋|や|店|さん)$", "", core_keyword).strip()
        matched_keyword = False
        if core and (core in name or core in genre):
            matched_keyword = True
        if item.get("gc_matched"):
            matched_keyword = True

        penalty = 0.0 if matched_keyword else 50.0
        return dist_km + penalty

    name_no_paren = re.sub(r"[\(（][^\)）]*[\)）]", "", name).strip()
    name_reads = {reading_of(name)}
    if name_no_paren:
        name_reads.add(reading_of(name_no_paren))
    yomi = item.get("yomi")
    if yomi:
        name_reads.add(katakana_to_hiragana(re.sub(r"[\s\u3000・]", "", str(yomi))))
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
    genre_code = detect_genre_code(primary) if is_abstract else None
    logger.info(f"Yahoo search variants: {list(zip(variants, readings))}, abstract={is_abstract}, gc={genre_code}")

    url = "https://map.yahooapis.jp/search/local/V1/localSearch"
    headers = {
        "User-Agent": f"YahooAppID: {YAHOO_CLIENT_ID}",
        "Client-Id": YAHOO_CLIENT_ID
    }

    def fetch_yahoo(query_text, extra_params=None, gc_used=False):
        params = {
            "appid": YAHOO_CLIENT_ID,
            "lat": lat,
            "lon": lon,
            "results": 15,
            "output": "json"
        }
        if query_text:
            params["query"] = query_text
        if is_abstract:
            params["dist"] = 3
            params["sort"] = "hybrid"
        if extra_params:
            params.update(extra_params)
        params = {k: v for k, v in params.items() if v is not None}

        try:
            res = requests.get(url, headers=headers, params=params, timeout=5.0)
            if res.status_code == 200:
                features = res.json().get("Feature", [])
                results = []
                for item in features:
                    name = (item.get("Name") or "").strip()
                    coords_str = item.get("Geometry", {}).get("Coordinates", "")
                    if name and coords_str:
                        parts = coords_str.split(",")
                        if len(parts) < 2:
                            continue
                        try:
                            item_lat = float(parts[1])
                            item_lon = float(parts[0])
                        except (ValueError, TypeError):
                            continue
                        prop = item.get("Property") if isinstance(item.get("Property"), dict) else {}
                        yomi = prop.get("Yomi", "")
                        genres = prop.get("Genre", [])
                        genre_str = " ".join(g.get("Name", "") for g in genres if isinstance(g, dict))
                        results.append({
                            "name": name,
                            "lat": item_lat,
                            "lon": item_lon,
                            "yomi": yomi,
                            "genre": genre_str,
                            "gc_matched": gc_used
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
    if is_abstract:
        core_q = re.sub(r"(?:屋|や|さん)$", "", primary).strip() or primary
        if genre_code:
            jobs.append((0, None, {"gc": genre_code, "sort": "dist"}, True))
            jobs.append((0, core_q, {"gc": genre_code, "sort": "dist"}, True))
        jobs.append((0, primary, {"sort": "hybrid"}, False))
        if core_q != primary:
            jobs.append((0, core_q, {"sort": "hybrid"}, False))
    else:
        seen_q = set()
        for i, v in enumerate(variants):
            for q in (readings[i], v):
                if q and q not in seen_q:
                    seen_q.add(q)
                    jobs.append((i, q, None, False))
        jobs = jobs[:8]

    merged = {}

    def run_jobs(job_list):
        def _run(job):
            return job[0], fetch_yahoo(job[1], job[2], job[3])
        with ThreadPoolExecutor(max_workers=4) as ex:
            for vi, items in ex.map(_run, job_list):
                for it in items:
                    key = (it["name"], round(it["lat"], 4), round(it["lon"], 4))
                    if key not in merged:
                        merged[key] = {"item": it, "hits": set()}
                    elif it.get("gc_matched"):
                        merged[key]["item"]["gc_matched"] = True
                    merged[key]["hits"].add(vi)

    run_jobs(jobs)

    if not merged:
        national = {"lat": None, "lon": None, "dist": None, "sort": None}
        run_jobs([(0, primary, national, False)])

    entries = list(merged.values())
    if not entries:
        return [], primary

    entries.sort(key=lambda e: score_candidate(
        e["item"], readings, e["hits"], lat, lon, is_abstract, primary
    ))
    candidates = [e["item"] for e in entries]

    intent_filtered = filter_candidates_by_intent(candidates, readings[0], primary, is_abstract)
    unique_candidates = deduplicate_candidates(intent_filtered)

    return unique_candidates, primary


def pick_target_candidate(candidates, dest_name):
    if not candidates:
        return None
    norm_dest = strip_spaces(dest_name)
    for c in candidates:
        if c['name'] == dest_name or strip_spaces(c['name']) == norm_dest:
            return c
    for c in candidates:
        cname = strip_spaces(c['name'])
        if norm_dest and (norm_dest in cname or cname in norm_dest):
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
    if get_navigation_instruction is not None:
        try:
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
    last_search_lat = None
    last_search_lon = None
    last_nav_lat = None
    last_nav_lon = None
    nav_speak = True

    last_det_res = {"objects": [], "warning_msg": None}
    frame_counter = 0

    try:
        while True:
            try:
                data_str = await websocket.receive_text()
                data = json.loads(data_str)
                if not isinstance(data, dict):
                    continue
            except (json.JSONDecodeError, TypeError):
                continue
            except RuntimeError:
                break

            client_epoch = data.get("epoch", 0)

            if data.get("translate_photo"):
                photo_b64 = data.get("image")
                photo_frame = await asyncio.to_thread(base64_to_cv2, photo_b64) if photo_b64 else None
                trans_res = await asyncio.to_thread(translate_image_text, photo_frame)
                translated_txt = (trans_res.get("translated_text") or "").strip()
                spoken_phrase = f"「{translated_txt}」と書いてあります。" if translated_txt else "文字が見つかりませんでした。"
                audio_b64 = await asyncio.to_thread(synthesize_speech_mp3_b64, spoken_phrase)
                try:
                    await websocket.send_text(json.dumps({
                        "type": "translation_result",
                        "original_text": trans_res.get("original_text", ""),
                        "translated_text": translated_txt,
                        "audio_b64": audio_b64,
                        "epoch": client_epoch
                    }, ensure_ascii=False))
                except RuntimeError:
                    break
                continue

            raw_incoming_dest = strip_spaces(data.get("destination", ""))
            is_confirmed = bool(data.get("is_confirmed", False))
            reset_flag = bool(data.get("reset", False))
            ask_details = bool(data.get("ask_details", False))
            selected = data.get("selected")

            raw_alts = data.get("alternatives", [])
            if isinstance(raw_alts, list):
                alternatives = [
                    strip_spaces(a) for a in raw_alts
                    if isinstance(a, str) and strip_spaces(a)
                ][:MAX_VARIANTS]
            else:
                alternatives = []

            try:
                lat = float(data.get("lat", DEFAULT_LAT))
                lon = float(data.get("lon", DEFAULT_LON))
            except (ValueError, TypeError):
                lat, lon = DEFAULT_LAT, DEFAULT_LON

            if ask_details:
                target_place = raw_incoming_dest if raw_incoming_dest else (current_destination if current_destination else "現在地")
                info_msg = f"{target_place} 周辺の案内情報です。"
                audio_b64 = await asyncio.to_thread(synthesize_speech_mp3_b64, info_msg)
                await websocket.send_text(json.dumps({
                    "type": "detail_info",
                    "speech_msg": info_msg,
                    "nav_msg": info_msg,
                    "audio_b64": audio_b64,
                    "epoch": client_epoch
                }))
                continue

            if reset_flag or not raw_incoming_dest:
                current_destination = ""
                last_searched_dest = None
                last_is_confirmed = None
                cached_nav_res = None
                cached_yahoo = []
                last_search_lat = None
                last_search_lon = None
                last_nav_lat = None
                last_nav_lon = None
                nav_speak = True
            else:
                parsed_dest = clean_noise_strictly(raw_incoming_dest)
                target_dest = parsed_dest if parsed_dest else raw_incoming_dest

                shifted_from_search = (
                    not is_confirmed
                    and last_search_lat is not None
                    and last_search_lon is not None
                    and calculate_distance_meters(lat, lon, last_search_lat, last_search_lon) > RESEARCH_SHIFT_DISTANCE_M
                )

                need_search = (
                    target_dest != last_searched_dest
                    or is_confirmed != last_is_confirmed
                    or cached_nav_res is None
                    or shifted_from_search
                )

                if need_search:
                    last_searched_dest = target_dest
                    last_is_confirmed = is_confirmed
                    last_search_lat, last_search_lon = lat, lon
                    nav_speak = True

                    sel_lat = selected.get("lat") if isinstance(selected, dict) else None
                    sel_lon = selected.get("lon") if isinstance(selected, dict) else None
                    sel_name = strip_spaces(selected.get("name", "")) if isinstance(selected, dict) else ""
                    sel_ok = (
                        is_confirmed
                        and isinstance(sel_lat, (int, float))
                        and isinstance(sel_lon, (int, float))
                        and (not sel_name or sel_name == raw_incoming_dest or raw_incoming_dest in sel_name)
                    )
                    reuse_cached = is_confirmed and any(
                        strip_spaces(c["name"]) == raw_incoming_dest for c in cached_yahoo
                    )

                    if sel_ok:
                        final_sel_name = (selected.get("name") or raw_incoming_dest).strip()
                        cached_yahoo = [{
                            "name": final_sel_name,
                            "lat": float(sel_lat),
                            "lon": float(sel_lon),
                        }]
                        current_destination = strip_spaces(final_sel_name)
                    elif reuse_cached:
                        matched_c = next(c for c in cached_yahoo if strip_spaces(c["name"]) == raw_incoming_dest)
                        current_destination = strip_spaces(matched_c["name"])
                    else:
                        last_is_abstract = is_abstract_search(raw_incoming_dest)
                        cached_yahoo, refined_keyword = await asyncio.to_thread(
                            search_destination_via_yahoo,
                            target_dest, lat, lon, last_is_abstract, alternatives
                        )
                        current_destination = strip_spaces(refined_keyword if refined_keyword else target_dest)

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
                    nav_speak = True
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
                    current_destination = strip_spaces(cached_nav_res.get("dest_name"))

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

            audio_b64 = None
            if speech_msg:
                audio_b64 = await asyncio.to_thread(synthesize_speech_mp3_b64, speech_msg)
                if nav_msg and speech_msg == nav_msg and is_confirmed:
                    nav_speak = False

            response = {
                "type": "analysis_result",
                "detector_msg": detector_msg,
                "detected_objects": detected_objects,
                "parsed_keyword": current_destination,
                "nav_msg": nav_msg if is_confirmed else "",
                "speech_msg": speech_msg,
                "audio_b64": audio_b64,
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
    uvicorn.run(app, host="0.0.0.0", port=8000)
