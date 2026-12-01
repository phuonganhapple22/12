#!/usr/bin/env python3
"""Tải playlist gốc, lọc kênh cần dùng, ghi ra tv360-12.m3u và chèn kênh dự phòng vào playlist tổng truyenhinh.m3u (token luôn mới)."""
import json, os, re, sys, time, unicodedata, urllib.request

# Nguồn 1 (chính): SOURCE_URL.  Nguồn 2, 3...: SOURCE_URL_2, SOURCE_URL_3 ... (đều để trong GitHub Secret).
# Mỗi mục trong playlists.json chọn nguồn bằng "source": "2" (không ghi = nguồn 1).
# SOURCE_FILE / SOURCE_FILE_2 ... chỉ dùng để test offline.
# Nguồn gắn thẳng trong code (không cần Secret). Nếu có Secret/biến môi trường SOURCE_URL_<số> thì nó được ưu tiên.
BUILTIN_URLS = {"3": "https://tinyurl.com/xoilacz3"}

def src_env(prefix, key):
    return os.environ.get(prefix if key == "1" else f"{prefix}_{key}", "").strip()
# File cấu hình: {"tên-file.m3u": ["regex tên kênh", ...], ...}
# Muốn thêm 1 file m3u mới chỉ cần thêm 1 dòng vào playlists.json.
CONFIG = os.environ.get("CONFIG", "playlists.json")
OUTPUT_DIR = os.environ.get("OUTPUT_DIR", "out")

USER_AGENTS = ["Dalvik/2.1.0", "VLC/3.0.20 LibVLC/3.0.20",
               "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/154.0.0.0 Safari/537.36"]

def download(url, key="1"):
    """Tải playlist nguồn (tự theo chuyển hướng, kể cả link rút gọn tinyurl). Lỗi -> trả về None."""
    last = None
    for ua in USER_AGENTS:
        for _ in range(2):
            try:
                req = urllib.request.Request(url, headers={"User-Agent": ua, "Accept": "*/*"})
                with urllib.request.urlopen(req, timeout=30) as r:
                    return r.read().decode("utf-8", "replace")
            except Exception as e:
                last = e
                time.sleep(3)
    print(f"Không tải được nguồn {key}: {last}")
    return None

def load_source(key):
    """Đọc 1 nguồn, trả về list kênh (tên, dòng) hoặc None nếu không có/không tải được/không phải m3u."""
    f, u = src_env("SOURCE_FILE", key), src_env("SOURCE_URL", key) or BUILTIN_URLS.get(key, "")
    if f:
        text = open(f, encoding="utf-8").read()
    elif u:
        text = download(u, key)
    else:
        print(f"Nguồn {key}: chưa cấu hình ({'SOURCE_URL' if key == '1' else 'SOURCE_URL_' + key}), bỏ qua.")
        return None
    if not text:
        return None
    if text.lstrip().startswith("{"):          # nguồn JSON (vd. tinyurl.com/xoilacz3)
        chans = parse_json(text)
        if not chans:
            print(f"Nguồn {key}: JSON không có kênh nào đọc được. 300 ký tự đầu:\n" + text[:300])
            return None
    elif "#EXTINF" not in text:
        print(f"Nguồn {key}: nội dung không phải m3u/json. 300 ký tự đầu:\n" + text[:300])
        return None
    else:
        chans = parse(text)
    print(f"Nguồn {key}: {len(chans)} kênh")
    if os.environ.get("LIST_NAMES"):
        print(f"Các kênh trong nguồn {key}:", " | ".join(n for n, _ in chans))
    return chans

def _first_stream(ch):
    """Lấy stream đầu tiên (remote_data có url) của 1 kênh JSON."""
    cands = list(ch.get("streams") or [])
    for src in ch.get("sources") or []:
        for ct in src.get("contents") or []:
            cands += ct.get("streams") or []
    for st in cands:
        rd = st.get("remote_data") if isinstance(st, dict) else None
        if isinstance(rd, dict) and rd.get("url"):
            return rd
    return None

