import json
import re
import subprocess
import time
import unicodedata
import urllib.request

from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path


# =====================================
# 基础配置
# =====================================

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

MAX_OUTPUT_CHANNELS = 180
MIN_OUTPUT_CHANNELS = 20

CATEGORY_LIMITS = {
    "央视频道": 40,
    "卫视频道": 50,
    "体育频道": 20,
    "少儿频道": 15,
    "影视频道": 25,
    "其他频道": 30,
}

CATEGORY_ORDER = list(CATEGORY_LIMITS)

ALLOWED_SCHEMES = (
    "http://",
    "https://",
    "rtmp://",
    "rtsp://",
    "rtp://",
    "udp://",
)


# =====================================
# 下载直播列表
# =====================================

def download(url):
    request = urllib.request.Request(
        url,
        headers={"User-Agent": "Mozilla/5.0"}
    )

    with urllib.request.urlopen(
        request, timeout=20
    ) as response:
        raw = response.read(5 * 1024 * 1024 + 1)

    if len(raw) > 5 * 1024 * 1024:
        raise ValueError("Source too large")

    return raw.decode(
        "utf-8-sig",
        errors="replace"
    )


# =====================================
# 频道名称标准化
# =====================================

def normalize_name(name):
    name = unicodedata.normalize(
        "NFKC", name
    ).strip().upper()

    name = name.replace("中央电视台", "CCTV")
    name = name.replace("央视", "CCTV")

    name = re.sub(r"[\s_\-]+", "", name)

    match = re.match(r"^CCTV(\d+)(.*)$", name)

    if match:
        number = str(int(match.group(1)))
        suffix = match.group(2)

        if "8K" in suffix:
            return f"CCTV{number}8K"

        if "4K" in suffix:
            return f"CCTV{number}4K"

        if "+" in suffix:
            return f"CCTV{number}+"

        return f"CCTV{number}"

    name = re.sub(
        r"(超清|高清|标清|1080P|720P|HD|SD)$",
        "",
        name
    )

    return name


def display_name(name):
    key = normalize_name(name)

    if re.fullmatch(r"CCTV\d+", key):
        return key

    if re.fullmatch(r"CCTV\d+(4K|8K|\+)", key):
        return key

    return name.strip()


# =====================================
# 自然数字排序
# =====================================

def natural_sort_key(name):
    text = unicodedata.normalize(
        "NFKC", name
    ).upper()

    parts = re.split(r"(\d+)", text)

    return [
        (0, int(part))
        if part.isdigit()
        else (1, part)
        for part in parts
    ]


# =====================================
# 频道分类
# =====================================

def classify(name):
    key = normalize_name(name)

    if key.startswith("CCTV"):
        return "央视频道"

    if "卫视" in name:
        return "卫视频道"

    if any(
        x in name
        for x in ("体育", "足球", "篮球")
    ):
        return "体育频道"

    if any(
        x in name
        for x in ("少儿", "卡通", "动画")
    ):
        return "少儿频道"

    if any(
        x in name
        for x in ("电影", "影视", "剧场")
    ):
        return "影视频道"

    return "其他频道"


# =====================================
# 解析直播 TXT
# =====================================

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

        if not url.lower().startswith(ALLOWED_SCHEMES):
            continue

        channels.append((name, url))

    return channels


# =====================================
# FFprobe 检测线路
# =====================================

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
            item
            for item in data.get("streams", [])
            if item.get("codec_type") == "video"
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
        OSError
    ):
        return None


# =====================================
# 读取旧频道
# =====================================

def load_old_channels():
    if not LIVE.is_file():
        return {}

    text = LIVE.read_text(
        encoding="utf-8-sig"
    )

    result = {}

    for name, url in parse_live(text):
        key = normalize_name(name)

        if key and key not in result:
            result[key] = (name, url)

    return result


# =====================================
# 点播站点去重
# =====================================

def deduplicate_sites(sites):
    result = []
    seen = set()

    for site in sites:
        if not isinstance(site, dict):
            continue

        key = site.get("key")

        if not isinstance(key, str) or not key:
            continue

        if key in seen:
            continue

        seen.add(key)
        result.append(site)

    return result


# =====================================
# 生成精简频道列表
# =====================================

def build_live_content(selected):
    categories = defaultdict(list)

    for name, url in selected:
        category = classify(name)
        categories[category].append(
            (display_name(name), url)
        )

    lines = []
    count = 0

    for category in CATEGORY_ORDER:
        items = categories.get(category, [])

        if not items:
            continue

        items = sorted(
            items,
            key=lambda item: natural_sort_key(item[0])
        )

        limit = CATEGORY_LIMITS[category]

        remaining = MAX_OUTPUT_CHANNELS - count

        items = items[:min(limit, remaining)]

        if not items:
            continue

        lines.append(f"{category},#genre#")

        for name, url in items:
            lines.append(f"{name},{url}")
            count += 1

    return "\n".join(lines) + "\n", count


