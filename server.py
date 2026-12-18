import os
import json
import math
import time
import base64
import asyncio
import difflib
import re
from io import BytesIO
from typing import Optional

import requests
from PIL import Image
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from fastapi.middleware.cors import CORSMiddleware
import uvicorn

try:
    from google import genai
    from google.genai import types
except ImportError:
    genai = None
    types = None

GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "")
GOOGLE_MAPS_API_KEY = os.environ.get("GOOGLE_MAPS_API_KEY", "")
OPENWEATHER_API_KEY = os.environ.get("OPENWEATHER_API_KEY", "")

gemini_client = genai.Client(api_key=GEMINI_API_KEY) if (genai and GEMINI_API_KEY) else None

app = FastAPI()
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

HTML_FILE = "index (1)_2.html"
if not os.path.exists(HTML_FILE):
    for candidate in ["index.html", "index (1).html", "index_2.html"]:
        if os.path.exists(candidate):
            HTML_FILE = candidate
            break


@app.get("/")
async def get_index():
    if os.path.exists(HTML_FILE):
        return FileResponse(HTML_FILE)
    return {"error": f"{HTML_FILE} not found"}


def haversine_m(lat1, lon1, lat2, lon2):
    R = 6371000.0
    p1 = math.radians(lat1)
    p2 = math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * R * math.atan2(math.sqrt(a), math.sqrt(1 - a))


def format_distance(meters: float) -> str:
    if meters < 1000:
        return f"{int(round(meters))}m"
    return f"{meters / 1000.0:.1f}km"


def remove_spaces(s: str) -> str:
    return re.sub(r"[\s\u3000]+", "", str(s or "")).strip()


def translate_image_with_gemini(image_data_url: str):
    if not gemini_client:
        return {
            "error": True,
            "translated_text": "GEMINI_API_KEYが設定されていません。",
            "original_text": ""
        }
    try:
        header, encoded = image_data_url.split(",", 1) if "," in image_data_url else ("", image_data_url)
        img_bytes = base64.b64decode(encoded)
        img = Image.open(BytesIO(img_bytes)).convert("RGB")

        prompt = (
            "この画像に写っている文字（看板・案内・メニュー・標識など）を読み取り、"
            "自然な日本語に翻訳してください。\n"
            "必ず以下のJSON形式のみで返答してください：\n"
            '{"original_text": "元の文字", "translated_text": "日本語訳"}\n'
            "文字が見当たらない場合は両方とも空文字にしてください。"
        )

        resp = gemini_client.models.generate_content(
            model="gemini-2.5-flash",
            contents=[prompt, img],
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                temperature=0.1,
            ) if types else None
        )
        raw = (resp.text or "").strip()
        raw = re.sub(r"^```json\s*|\s*```$", "", raw, flags=re.IGNORECASE).strip()
        parsed = json.loads(raw)
        return {
            "error": False,
            "original_text": str(parsed.get("original_text", "")).strip(),
            "translated_text": str(parsed.get("translated_text", "")).strip(),
        }
    except Exception as e:
        print(f"translate_image_with_gemini error: {e}")
        return {
            "error": True,
            "translated_text": "翻訳中にエラーが発生しました。",
            "original_text": ""
        }