def _json_entry(ch, group):
    rd = _first_stream(ch)
    if not rd:
        return None
    q = lambda v: str(v).replace('"', "'")
    name = re.sub(r"\s+", " ", str(ch.get("name", ""))).strip()
    logo = ch.get("home_logo") or (ch.get("image") or {}).get("url") or ""
    lines = [f'#EXTINF:-1 tvg-id="{q(ch.get("id", ""))}" tvg-name="{q(name)}" '
             f'tvg-logo="{q(logo)}" group-title="{q(group)}",{name}']
    kp = dict(rd.get("kodi_properties") or {})
    drm = rd.get("drm") or {}
    if not kp:                                   # nguồn chỉ có manifest_type/drm -> tự dựng KODIPROP
        if rd.get("manifest_type"):
            kp["inputstream.adaptive.manifest_type"] = rd["manifest_type"]
        if drm.get("type"):
            kp["inputstream.adaptive.license_type"] = drm["type"]
        if drm.get("license_key"):
            kp["inputstream.adaptive.license_key"] = drm["license_key"]
    for k, v in kp.items():
        lines.append(f"#KODIPROP:{k.replace('inpustream', 'inputstream')}={v}")   # sửa lỗi gõ sai của nguồn
    headers = rd.get("headers") or {}
    for k, v in headers.items():
        if k.lower() == "user-agent":
            lines.append(f"#EXTVLCOPT:http-user-agent={v}")
        elif k.lower() in ("referer", "referrer"):
            lines.append(f"#EXTVLCOPT:http-referrer={v}")
    if headers:
        lines.append("#EXTHTTP:" + json.dumps(headers, ensure_ascii=False))
    lines.append(rd["url"])
    return name, lines

def parse_json(text):
    """Nguồn dạng JSON (providers -> groups -> channels -> sources -> contents -> streams).
    Đổi sang cùng dạng (tên, [dòng m3u]) như parse(); mỗi kênh lấy stream đầu tiên. Lỗi -> None."""
    try:
        data = json.loads(text)
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    groups = list(data.get("groups") or [])
    for pv in data.get("providers") or []:
        groups += pv.get("groups") or []
    out = []
    for g in groups:
        for ch in g.get("channels") or []:
            e = _json_entry(ch, g.get("name", ""))
            if e:
                out.append(e)
    return out or None

def parse(text):
    """Trả về list (tên, [các dòng của kênh]). Dòng URL luôn được đặt cuối khối,
    nên nguồn để #KODIPROP/#EXTVLCOPT sau URL vẫn đọc đủ."""
    blocks, cur = [], None
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith("#EXTINF"):
            cur = [line, [], []]            # extinf, các dòng #, các dòng url
            blocks.append(cur)
        elif cur is not None:
            (cur[1] if line.startswith("#") else cur[2]).append(line)
    out = []
    for ext, opts, urls in blocks:
        if not urls:
            continue
        name = re.sub(r"\s+", " ", ext.rsplit(",", 1)[-1]).strip()
        name = re.sub(r"\s*Update:.*$", "", name).strip()
        out.append((name, [ext] + opts + urls))
    return out

def norm(t):
    """Chuẩn hóa unicode (NFC) để regex tiếng Việt khớp dù nguồn gõ dấu kiểu nào."""
    return unicodedata.normalize("NFC", t)

def rename_entry(lines, new_name):
    """Đổi tên hiển thị của 1 kênh (dòng #EXTINF), giữ nguyên các dòng còn lại."""
    out = list(lines)
    head = out[0].rsplit(",", 1)[0]
    head = re.sub(r'tvg-name="[^"]*"', f'tvg-name="{new_name}"', head)
    out[0] = head + "," + new_name
    return out

def set_group(lines, group):
    """Đặt group-title cho kênh (thêm mới nếu dòng #EXTINF chưa có)."""
    out = list(lines)
    head, name = out[0].rsplit(",", 1)
    if re.search(r'group-title="[^"]*"', head):
        head = re.sub(r'group-title="[^"]*"', f'group-title="{group}"', head)
    else:
        head += f' group-title="{group}"'
    out[0] = head + "," + name
    return out