# =====================================
# 直播合并去重和优选
# =====================================

def update_live():
    groups = defaultdict(list)

    downloaded = 0
    original_count = 0

    for source in LIVE_SOURCES:
        print("Downloading:", source, flush=True)

        try:
            text = download(source)
            channels = parse_live(text)

            if not channels:
                continue

            downloaded += 1
            original_count += len(channels)

            for name, url in channels:
                key = normalize_name(name)

                if key:
                    groups[key].append((name, url))

        except Exception as error:
            print("Download failed:", error, flush=True)

    if downloaded == 0:
        raise RuntimeError(
            "All live sources failed"
        )

    old_channels = load_old_channels()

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

    # 优先检测将会输出的频道
    ordered_keys = sorted(
        candidates,
        key=lambda key: (
            CATEGORY_ORDER.index(
                classify(candidates[key][0][0])
            ),
            natural_sort_key(key)
        )
    )

    probe_urls = []
    seen_urls = set()

    for key in ordered_keys:
        for _, url in candidatesif url in seen_urls:
                continue

            if len(probe_urls) >= MAX_TOTAL_PROBES:
                break

            seen_urls.add(url)
            probe_urls.append(url)

        if len(probe_urls) >= MAX_TOTAL_PROBES:
            break

    print(
        "Streams to probe:",
        len(probe_urls),
        flush=True
    )

    results = {}

    with ThreadPoolExecutor(
        max_workers=MAX_WORKERS
    ) as executor:

        futures = {
            executor.submit(probe, url): url
            for url in probe_urls
        }

        for future in as_completed(futures):
            url = futures[future]

            try:
                results[url] = future.result()
            except Exception:
                results[url] = None

    selected = []
    verified = 0
    fallback = 0

    for key in ordered_keys:
        items = candidates[key]
        valid = []

        for name, url in items:
            result = results.get(url)

            if result is not None:
                valid.append(
                    (
                        result["score"],
                        name,
                        url
                    )
                )

        if valid:
            best = max(
                valid,
                key=lambda item: item[0]
            )

            selected.append(
                (best[1], best[2])
            )

            verified += 1

        else:
            old = old_channels.get(key)

            if old:
                selected.append(old)
            elif items:
                selected.append(items[0])

            fallback += 1

    # 最终按标准化名称去重
    final = {}

    for name, url in selected:
        key = normalize_name(name)

        if key and key not in final:
            final[key] = (name, url)

    content, channel_count = build_live_content(
        final.values()
    )

    if channel_count < MIN_OUTPUT_CHANNELS:
        raise RuntimeError(
            "Too few channels. Old file preserved."
        )

    if channel_count > MAX_OUTPUT_CHANNELS:
        raise RuntimeError(
            "Output channel limit exceeded"
        )

    # 防止空文件覆盖
    if not content.strip():
        raise RuntimeError(
            "Generated live file is empty"
        )

    # 原子替换直播文件
    temporary = LIVE.with_suffix(".txt.tmp")

    temporary.write_text(
        content,
        encoding="utf-8"
    )

    temporary.replace(LIVE)

    print("Sources downloaded:", downloaded)
    print("Original entries:", original_count)
    print("Unique channel groups:", len(groups))
    print("Streams tested:", len(probe_urls))
    print("Verified channels:", verified)
    print("Fallback channels:", fallback)
    print("Final channel count:", channel_count)
    print("Live update completed", flush=True)


# =====================================
# 更新统一配置
# =====================================

def update_official():
    if not OFFICIAL.is_file():
        raise RuntimeError(
            "official.json not found"
        )

    with OFFICIAL.open(
        "r",
        encoding="utf-8"
    ) as file:
        config = json.load(file)

    if not isinstance(config, dict):
        raise RuntimeError(
            "Invalid official.json"
        )

    sites = config.get("sites")

    if not isinstance(sites, list) or not sites:
        raise RuntimeError(
            "Invalid or empty sites"
        )

    config["sites"] = deduplicate_sites(sites)

    if not config["sites"]:
        raise RuntimeError(
            "No valid VOD sites"
        )

    config["lives"] = [
        {
            "name": "流星琅琊高清直播",
            "type": 0,
            "url": LIVE_URL,
            "playerType": 1
        }
    ]

    content = json.dumps(
        config,
        ensure_ascii=False,
        indent=2
    ) + "\n"

    temporary = OFFICIAL.with_suffix(
        ".json.tmp"
    )

    temporary.write_text(
        content,
        encoding="utf-8"
    )

    temporary.replace(OFFICIAL)

    print(
        "VOD sites:",
        len(config["sites"])
    )

    print(
        "Unified config updated",
        flush=True
    )


# =====================================
# 主程序
# =====================================

def main():
    print(
        "Starting TVBox unified update",
        flush=True
    )

    update_live()
    update_official()

    print(
        "TVBox unified update completed",
        flush=True
    )


if __name__ == "__main__":
    main()
