# The Daily Pulse 语脉英文简报 · 3 步免费上线指南

无需买服务器、无需充值。用免费 GitHub 账号上传这套文件，你的手机主屏幕就能拥有一份**每天上午 9 点自动抓海外热点新闻的报纸风英文学习 App**。

## 第 1 步：免费注册 GitHub 并新建仓库
1. 打开 https://github.com ，用邮箱免费注册账号（不用绑卡）。
2. 登录后点击右上角 **「+」→ New repository**。
3. 仓库名填 `daily-pulse`，权限选 **Public（公开）**，点击 **Create repository**。

## 第 2 步：上传本压缩包里的全部文件
1. 解压 `daily-pulse-web.zip`，会看到：`index.html`、`daily-news.json`、`manifest.json`、`scripts/`、`.github/`。
2. 在新建的仓库页面点击 **Add file → Upload files**，把以上全部文件和文件夹拖进去，点 **Commit changes** 提交。
   > 小提示：macOS 或 Windows 如果默认隐藏 `.github` 文件夹，按 `Cmd+Shift+.`（Mac）或勾选“隐藏的项目”（Windows）即可看到。

## 第 3 步：打开网页开关 & 装到手机
1. 进入仓库 **Settings → Pages**。
2. 在 **Build and deployment / Source** 选择 **Deploy from a branch**，分支选 `main`、文件夹选 `/ (root)`，点击 **Save**。
3. 等约 1 分钟刷新页面，顶部会出现你的专属网址：`https://你的用户名.github.io/daily-pulse/`。
4. 用手机 Safari（iPhone）或 Chrome（Android）打开这个网址 → **添加到主屏幕**，全屏体验和原生 App 一样！

## 可选进阶：让每天自动抓的新闻自带中文翻译 & 重点词
默认情况下，脚本每天免费抓取 BBC、The Verge、TechCrunch、NPR 的**当天英文新闻标题和摘要**（并自动归档最多 365 天）。
如果你也想让它**每天自动翻译成中文 + 改写为 80–110 词跟读长段 + 提取 3 个高阶表达**：
1. 在仓库 **Settings → Secrets and variables → Actions** 点击 **New repository secret**。
2. Name 填 `GEMINI_API_KEY`，Value 填入你的 Gemini API Key（可在 Google AI Studio 申请免费额度）。
3. 进入仓库 **Actions → Daily English News Update → Run workflow** 点一下手动测试运行即可！