def search_places_candidates(keyword: str, lat: float, lon: float, alternatives: Optional[list] = None):
    queries = [keyword]
    if alternatives:
        for a in alternatives:
            ca = remove_spaces(a)
            if ca and ca not in queries:
                queries.append(ca)

    candidates = []
    seen_names = set()

    if GOOGLE_MAPS_API_KEY:
        for q in queries:
            try:
                url = "https://maps.googleapis.com/maps/api/place/textsearch/json"
                params = {
                    "query": q,
                    "location": f"{lat},{lon}",
                    "radius": 3000,
                    "language": "ja",
                    "key": GOOGLE_MAPS_API_KEY,
                }
                r = requests.get(url, params=params, timeout=6)
                if r.status_code != 200:
                    continue
                data = r.json()
                for place in data.get("results", []):
                    name = remove_spaces(place.get("name", ""))
                    loc = place.get("geometry", {}).get("location", {})
                    plat = loc.get("lat")
                    plon = loc.get("lng")
                    if not name or plat is None or plon is None:
                        continue
                    if name in seen_names:
                        continue
                    seen_names.add(name)
                    dist = haversine_m(lat, lon, plat, plon)
                    candidates.append({
                        "name": name,
                        "lat": float(plat),
                        "lon": float(plon),
                        "distance_m": dist,
                        "distance_str": format_distance(dist),
                        "place_id": place.get("place_id", ""),
                    })
                if len(candidates) >= 4:
                    break
            except Exception as e:
                print(f"Google Places search error ({q}): {e}")

    if not candidates:
        for q in queries:
            try:
                url = "https://nominatim.openstreetmap.org/search"
                params = {
                    "q": q,
                    "format": "jsonv2",
                    "limit": 8,
                    "accept-language": "ja",
                    "viewbox": f"{lon-0.05},{lat+0.05},{lon+0.05},{lat-0.05}",
                }
                headers = {"User-Agent": "BekiWalkingAssistant/1.0"}
                r = requests.get(url, params=params, headers=headers, timeout=6)
                if r.status_code != 200:
                    continue
                for item in r.json():
                    display = item.get("name") or item.get("display_name", "").split(",")[0]
                    name = remove_spaces(display)
                    plat = float(item["lat"])
                    plon = float(item["lon"])
                    if not name or name in seen_names:
                        continue
                    seen_names.add(name)
                    dist = haversine_m(lat, lon, plat, plon)
                    candidates.append({
                        "name": name,
                        "lat": plat,
                        "lon": plon,
                        "distance_m": dist,
                        "distance_str": format_distance(dist),
                        "place_id": "",
                    })
                if candidates:
                    break
            except Exception as e:
                print(f"Nominatim search error ({q}): {e}")

    candidates.sort(key=lambda x: x["distance_m"])
    top = candidates[:4]
    for idx, c in enumerate(top, start=1):
        c["id"] = idx
    return top


def decode_polyline(polyline_str: str):
    index = 0
    lat = 0
    lng = 0
    coordinates = []
    changes = {'latitude': 0, 'longitude': 0}

    while index < len(polyline_str):
        for unit in ['latitude', 'longitude']:
            shift = 0
            result = 0
            while True:
                byte = ord(polyline_str[index]) - 63
                index += 1
                result |= (byte & 0x1f) << shift
                shift += 5
                if not byte >= 0x20:
                    break
            if result & 1:
                changes[unit] = ~(result >> 1)
            else:
                changes[unit] = result >> 1

        lat += changes['latitude']
        lng += changes['longitude']
        coordinates.append([lat / 100000.0, lng / 100000.0])

    return coordinates


def fetch_walking_route(start_lat: float, start_lon: float, dest_lat: float, dest_lon: float):
    if GOOGLE_MAPS_API_KEY:
        try:
            url = "https://maps.googleapis.com/maps/api/directions/json"
            params = {
                "origin": f"{start_lat},{start_lon}",
                "destination": f"{dest_lat},{dest_lon}",
                "mode": "walking",
                "language": "ja",
                "key": GOOGLE_MAPS_API_KEY,
            }
            r = requests.get(url, params=params, timeout=6)
            if r.status_code == 200:
                data = r.json()
                routes = data.get("routes", [])
                if routes:
                    poly = routes[0].get("overview_polyline", {}).get("points", "")
                    coords = decode_polyline(poly) if poly else []
                    leg = routes[0].get("legs", [{}])[0]
                    steps = leg.get("steps", [])
                    first_instr = ""
                    if steps:
                        html_instr = steps[0].get("html_instructions", "")
                        first_instr = re.sub(r"<[^>]+>", "", html_instr).strip()
                        step_dist = steps[0].get("distance", {}).get("text", "")
                        if step_dist:
                            first_instr = f"{step_dist}先、{first_instr}"
                    total_dist = leg.get("distance", {}).get("value", haversine_m(start_lat, start_lon, dest_lat, dest_lon))
                    nav_msg = first_instr or f"目的地まで約{format_distance(total_dist)}"
                    return coords, nav_msg, float(total_dist)
        except Exception as e:
            print(f"Google Directions error: {e}")

    try:
        url = f"https://router.project-osrm.org/route/v1/foot/{start_lon},{start_lat};{dest_lon},{dest_lat}"
        params = {"overview": "full", "geometries": "geojson", "steps": "true"}
        r = requests.get(url, params=params, timeout=6)
        if r.status_code == 200:
            data = r.json()
            routes = data.get("routes", [])
            if routes:
                geom = routes[0]["geometry"]["coordinates"]
                coords = [[pt[1], pt[0]] for pt in geom]
                dist = float(routes[0].get("distance", haversine_m(start_lat, start_lon, dest_lat, dest_lon)))
                nav_msg = f"目的地まで約{format_distance(dist)}"
                return coords, nav_msg, dist
    except Exception as e:
        print(f"OSRM route error: {e}")

    dist = haversine_m(start_lat, start_lon, dest_lat, dest_lon)
    return [[start_lat, start_lon], [dest_lat, dest_lon]], f"目的地まで直線約{format_distance(dist)}", dist


