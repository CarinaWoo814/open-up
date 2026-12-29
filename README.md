# Open Up · 开口 — 每日英语滑卡 & 跟读

报纸风的英语学习 PWA：每天自动抓海外热点，生成今日热词与跟读长段，配神经语音朗读、
逐词高亮跟读、打卡盖章与段位成长。纯静态站点，GitHub Pages 免费托管。

## 目录结构

```
index.html              应用本体（逻辑 + 视图）
css/app.css             编译好的样式（Tailwind + 报纸主题），不再依赖任何 CDN
fonts/                  自托管字体（Playfair Display + Lora，各 1 个可变字体文件）
js/confetti.browser.min.js  打卡彩带（本地文件）
data/*.json             全部学习素材（外贸/面试/词汇/外刊/美剧/商务/长段/金句/词典）
daily-news.json         每日抓取结果：新闻 + 今日热词 + 今日长段 + 归档
audio/                  神经语音 mp3 与 index.json（逐词时间戳）
icons/                  PWA 图标
sw.js                   离线缓存
scripts/update_daily.py 每日抓取 + 生成热词/长段
scripts/gen_audio.py    神经语音生成（edge-tts，免费，无需 key）
.github/workflows/daily.yml  定时任务（务必上传这个隐藏目录）
```

## 三步上线

1. **上传全部文件**到公开仓库（`.github` 是隐藏目录，macOS 用 `Cmd+Shift+.`、Windows 勾选“隐藏的项目”才能看到）。
2. **开启 Pages**：Settings → Pages → Source 选 `Deploy from a branch`，分支 `main`、目录 `/ (root)`。
3. **手动跑一次**：Actions → Daily English Update → Run workflow。首次运行会抓当天新闻并生成全部语音，
   约 3–8 分钟；之后每天北京时间 9:00 自动更新。

## 自动化做了什么

- 抓取 10 个公开 RSS 源（SCMP、BBC、The Verge、TechCrunch、NPR、VOA/BBC Learning English），每个源取 1 条，去重后写入 `daily-news.json`。
- 如果配置了 `GEMINI_API_KEY`：把每条新闻改写成 75–110 词的跟读段落 + 中文翻译 + 3 个重点表达，
  并额外生成 **今日热词 4 个** 与 **今日长段 1 篇**。
- 用 edge-tts 为所有卡片生成自然人声 mp3 与逐词时间戳；超过 14 天的新闻语音会自动清理，仓库不会无限膨胀。
- 归档按日期保留 365 天。

## 可选：让内容带中文翻译与热词

Settings → Secrets and variables → Actions → New repository secret：

- Name: `GEMINI_API_KEY`，Value: Google AI Studio 申请的免费 key。
- 不填也能跑：只抓英文原文，翻译位置显示提示文字。

## 语音说明

- 朗读优先使用 `audio/` 里的神经语音（默认 `en-US-AvaMultilingualNeural`，接近真人）。
- 想加英音：`python scripts/gen_audio.py --accent en-GB --voice en-GB-HollieNeural --prune`。
- 语音文件缺失时自动回退到浏览器自带的 speechSynthesis。

## 本地运行

```bash
python3 -m http.server 8000      # 然后打开 http://127.0.0.1:8000
python3 scripts/update_daily.py  # 手动抓一次（需要联网）
pip install edge-tts && python3 scripts/gen_audio.py --prune
```

## 改了内容之后

- 素材改 `data/*.json`，样式改 `css/app.css`（或重新用 Tailwind 编译 `css/input.css`）。
- 推送前把 `sw.js` 里的 `VERSION` 加一版，旧缓存会自动清掉。
