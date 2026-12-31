import json
import re
import subprocess
import time
import unicodedata
import urllib.request

from pathlib import Path
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed


# ==========================================
# 基础配置
# ==========================================

OFFICIAL = Path("official.json")
LIVE = Path("live.txt")

LIVE_SOURCES = [
    "http://8.138.7.223/live.txt",
]

LIVE_URL = (
    "https://raw.githubusercontent.com/"
    "liuxinglangya/liuxing-tvbox-source/"
    "main/live.txt"
)

PROBE_TIMEOUT = 6
MAX_WORKERS = 8
MAX_CANDIDATES = 3
MAX_TOTAL_PROBES = 500

MIN_OUTPUT_CHANNELS = 20
MAX_OUTPUT_CHANNELS = 180

CATEGORY_ORDER = [
    "央视频道",
    "卫视频道",
    "体育频道",
    "少儿频道",
    "影视频道",
    "其他频道",
]

CATEGORY_LIMITS = {
    "央视频道": 40,
    "卫视频道": 50,
    "体育频道": 20,
    "少儿频道": 15,
    "影视频道": 25,
    "其他频道": 30,
}

ALLOWED_SCHEMES = (
    "http://",
    "https://",
    "rtmp://",
    "rtsp://",
    "rtp://",
    "udp://",
)


# ==========================================
# 下载直播列表
# ==========================================

def download(url):
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0"
        }
    )

    with urllib.request.urlopen(
        request,
        timeout=20
    ) as response:
        raw = response.read(
            5 * 1024 * 1024 + 1
        )

    if len(raw) > 5 * 1024 * 1024:
        raise ValueError("Source too large")

    return raw.decode(
        "utf-8-sig",
        errors="replace"
    )


# ==========================================
# 频道名称标准化
# ==========================================

def normalize_name(name):
    name = unicodedata.normalize(
        "NFKC",
        name
    )

    name = name.strip().upper()

    name = name.replace(
        "中央电视台",
        "CCTV"
    )

    name = name.replace(
        "央视",
        "CCTV"
    )

    name = re.sub(
        r"[\s_\-]+",
        "",
        name
    )

    # 统一 CCTV 常见名称
    match = re.match(
        r"^CCTV(\d+)(.*)$",
        name
    )

    if match:
        number = str(int(match.group(1)))
        suffix = match.group(2)

        # 保留独立的4K、8K频道
        if "4K" in suffix:
            return f"CCTV{number}4K"

        if "8K" in suffix:
            return f"CCTV{number}8K"

        if "+" in suffix:
            return f"CCTV{number}+"

        return f"CCTV{number}"

    name = re.sub(
        r"(超清|高清|标清|1080P|720P|HD|SD)$",
        "",
        name
    )

    return name


# ==========================================
# 频道显示名称
# ==========================================

def display_name(name):
    key = normalize_name(name)

    if re.fullmatch(r"CCTV\d+", key):
        return key

    if re.fullmatch(r"CCTV\d+\+", key):
        return key

    if re.fullmatch(r"CCTV\d+(4K|8K)", key):
        return key

    return name.strip()


# ==========================================
# 自然数字排序
# ==========================================

def natural_sort_key(name):
    text = unicodedata.normalize(
        "NFKC",
        name
    ).upper()

    parts = re.split(r"(\d+)", text)

    return [
        (0, int(part)) if part.isdigit()
        else (1, part)
        for part in parts
    ]


# ==========================================
# 自动分类
# ==========================================

def classify(name):
    key = normalize_name(name)

    if key.startswith("CCTV"):
        return "央视频道"

    if "卫视" in name:
        return "卫视频道"

    if any(
        word in name
        for word in ("体育", "足球", "篮球")
    ):
        return "体育频道"

    if any(
        word in name
        for word in ("少儿", "卡通", "动画")
    ):
        return "少儿频道"

    if any(
        word in name
        for word in ("电影", "影视", "剧场")
    ):
        return "影视频道"

    return "其他频道"


# ==========================================
# 解析 TXT 直播列表
# ==========================================

def parse_live(text):
    channels = []

    for line in text.splitlines():
        line = line.strip()

        if not line or line.startswith("#"):
            continue

        if "," not in line:
            continue

        name, url = line.split(",", 1)

        name = name.strip()
        url = url.strip()

        if not name or not url:
            continue

        if url == "#genre#":
            continue

        if not url.startswith(ALLOWED_SCHEMES):
            continue

        channels.append((name, url))

    return channels


# ==========================================
# FFprobe 检测线路
# ==========================================

def probe(url):
    command = [
        "ffprobe",
        "-v", "error",
        "-show_entries",
        "stream=codec_type,width,height",
        "-of", "json",
        url
    ]

    start = time.monotonic()

    try:
        process = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=PROBE_TIMEOUT
        )

        elapsed = time.monotonic() - start

        if process.returncode != 0:
            return None

        data = json.loads(process.stdout)

        videos = [
            stream
            for stream in data.get("streams", [])
            if stream.get("codec_type") == "video"
        ]

        if not videos:
            return None

        resolution = max(
            int(v.get("width") or 0)
            * int(v.get("height") or 0)
            for v in videos
        )

        if resolution <= 0:
            return None

        score = (
            min(resolution / 1000000, 2.1) * 30
            - elapsed * 25
        )

        return {
            "score": score,
            "resolution": resolution,
            "elapsed": elapsed,
        }

    except (
        subprocess.TimeoutExpired,
        json.JSONDecodeError,
        ValueError,
        OSError,
    ):
        return None


# ==========================================
# 读取历史直播频道
# ==========================================

def load_old_channels():
    if not LIVE.exists():
        return {}

    try:
        text = LIVE.read_text(
            encoding="utf-8-sig"
        )
    except OSError:
        return {}

    old = {}

    for name, url in parse_live(text):
        key = normalize_name(name)

        if key and key not in old:
            old[key] = (name, url)

    return old


# ==========================================
# 直播合并、去重、优选
# ==========================================

def update_live():
    groups = defaultdict(list)

    downloaded = 0
    original_count = 0

    for source in LIVE_SOURCES:
        print("Downloading:", source)

        try:
            text = download(source)
            channels = parse_live(text)

            if not channels:
                print("No valid channels:", source)
                continue

            downloaded += 1
            original_count += len(channels)

            for name, url in channels:
                key = normalize_name(name)

                if key:
                    groups[key].append((name, url))

        except Exception as error:
            print(
                "Download failed:",
                source,
                error
            )

    if downloaded == 0:
        print("All live sources failed")
        print("Old live.txt preserved")
        return False

    old_channels = load_old_channels()

    # 每个频道最多保留3条候选线路
    candidates = {}

    for key, items in groups.items():
        seen = set()
        unique = []

        old = old_channels.get(key)

        if old:
            unique.append(old)
            seen.add(old[1])

        for name, url in items:
            if url in seen:
                continue

            seen.add(url)
            unique.append((name, url))

            if len(unique) >= MAX_CANDIDATES:
                break

        if unique:
            candidates[key] = unique

    # 收集待检测地址
    urls = list(dict.fromkeys(
        url
        for items in candidates.values()
        for _, url in items
    ))

    # 超过检测上限时不放弃整次更新
    probe_urls = urls[:MAX_TOTAL_PROBES]