def fetch_place_details(
    place_name: str,
    lat: float,
    lon: float,
    current_lat: Optional[float] = None,
    current_lon: Optional[float] = None,
    override_dist_str: str = ""
):
    dist_str = override_dist_str.strip()
    if not dist_str and current_lat is not None and current_lon is not None:
        dist_m = haversine_m(current_lat, current_lon, lat, lon)
        dist_str = format_distance(dist_m)

    address = ""
    rating = ""
    opening_hours = ""
    phone = ""
    summary = ""

    if GOOGLE_MAPS_API_KEY:
        try:
            url = "https://maps.googleapis.com/maps/api/place/textsearch/json"
            params = {
                "query": place_name,
                "location": f"{lat},{lon}",
                "radius": 1000,
                "language": "ja",
                "key": GOOGLE_MAPS_API_KEY,
            }
            r = requests.get(url, params=params, timeout=6)
            if r.status_code == 200:
                results = r.json().get("results", [])
                if results:
                    top = results[0]
                    address = top.get("formatted_address", "")
                    if top.get("rating"):
                        rating = f"{top['rating']} / 5.0"
                    pid = top.get("place_id")
                    if pid:
                        d_url = "https://maps.googleapis.com/maps/api/place/details/json"
                        d_params = {
                            "place_id": pid,
                            "fields": "name,formatted_address,formatted_phone_number,opening_hours,rating,editorial_summary",
                            "language": "ja",
                            "key": GOOGLE_MAPS_API_KEY,
                        }
                        dr = requests.get(d_url, params=d_params, timeout=6)
                        if dr.status_code == 200:
                            dres = dr.json().get("result", {})
                            address = dres.get("formatted_address", address)
                            phone = dres.get("formatted_phone_number", "")
                            if dres.get("rating"):
                                rating = f"{dres['rating']} / 5.0"
                            oh = dres.get("opening_hours", {})
                            if oh.get("open_now") is True:
                                opening_hours = "現在営業中"
                            elif oh.get("open_now") is False:
                                opening_hours = "現在営業時間外"
                            summary = (dres.get("editorial_summary") or {}).get("overview", "")
        except Exception as e:
            print(f"Place details Google error: {e}")

    lines = [f"【{place_name}】"]
    if dist_str:
        lines.append(f"距離: 約{dist_str}")
    if address:
        lines.append(f"住所: {address}")
    if rating:
        lines.append(f"評価: {rating}")
    if opening_hours:
        lines.append(f"営業状況: {opening_hours}")
    if phone:
        lines.append(f"電話: {phone}")
    if summary:
        lines.append(f"概要: {summary}")

    if len(lines) <= 2 and gemini_client:
        try:
            prompt = (
                f"場所「{place_name}」（緯度{lat}, 経度{lon}付近）について、"
                f"歩行者向けに簡潔な特徴・アクセス情報・目安となる情報を日本語で3行以内で教えてください。"
            )
            resp = gemini_client.models.generate_content(
                model="gemini-2.5-flash",
                contents=prompt,
            )
            if resp.text:
                lines.append(resp.text.strip())
        except Exception as e:
            print(f"Gemini detail fallback error: {e}")

    detail_text = "\n".join(lines)
    speech_parts = [f"{place_name}の詳細です。"]
    if dist_str:
        speech_parts.append(f"現在地からおよそ{dist_str}です。")
    if opening_hours:
        speech_parts.append(f"{opening_hours}。")
    if rating:
        speech_parts.append(f"評価は{rating.split('/')[0].strip()}です。")
    if summary:
        speech_parts.append(summary)

    return detail_text, "".join(speech_parts)


