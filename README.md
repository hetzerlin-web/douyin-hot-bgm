# 抖音热歌配剪

一个给 Codex 用的短视频配乐技能。剪片时，它会先看画面、听原声，再从近期抖音热门音乐中挑一首适合的录音，按关键动作和口播安排音乐的进出。**默认不生成音乐。**

## 安装方法

复制下面这句话，直接发给 Codex 即可。

```text
帮我安装「抖音热歌配剪」这个 Skill，链接是 https://github.com/hetzerlin-web/douyin-hot-bgm/tree/main/douyin-hot-bgm
```

如果仓库设为私有，Codex 使用的 GitHub 账号需要有仓库读取权限。

## 使用示例

安装完成后，下一条消息就可以这样说。

> 用 $douyin-hot-bgm 把这组旅行素材剪成 22 秒。第 8 秒推门看到雪山，第 14 秒继续口播，片尾留两秒风声。歌你来定。

> 帮我剪一条产品短片，从最近一周的抖音热歌中挑适合的版本。先核对项目 music 文件夹里的可用音源，把重音对准产品亮相。

## 音乐从哪里来

- 默认按北京时间查最近 7 天的[抖音音乐榜记录](https://dataxapi.com/zh/tools/hot-search/douyin/music/)，结合[热歌榜](https://xingyuan.beer/board/douyin/douyin-music-hot)和[飙升榜](https://xingyuan.beer/board/douyin/douyin-music-rise)核对艺人及版本。这些是第三方记录，无法核实的歌曲不会标为近期热门。
- 有适用的本地录音或可操作的授权曲库时，按实际音源找切点、保留重要原声并混音。曲库文件可按 `艺人 - 完整曲名（版本）.wav` 命名，便于匹配。
- 只有平台内能用且当前无法操作时，交付原声版和补配说明，标明搜索词、画面入点、关键动作和淡出位置。安装包不含歌曲，不提供音乐授权。

## 本地工具

查榜脚本只需 Python 3，在线查榜需要网络。音频分析和混音还需要 FFmpeg，可通过系统 PATH 或 `FFMPEG_BINARY` 指定。可在仓库根目录运行以下命令。

```sh
python douyin-hot-bgm/scripts/charts.py --days 7
python douyin-hot-bgm/scripts/soundtrack.py analyze "音乐.wav" --length 18 --anchor 3.2
python -B -m unittest discover -s tests -v
```

测试在临时目录中运行。找不到 FFmpeg 时，混音测试会跳过。

[查看选曲规则](./douyin-hot-bgm/SKILL.md) · [查看卡点与混音方法](./douyin-hot-bgm/references/edit.md) · [下载 ZIP 备份](./douyin-hot-bgm.zip)
