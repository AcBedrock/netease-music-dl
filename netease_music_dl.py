#!/usr/bin/env python3
"""网易云音乐下载器：链接/ID -> 最高可用音质 MP3 + 封面和 ID3 标签。

用法: python netease_music_dl.py "<网易云歌曲链接或ID>" [-o 输出目录] [--force]
默认输出到当前目录下的 downloads/。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from pathlib import Path

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0 Safari/537.36")
HEADERS = {"User-Agent": UA, "Referer": "https://music.163.com/"}
DETAIL_API = "https://music.163.com/api/song/detail/?id={sid}&ids=%5B{sid}%5D"
PLAYER_API = "https://music.163.com/api/song/enhance/player/url?ids=%5B{sid}%5D&br=320000"
OUTER_URL = "https://music.163.com/song/media/outer/url?id={sid}.mp3"
DEFAULT_OUT = Path("downloads")


class DownloadError(Exception):
    pass


def http_open(url: str, timeout: int = 30):
    req = urllib.request.Request(url, headers=HEADERS)
    return urllib.request.urlopen(req, timeout=timeout)


def http_json(url: str):
    with http_open(url) as r:
        return json.loads(r.read().decode("utf-8-sig"))


def resolve_song_id(text: str) -> str:
    text = (text or "").strip()
    if not text:
        raise DownloadError("没有提供网易云歌曲链接或 ID")
    if re.fullmatch(r"\d{5,15}", text):
        return text
    m = re.search(r"(?:[?&#]id=|/song/)(\d{5,15})", text)
    if m:
        return m.group(1)
    m = re.search(r"https?://[^\s<>\"']+", text)
    if m:
        try:
            with http_open(m.group(0), timeout=20) as r:
                final_url = r.geturl()
                body = r.read(200_000).decode("utf-8", "ignore")
        except Exception as exc:
            raise DownloadError(f"打不开这个链接：{exc}") from exc
        m2 = (re.search(r"(?:[?&#]id=|/song/)(\d{5,15})", final_url)
              or re.search(r"(?:song\?id=|\"id\"\s*:\s*)(\d{5,15})", body))
        if m2:
            return m2.group(1)
    raise DownloadError("没从输入里找到网易云歌曲 ID；请粘贴 music.163.com 的歌曲链接或纯数字 ID")


def fetch_song(sid: str) -> dict:
    try:
        data = http_json(DETAIL_API.format(sid=sid))
    except Exception as exc:
        raise DownloadError(f"查询歌曲信息失败：{exc}") from exc
    songs = data.get("songs") or []
    if not songs:
        raise DownloadError("网易云没有返回这首歌的信息，确认一下链接/ID 是否正确")
    return songs[0]


def fetch_stream(sid: str) -> dict:
    """优先要 320kbps 播放地址；拿不到时退回网页外链（通常 128kbps）。"""
    try:
        data = http_json(PLAYER_API.format(sid=sid))
        items = data.get("data") or []
        item = items[0] if items else {}
        if item.get("url") and item.get("code") == 200:
            return item
    except Exception:
        pass
    # 网页版播放按钮走的外链，可匿名获取
    return {"url": OUTER_URL.format(sid=sid), "br": 0, "size": 0, "md5": "",
            "type": "mp3", "fallback": True}


def download_to_file(url: str, dest: Path):
    size = 0
    digest = hashlib.md5()
    with http_open(url, timeout=90) as r:
        ctype = (r.headers.get("Content-Type") or "").lower()
        total = int(r.headers.get("Content-Length") or 0)
        with open(dest, "wb") as f:
            while True:
                chunk = r.read(1 << 20)
                if not chunk:
                    break
                f.write(chunk)
                size += len(chunk)
                digest.update(chunk)
    if total and size != total:
        raise DownloadError(f"音频没有下完整（{size}/{total} 字节）")
    if size < 50_000 or ("html" in ctype or "json" in ctype):
        raise DownloadError("网易云没有返回音频（可能是版权/VIP 限制或链接已过期）")
    return size, digest.hexdigest(), ctype, total


def probe_audio(path: Path) -> dict:
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        with open(path, "rb") as f:
            head = f.read(12)
        ok = head.startswith(b"ID3") or (len(head) > 1 and head[0] == 0xFF and (head[1] & 0xE0) == 0xE0) or b"ftyp" in head
        if not ok:
            raise DownloadError("下载到的文件不是有效音频")
        return {}
    r = subprocess.run(
        [ffprobe, "-v", "error", "-show_entries",
         "format=duration,bit_rate,format_name:format_tags=title,artist,album",
         "-of", "json", str(path)],
        capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode != 0:
        raise DownloadError("下载到的文件不是有效音频：" + (r.stderr.strip()[:200] or "ffprobe 校验失败"))
    try:
        return json.loads(r.stdout or "{}").get("format") or {}
    except Exception:
        return {}


def safe_filename(name: str) -> str:
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name)
    name = re.sub(r"\s+", " ", name).strip(" .")
    return name[:150] or "netease_music"


def make_final_name(song: dict, ext: str) -> str:
    artists = "、".join((a.get("name") or "").strip() for a in song.get("artists") or [] if a.get("name"))
    title = (song.get("name") or "untitled").strip()
    base = f"{title} - {artists}" if artists else title
    return safe_filename(base) + "." + ext


def embed_tags(src: Path, dst: Path, song: dict, cover: Path | None, ext: str) -> bool:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        shutil.copyfile(src, dst)
        return False
    artists = "、".join((a.get("name") or "").strip() for a in song.get("artists") or [] if a.get("name"))
    album = (song.get("album") or {}).get("name") or ""
    cmd = [ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-i", str(src)]
    use_cover = cover is not None and ext == "mp3"
    if use_cover:
        cmd += ["-i", str(cover), "-map", "0:a", "-map", "1:v:0", "-c:v", "mjpeg",
                "-disposition:v:0", "attached_pic"]
    else:
        cmd += ["-map", "0:a"]
    if ext == "mp3":
        cmd += ["-c:a", "copy", "-id3v2_version", "3"]
    elif ext in ("m4a", "aac"):
        cmd += ["-c:a", "copy", "-movflags", "+use_metadata_tags"]
    else:
        cmd += ["-c:a", "copy"]
    if song.get("name"):
        cmd += ["-metadata", f"title={song['name']}"]
    if artists:
        cmd += ["-metadata", f"artist={artists}"]
    if album:
        cmd += ["-metadata", f"album={album}"]
    cmd += [str(dst)]
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode != 0 or not dst.exists() or dst.stat().st_size < 50_000:
        shutil.copyfile(src, dst)
        return False
    return True


def fmt_duration(seconds: float) -> str:
    total = int(seconds)
    return f"{total // 60}:{total % 60:02d}"


def run(text: str, out_dir: Path, force: bool, no_cover: bool) -> int:
    sid = resolve_song_id(text)
    song = fetch_song(sid)
    title = song.get("name") or str(sid)
    artists = "、".join((a.get("name") or "").strip() for a in song.get("artists") or [] if a.get("name"))
    print(f"歌曲：{title}" + (f" - {artists}" if artists else "") + f"（ID {sid}）")
    stream = fetch_stream(sid)
    ext = (stream.get("type") or "mp3").lower()
    if ext not in ("mp3", "flac", "m4a", "aac", "ogg", "wav"):
        ext = "mp3"
    out_dir.mkdir(parents=True, exist_ok=True)
    final = out_dir / make_final_name(song, ext)
    if final.exists() and final.stat().st_size > 50_000 and not force:
        print(f"已存在，跳过下载（要覆盖加 --force）：{final}")
        return 0
    br = stream.get("br") or 0
    quality = f"{br // 1000}kbps" if br else "网页外链默认音质"
    print(f"正在下载（{quality}）…")

    with tempfile.TemporaryDirectory(prefix="netease-dl-") as td:
        tmp = Path(td)
        raw = tmp / f"source.{ext}"
        size, md5, ctype, total = download_to_file(stream["url"], raw)
        if stream.get("size") and size != int(stream["size"]):
            raise DownloadError(f"文件大小对不上（得到 {size}，应为 {stream['size']}）")
        if stream.get("md5") and md5.lower() != str(stream["md5"]).lower():
            raise DownloadError("文件 MD5 校验不一致，下载可能被截断或音源变了")
        info = probe_audio(raw)
        duration = float(info.get("duration") or 0)
        expected = float(song.get("duration") or 0) / 1000.0
        if expected > 10 and duration and duration < expected * 0.8:
            raise DownloadError(
                f"网易云只返回了试听片段（{fmt_duration(duration)} / 完整 {fmt_duration(expected)}），未保存")
        if info.get("bit_rate"):
            br = int(info["bit_rate"])

        cover = None
        if not no_cover:
            pic = ((song.get("album") or {}).get("picUrl") or "").strip()
            if pic:
                try:
                    with http_open(pic, timeout=30) as r:
                        cover_data = r.read(8_000_000)
                    if cover_data[:2] == b"\xff\xd8":  # JPEG，可直接嵌入
                        cover = tmp / "cover.jpg"
                        cover.write_bytes(cover_data)
                except Exception:
                    cover = None

        tagged = tmp / f"tagged.{ext}"
        has_tags = embed_tags(raw, tagged, song, cover, ext)
        if final.exists():
            final.unlink()
        shutil.move(str(tagged), str(final))
        if not final.exists() or final.stat().st_size < 50_000:
            raise DownloadError("保存失败，输出文件不存在或过小")

    size_mb = final.stat().st_size / 1024 / 1024
    bits = []
    if br:
        bits.append(f"{round(br / 1000)} kbps")
    if duration:
        bits.append(fmt_duration(duration))
    bits.append(f"{size_mb:.2f} MB")
    checks = []
    if stream.get("md5"):
        checks.append("MD5 与网易云音源一致")
    checks.append("音频可完整解码")
    if has_tags and ext == "mp3":
        checks.append("已写入标题/歌手/专辑" + ("和封面" if cover else ""))
    elif ext == "mp3":
        checks.append("未写入标签（缺少 ffmpeg）")
    print(f"完成：{final}")
    print("音质：" + " · ".join(bits))
    print("校验：" + "，".join(checks))
    if stream.get("fallback"):
        print("提示：320k 接口未返回地址，已用网页外链音源（通常 128kbps）")
    return 0


def main(argv=None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    parser = argparse.ArgumentParser(description="下载网易云音乐到本地（MP3 + 标签/封面）")
    parser.add_argument("input", nargs="?", help="网易云歌曲链接、分享文案或纯数字歌曲 ID")
    parser.add_argument("-o", "--out", type=Path, default=DEFAULT_OUT, help="输出目录，默认 ./downloads")
    parser.add_argument("--force", action="store_true", help="已存在同名文件时覆盖")
    parser.add_argument("--no-cover", action="store_true", help="不下载/嵌入封面")
    args = parser.parse_args(argv)
    text = args.input
    if not text:
        if sys.stdin.isatty():
            text = input("粘贴网易云歌曲链接或 ID，然后回车：").strip()
        if not text:
            parser.print_usage()
            return 2
    try:
        return run(text, args.out, args.force, args.no_cover)
    except DownloadError as exc:
        print(f"下载失败：{exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("已取消", file=sys.stderr)
        return 130
    except Exception as exc:
        print(f"下载失败：{type(exc).__name__}: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