@app.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket):
    await websocket.accept()
    last_search_key = ""
    cached_candidates = []
    last_route_key = ""
    last_route_time = 0.0
    cached_route = ([], "", 999999.0)

    try:
        while True:
            raw_msg = await websocket.receive_text()
            data = json.loads(raw_msg)
            epoch = data.get("epoch", 0)

            if data.get("translate_photo") and data.get("image"):
                res = await asyncio.to_thread(translate_image_with_gemini, data["image"])
                await websocket.send_text(json.dumps({
                    "type": "translation_result",
                    "epoch": epoch,
                    **res
                }, ensure_ascii=False))
                continue

            if data.get("ask_details"):
                place_name = remove_spaces(data.get("destination", "現在地"))
                lat = float(data.get("lat"))
                lon = float(data.get("lon"))
                curr_lat = data.get("current_lat")
                curr_lon = data.get("current_lon")
                override_dist_str = str(data.get("distance_str") or "")
                detail_mode = data.get("detail_mode", "split")

                detail_text, speech_msg = await asyncio.to_thread(
                    fetch_place_details,
                    place_name,
                    lat,
                    lon,
                    float(curr_lat) if curr_lat is not None else None,
                    float(curr_lon) if curr_lon is not None else None,
                    override_dist_str,
                )
                await websocket.send_text(json.dumps({
                    "type": "detail_info",
                    "place_name": place_name,
                    "detail_text": detail_text,
                    "speech_msg": speech_msg,
                    "detail_mode": detail_mode,
                    "epoch": epoch,
                }, ensure_ascii=False))
                continue

            if data.get("reset"):
                last_search_key = ""
                cached_candidates = []
                last_route_key = ""
                cached_route = ([], "", 999999.0)
                continue

            lat = data.get("lat")
            lon = data.get("lon")
            dest = remove_spaces(data.get("destination", ""))
            is_confirmed = bool(data.get("is_confirmed", False))
            selected = data.get("selected")
            alternatives = data.get("alternatives") or []

            if lat is None or lon is None or not dest:
                continue

            if not is_confirmed:
                search_key = f"{dest}_{round(lat, 3)}_{round(lon, 3)}"
                if search_key != last_search_key:
                    cached_candidates = await asyncio.to_thread(
                        search_places_candidates, dest, float(lat), float(lon), alternatives
                    )
                    last_search_key = search_key

                await websocket.send_text(json.dumps({
                    "parsed_keyword": dest,
                    "candidates": cached_candidates,
                    "route_coords": [],
                    "epoch": epoch,
                }, ensure_ascii=False))
                continue

            if selected and isinstance(selected, dict):
                dest_lat = float(selected["lat"])
                dest_lon = float(selected["lon"])
                dest_name = remove_spaces(selected.get("name", dest))
            elif cached_candidates:
                dest_lat = float(cached_candidates[0]["lat"])
                dest_lon = float(cached_candidates[0]["lon"])
                dest_name = cached_candidates[0]["name"]
            else:
                continue

            direct_dist = haversine_m(float(lat), float(lon), dest_lat, dest_lon)
            if direct_dist <= 15.0:
                await websocket.send_text(json.dumps({
                    "parsed_keyword": dest_name,
                    "arrived": True,
                    "nav_msg": f"{dest_name}の周辺に到着しました。",
                    "speech_msg": f"{dest_name}の周辺に到着しました。案内を終了します。",
                    "route_coords": [],
                    "dest_lat": dest_lat,
                    "dest_lon": dest_lon,
                    "epoch": epoch,
                }, ensure_ascii=False))
                continue

            route_key = f"{dest_name}_{round(dest_lat, 5)}_{round(dest_lon, 5)}"
            now = time.time()
            if route_key != last_route_key or (now - last_route_time) > 15.0:
                cached_route = await asyncio.to_thread(
                    fetch_walking_route, float(lat), float(lon), dest_lat, dest_lon
                )
                last_route_key = route_key
                last_route_time = now

            route_coords, nav_msg, _ = cached_route
            await websocket.send_text(json.dumps({
                "parsed_keyword": dest_name,
                "dest_lat": dest_lat,
                "dest_lon": dest_lon,
                "route_coords": route_coords,
                "nav_msg": nav_msg,
                "epoch": epoch,
            }, ensure_ascii=False))

    except WebSocketDisconnect:
        pass
    except Exception as e:
        print(f"WebSocket error: {e}")


if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=8000)
