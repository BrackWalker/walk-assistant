import requests
import math
import logging

logger = logging.getLogger("server")


def calculate_haversine_distance(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    try:
        R = 6371000.0
        phi1, phi2 = math.radians(lat1), math.radians(lat2)
        delta_phi = math.radians(lat2 - lat1)
        delta_lambda = math.radians(lon2 - lon1)

        a = math.sin(delta_phi / 2.0)**2 + \
            math.cos(phi1) * math.cos(phi2) * \
            math.sin(delta_lambda / 2.0)**2
        c = 2 * math.atan2(math.sqrt(max(0.0, a)), math.sqrt(max(0.0, 1 - a)))
        return R * c
    except Exception as e:
        logger.error(f"Distance calc error: {e}")
        return 0.0


def format_distance(distance_m: float) -> str:
    if distance_m < 1000:
        return f"{int(distance_m)}m"
    else:
        return f"{distance_m / 1000.0:.1f}km"


# 歩行者プロファイルに対応しているルーティングサーバーを優先する
# (router.project-osrm.org のデモサーバーは foot を指定しても車用ルートを返すため)
ROUTING_ENDPOINTS = [
    "https://routing.openstreetmap.de/routed-foot/route/v1/foot",
    "https://router.project-osrm.org/route/v1/foot",
]


def fetch_osrm_route(start_lat: float, start_lon: float, end_lat: float, end_lon: float):
    """歩行者ルート描画座標生成(失敗時は直線)"""
    for base in ROUTING_ENDPOINTS:
        try:
            url = f"{base}/{start_lon},{start_lat};{end_lon},{end_lat}?overview=full&geometries=geojson"
            res = requests.get(url, timeout=3.0)
            if res.status_code == 200:
                data = res.json()
                routes = data.get("routes", [])
                if routes and isinstance(routes, list) and "geometry" in routes[0]:
                    coords = routes[0]["geometry"].get("coordinates", [])
                    if len(coords) >= 2:
                        route_lat_lon = [[c[1], c[0]] for c in coords]
                        dist_m = routes[0].get(
                            "distance",
                            calculate_haversine_distance(start_lat, start_lon, end_lat, end_lon)
                        )
                        return route_lat_lon, dist_m
        except Exception as e:
            logger.error(f"Route Error ({base}): {e}")

    dist_m = calculate_haversine_distance(start_lat, start_lon, end_lat, end_lon)
    return [[start_lat, start_lon], [end_lat, end_lon]], dist_m


def _pick_target(candidates_list: list, destination_name: str) -> dict:
    """確定済みの目的地名に対応する候補を選ぶ(完全一致 → 部分一致 → 先頭)"""
    for c in candidates_list:
        if c['name'] == destination_name:
            return c
    for c in candidates_list:
        if destination_name and (destination_name in c['name'] or c['name'] in destination_name):
            return c
    return candidates_list[0]


def _fail(dest_name: str, msg: str) -> dict:
    return {
        "success": False,
        "is_selection": False,
        "nav_msg": msg,
        "dest_name": dest_name,
        "candidates": [],
        "dest_lat": None,
        "dest_lon": None,
        "route_coords": [],
        "action_icon": "straight"
    }


def get_navigation_instruction(destination_name: str, current_lat: float, current_lon: float,
                               is_confirmed: bool = False, raw_candidates: list = None,
                               is_abstract: bool = False) -> dict:
    try:
        if not destination_name or not str(destination_name).strip():
            return _fail("", "目的地が指定されていません。")

        search_keyword = str(destination_name).strip()
        candidates_list = []
        seen_names = set()

        if raw_candidates and isinstance(raw_candidates, list):
            for item in raw_candidates:
                if not isinstance(item, dict):
                    continue
                try:
                    name = str(item.get('name', search_keyword)).strip()
                    if name in seen_names:
                        continue
                    seen_names.add(name)

                    lat = float(item.get('lat', current_lat))
                    lon = float(item.get('lon', current_lon))
                    dist_m = calculate_haversine_distance(current_lat, current_lon, lat, lon)
                    candidates_list.append({
                        "name": name, "lat": lat, "lon": lon,
                        "dist_m": dist_m, "distance_str": format_distance(dist_m)
                    })
                except Exception:
                    continue

        if not candidates_list:
            return _fail(search_keyword, f"「{search_keyword}」の場所が見つかりませんでした。")

        # 抽象・周辺検索かつ未確定時のみ複数カード(1〜4番)表示
        if is_abstract and not is_confirmed and len(candidates_list) > 1:
            candidates = []
            for idx, c in enumerate(candidates_list[:4]):
                candidates.append({
                    "id": idx + 1,
                    "name": c['name'],
                    "lat": c['lat'],
                    "lon": c['lon'],
                    "distance_str": c['distance_str']
                })

            return {
                "success": True,
                "is_selection": True,
                "nav_msg": f"「{search_keyword}」の候補が{len(candidates)}件見つかりました。番号でお選びください。",
                "dest_name": search_keyword,
                "candidates": candidates,
                "dest_lat": None,
                "dest_lon": None,
                "route_coords": [],
                "action_icon": "straight"
            }

        # 確定時、または特定スポット指定時は、選ばれた候補(なければ先頭)へナビ開始
        target = _pick_target(candidates_list, search_keyword)
        route_coords, real_dist = fetch_osrm_route(current_lat, current_lon, target['lat'], target['lon'])
        return {
            "success": True,
            "is_selection": False,
            "nav_msg": f"目的地「{target['name']}」まで約{format_distance(real_dist)}です。道路に沿って進んでください。",
            "dest_name": target['name'],
            "candidates": [],
            "dest_lat": target['lat'],
            "dest_lon": target['lon'],
            "route_coords": route_coords,
            "action_icon": "straight"
        }

    except Exception as e:
        logger.error(f"Error in get_navigation_instruction: {e}")
        return _fail(str(destination_name), f"「{destination_name}」のナビ作成中にエラーが発生しました。")