def merge(base_path, specs, sources):
    """Lấy playlist tổng (base_path), chèn kênh mới từ nguồn vào. Trả về list (tên, dòng) hoặc None.

    Mỗi spec trong "channels":
      match   : regex tên kênh
      match_group : regex group-title gốc của nguồn (kênh khớp match HOẶC match_group đều được lấy)
      exclude : regex loại bớt (tùy chọn)
      all     : true = lấy TẤT CẢ kênh khớp (mặc định chỉ lấy kênh đầu tiên)
      group   : đặt group-title cho các kênh lấy được (tùy chọn)
      rename  : đổi tên (chỉ dùng khi không có "all")
      after   : chèn sau kênh có tên này (hoặc danh sách tên: lấy tên đầu tiên đang có), không có thì chèn cuối
      source  : "1" (mặc định, SOURCE_URL) hoặc "2" (SOURCE_URL_2) ... nguồn để lấy kênh
    """
    base = parse(open(base_path, encoding="utf-8").read())
    added = 0
    for sp in specs:
        key = str(sp.get("source", "1"))
        channels = sources.get(key)
        if channels is None:
            print(f"  Bỏ qua mục {sp.get('match') or sp.get('match_group')}: nguồn {key} không dùng được lần này.")
            continue
        pat = re.compile(norm(sp["match"]), re.I) if sp.get("match") else None
        gpat = re.compile(norm(sp["match_group"]), re.I) if sp.get("match_group") else None
        exc = re.compile(norm(sp["exclude"]), re.I) if sp.get("exclude") else None
        def ok(n, l):
            gm = re.search(r'group-title="([^"]*)"', l[0])
            g = norm(gm.group(1)) if gm else ""
            return bool((pat and pat.search(norm(n))) or (gpat and gpat.search(g)))
        hits = [(n, l) for n, l in channels
                if ok(n, l) and not (exc and exc.search(norm(n)))]
        if not hits:
            print(f"  Không thấy kênh khớp {sp.get('match') or sp.get('match_group')} trong nguồn, bỏ qua.")
            continue
        if not sp.get("all"):
            hits = hits[:1]
        after = sp.get("after")
        names = [bn for bn, _ in base]
        pos_name = next((a for a in after if a in names), None) if isinstance(after, list) else after
        for n, l in hits:
            name = (sp.get("rename") if not sp.get("all") else None) or n
            lines = rename_entry(l, name) if name != n else list(l)
            if sp.get("group"):
                lines = set_group(lines, sp["group"])
            base = [(bn, bl) for bn, bl in base if bn != name]   # xóa bản cũ (nếu có) trước khi chèn
            pos = next((i for i, (bn, _) in enumerate(base) if bn == pos_name), None)
            base.insert(len(base) if pos is None else pos + 1, (name, lines))
            pos_name = name            # kênh sau nằm ngay sau kênh vừa chèn -> giữ đúng thứ tự nguồn
            added += 1
        if sp.get("group"):
            print(f"  [{sp['group']}] +{len(hits)} kênh: " + ", ".join(n for n, _ in hits))
    return base if added else None

def main():
    import json
    config = json.load(open(CONFIG, encoding="utf-8"))
    need = {"1"}
    for patterns in config.values():
        if isinstance(patterns, dict):
            need |= {str(sp.get("source", "1")) for sp in patterns["channels"]}
    sources = {k: load_source(k) for k in sorted(need)}
    if sources.get("1") is None:
        sys.exit("Không có nguồn chính (SOURCE_URL) -> dừng, giữ nguyên file cũ trên nhánh.")
    channels = sources["1"]
    os.makedirs(OUTPUT_DIR, exist_ok=True)
    written = 0
    for filename, patterns in config.items():
        if "/" in filename or not filename.endswith(".m3u"):
            print(f"Bỏ qua tên file không hợp lệ: {filename}")
            continue
        if isinstance(patterns, dict):      # kiểu gộp vào playlist tổng: {"base": "...", "channels": [...]}
            keep = merge(patterns["base"], patterns["channels"], sources)
            if keep is None:
                print(f"{filename}: nguồn không có kênh cần chèn, giữ nguyên file cũ trên nhánh.")
                continue
        else:                               # kiểu cũ: chỉ lọc kênh theo regex
            pats = [re.compile(p, re.I) for p in patterns]
            keep = [(n, l) for n, l in channels if any(p.search(n) for p in pats)]
        if not keep:
            print(f"{filename}: không có kênh khớp, giữ nguyên file cũ trên nhánh.")
            continue
        lines = ["#EXTM3U"]
        for _, l in keep:
            lines += l
        with open(os.path.join(OUTPUT_DIR, filename), "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
        print(f"{filename}: {len(keep)} kênh")
        written += 1
    if not written:
        sys.exit("Không ghi được file nào.")

if __name__ == "__main__":
    main()
