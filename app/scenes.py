"""多场景抓拍配置中心 (Scene Profiles)：
将底层识别算法、器械检测类别、背景/镜面干扰过滤、云端大模型视觉提示词与导出文案统一按场景解耦，
使工具一套引擎通吃：冲浪水上、滑雪滑板、舞蹈室内、球类运动赛事、夏令营与亲子旅拍。
"""

from __future__ import annotations

from typing import Any

SCENE_PROFILES: dict[str, dict[str, Any]] = {
    "surf": {
        "id": "surf",
        "name": "🏄 冲浪 / 桨板水上",
        "name_en": "🏄 Surfing / SUP",
        "short_title": "冲浪课程",
        "short_title_en": "Surf_Session",
        "group_term": "教练课堂",
        "person_term": "学员",
        "equip_term": "冲浪板",
        "cloth_term": "防晒服/湿衣",
        # COCO: 37=surfboard, 36=skateboard, 8=boat
        "coco_equip_classes": [37, 36],
        "equip_conf_thresh": 0.35,
        "use_foot_board_fallback": True,
        "equip_weight": 0.55,
        "cloth_weight": 0.45,
        # 允许水里远处半身教练同框，不做激进小脸裁剪
        "foreground_min_face_area_ratio": 0.0,
        "default_burst_gap": 2.5,
        "default_target_photos": 15,
        "cloud_cue_hint": "五官脸型、湿发/麻花辫等发型、教练鸭舌帽/渔夫帽、防晒服/湿衣款式，以及脚下冲浪板颜色与板面字母图案（注意中途可能换板）",
    },
    "ski": {
        "id": "ski",
        "name": "🎿 滑雪 / 陆冲滑板 (Beta)",
        "name_en": "🎿 Ski / Skate (Beta)",
        "short_title": "滑雪滑板课",
        "short_title_en": "Ski_Skate",
        "group_term": "教练班级",
        "person_term": "学员",
        "equip_term": "雪板/滑板",
        "cloth_term": "雪服/护具",
        # COCO: 30=skis, 31=snowboard, 36=skateboard
        "coco_equip_classes": [30, 31, 36],
        "equip_conf_thresh": 0.30,
        "use_foot_board_fallback": True,
        "equip_weight": 0.42,
        "cloth_weight": 0.58,
        "foreground_min_face_area_ratio": 0.12,
        "default_burst_gap": 2.0,
        "default_target_photos": 15,
        "cloud_cue_hint": "雪服上衣与雪裤撞色搭配、头盔颜色与装饰（如小乌龟/兔耳护具）、雪镜颜色、单双板/滑板颜色及身形高矮",
    },
    "dance": {
        "id": "dance",
        "name": "💃 舞蹈 / 室内才艺 (Beta)",
        "name_en": "💃 Dance / Studio (Beta)",
        "short_title": "舞蹈才艺课",
        "short_title_en": "Dance_Class",
        "group_term": "授课班级",
        "person_term": "学员",
        "equip_term": "道具配饰",
        "cloth_term": "练功服/穿搭",
        # 室内舞蹈关闭板类检测，避免把木地板线条或瑜伽垫误框为滑板！
        "coco_equip_classes": [],
        "equip_conf_thresh": 0.50,
        "use_foot_board_fallback": False,
        "equip_weight": 0.0,
        "cloth_weight": 1.0,
        # 🔥 核心防镜子倒影与后排坐着围观小脸：小于画面最大主脸面积 28% 且非高置信近景的小虚影自动忽略！
        "foreground_min_face_area_ratio": 0.28,
        "default_burst_gap": 2.0,
        "default_target_photos": 12,
        "cloud_cue_hint": "五官脸型、发型发饰、上衣+裤裙+舞鞋全身穿搭色彩款式（注意：请忽略教室背景镜子里的远处倒影虚影和后排坐着围观的模糊背景人物，仅识别前景主摄人物）",
    },
    "sports": {
        "id": "sports",
        "name": "🏀 球类 / 田径赛事 (Beta)",
        "name_en": "🏀 Ball / Track Sports (Beta)",
        "short_title": "运动青训与赛事",
        "short_title_en": "Sports_Match",
        "group_term": "队伍/班级",
        "person_term": "队员",
        "equip_term": "球拍/器械",
        "cloth_term": "球衣/号码",
        # COCO: 32=sports ball, 38=tennis racket, 34=baseball bat, 1=bicycle
        "coco_equip_classes": [38, 32, 1, 34],
        "equip_conf_thresh": 0.35,
        "use_foot_board_fallback": False,
        "equip_weight": 0.20,
        "cloth_weight": 0.80,
        # 过滤球场看台与隔壁场地远处极小路人脸
        "foreground_min_face_area_ratio": 0.22,
        "default_burst_gap": 1.8,
        "default_target_photos": 15,
        "cloud_cue_hint": "五官发型、球衣配色、**重点读取球衣胸前/背后印刷号码或号码布数字**、护腕发带配饰及球鞋颜色（忽略看台或场边远处模糊观众）",
    },
    "camp": {
        "id": "camp",
        "name": "🏕️ 夏令营 / 团体旅拍 (Beta)",
        "name_en": "🏕️ Camp / Group Tour (Beta)",
        "short_title": "研学营与旅拍",
        "short_title_en": "Camp_Tour",
        "group_term": "小队/家庭",
        "person_term": "营员/成员",
        "equip_term": "背包/帽饰",
        "cloth_term": "日常穿搭",
        # COCO: 24=backpack, 25=umbrella, 26=handbag
        "coco_equip_classes": [24],
        "equip_conf_thresh": 0.38,
        "use_foot_board_fallback": False,
        "equip_weight": 0.20,
        "cloth_weight": 0.80,
        # 夏令营经常拍多排集体合照，不过滤同框较小人脸
        "foreground_min_face_area_ratio": 0.0,
        "default_burst_gap": 2.0,
        "default_target_photos": 20,
        "cloud_cue_hint": "五官脸型、眼镜、营帽/遮阳帽、T恤营服细节、裤装鞋袜颜色以及双肩背包款式",
    },
}

STAFF_KEYWORDS = ("教练", "老师", "领队", "助教", "摄影", "导师", "coach", "teacher")


def get_scene_profile(scene_type: str | None) -> dict[str, Any]:
    key = (scene_type or "surf").strip().lower()
    return SCENE_PROFILES.get(key, SCENE_PROFILES["surf"])


def list_scene_profiles() -> list[dict[str, Any]]:
    return list(SCENE_PROFILES.values())


def infer_is_staff_by_name(name: str) -> int:
    low = (name or "").strip().lower()
    return 1 if any(kw in low for kw in STAFF_KEYWORDS) else 0
