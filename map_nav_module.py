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


ROUTING_ENDPOINTS = [
    "https://routing.openstreetmap.de/routed-foot/route/v1/foot",
    "https://router.project-osrm.org/route/v1/foot",
]


def _parse_next_maneuver(steps: list, total_dist_m: float, dest_name: str) -> tuple[str, str]:
    """OSRMのstepsから次の曲がり角の案内文とアイコン種別を生成する"""
    if total_dist_m <= 15.0:
        return f"目的地「{dest_name}」の付近に到着しました。", "arrive"

    if not steps or len(steps) < 2:
        return f"目的地「{dest_name}」まで約{format_distance(total_dist_m)}です。道路に沿って進んでください。", "straight"

    current_step = steps[0]
    next_step = steps[1]
    dist_to_turn = float(current_step.get("distance", 0.0))

    maneuver = next_step.get("maneuver", {})
    m_type = maneuver.get("type", "")
    modifier = maneuver.get("modifier", "")

    if m_type == "arrive":
        return f"あと約{format_distance(dist_to_turn)}で目的地「{dest_name}」に到着します。", "arrive"

    dir_map = {
        "left": ("左折", "left"),
        "slight left": ("斜め左方向", "slight_left"),
        "sharp left": ("大きく左折", "left"),
        "right": ("右折", "right"),
        "slight right": ("斜め右方向", "slight_right"),
        "sharp right": ("大きく右折", "right"),
        "uturn": ("Uターン", "uturn"),
        "straight": ("直進", "straight"),
    }

    action_label, icon_key = dir_map.get(modifier, ("直進", "straight"))

    if dist_to_turn <= 10.0:
        turn_phrase = f"まもなく{action_label}です。"
    else:
        turn_phrase = f"約{format_distance(dist_to_turn)}先を{action_label}です。"

    return f"{turn_phrase}（目的地まで残り約{format_distance(total_dist_m)}）", icon_key


def fetch_osrm_route(start_lat: float, start_lon: float, end_lat: float, end_lon: float, dest_name: str = "目的地"):
    """歩行者ルート描画座標と次の曲がり角案内を生成(失敗時は直線)"""
    for base in ROUTING_ENDPOINTS:
        try:
            url = f"{base}/{start_lon},{start_lat};{end_lon},{end_lat}?overview=full&geometries=geojson&steps=true"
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
                        legs = routes[0].get("legs", [])
                        steps = legs[0].get("steps", []) if legs else []
                        nav_text, action_icon = _parse_next_maneuver(steps, dist_m, dest_name)
                        return route_lat_lon, dist_m, nav_text, action_icon
        except Exception as e:
            logger.error(f"Route Error ({base}): {e}")

    dist_m = calculate_haversine_distance(start_lat, start_lon, end_lat, end_lon)
    fallback_msg = f"目的地「{dest_name}」まで約{format_distance(dist_m)}です。道路に沿って進んでください。"
    return [[start_lat, start_lon], [end_lat, end_lon]], dist_m, fallback_msg, "straight"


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

        target = _pick_target(candidates_list, search_keyword)
        route_coords, real_dist, nav_text, action_icon = fetch_osrm_route(
            current_lat, current_lon, target['lat'], target['lon'], target['name']
        )
        return {
            "success": True,
            "is_selection": False,
            "nav_msg": nav_text,
            "dest_name": target['name'],
            "candidates": [],
            "dest_lat": target['lat'],
            "dest_lon": target['lon'],
            "route_coords": route_coords,
            "action_icon": action_icon
        }

    except Exception as e:
        logger.error(f"Error in get_navigation_instruction: {e}")
        return _fail(str(destination_name), f"「{destination_name}」のナビ作成中にエラーが発生しました。")