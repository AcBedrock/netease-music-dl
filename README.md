# netease-music-dl

把网易云音乐网页上能播放的歌曲下载为 MP3：粘贴歌曲链接、分享文案或歌曲 ID，自动获取最高可用音质，校验时长和 MD5，并写入标题、歌手、专辑标签与封面。

## 使用

需要 Python 3.9+。`ffmpeg` 可选，安装后才会写入标签和封面（Windows：`winget install Gyan.FFmpeg`）。

```bash
python netease_music_dl.py "https://music.163.com/#/song?id=2098860563"
python netease_music_dl.py 2098860563 -o downloads
```

参数：`-o, --out` 指定输出目录（默认 `./downloads`）；`--force` 覆盖已有文件；`--no-cover` 不下载封面。

## GitHub Actions

仓库页面 → **Actions** → **Download NetEase Music** → **Run workflow**，填入歌曲链接、分享文案或 ID。运行结束后在该次运行的 **Artifacts** 下载 `netease-music`（保留 1 天）。

## 说明

只下载网页上能匿名播放的歌曲，不绕过 VIP、付费或 DRM。接口拿不到音频或只返回试听片段时会报错，不保存不完整文件。非官方工具，仅供个人备份，请遵守版权法规。

## License

[MIT](LICENSE)
