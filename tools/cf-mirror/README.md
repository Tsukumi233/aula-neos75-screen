# Cloudflare Worker 官网与国内更新镜像（Neos75 Screen）

免绑卡、发版零改动的项目官网与专属 GitHub Releases 镜像 Worker，仅放行 `Tsukumi233/aula-neos75-screen` 仓库，为国内无代理用户同时提供：

1. **项目官方网站与下载中心**（`https://keyboard.hotaron.top/`，页面渲染在 [site.mjs](site.mjs)）：沿用 Neos75 桌面端界面语言与四款官方配色，直接内嵌真实 `design/neos/` 480×360 实时页面（以 [demo-art.mjs](demo-art.mjs) 几何占位图替代原厂底图，由 [sync-demo.mjs](sync-demo.mjs) 同步至 [demo-bundle.mjs](demo-bundle.mjs)）与 1:1 实物键盘交互视图，并提供最新正式版/测试版高速直链与历史更新日志。
2. **Windows 自动更新镜像**：兼容 `electron-updater`（Atom Feed + Releases API + `latest.yml`/`beta.yml` + 透传 `Range` 头的 `.blockmap` 差量下载与 SHA-512 校验）。
3. **macOS 检查更新与下载镜像**：代理 `/api/v3/repos/Tsukumi233/aula-neos75-screen/releases...` 并带 120 秒边缘缓存，规避 `api.github.com` 被墙与匿名限流。

## 快速部署（任选一种）

### 方式 A：命令行 `wrangler`（推荐）

1. 确认根域名 `hotaron.top` 已接入 Cloudflare DNS，且未手动创建冲突的 `keyboard` A / AAAA / CNAME 记录；[wrangler.toml](wrangler.toml) 与 [app/main/updater.js](../../app/main/updater.js) 已默认配置为 `keyboard.hotaron.top`。
2. 在本目录部署：
   ```sh
   npx wrangler login
   npx wrangler deploy
   ```
3. （可选，推荐）配置一个**无写权限**的 GitHub Fine-grained PAT（仅 Public repositories 只读），将 GitHub API 额度从 60 次/小时提升到 5000 次/小时：
   ```sh
   npx wrangler secret put GITHUB_TOKEN
   ```

### 方式 B：Cloudflare 网页控制台粘贴部署

1. 打开 Cloudflare Dashboard → **Workers & Pages** → 创建 Worker（如 `neos75-mirror`）。
2. 将 [worker.mjs](worker.mjs) 全文粘贴到编辑器并点击 **Deploy**。
3. 在该 Worker 的 **Settings → Domains & Routes → Add → Custom Domain** 绑定 `keyboard.hotaron.top`，Cloudflare 会自动签发 HTTPS 证书并添加 DNS 记录。
4. （可选）在 **Settings → Variables and Secrets** 添加 Secret `GITHUB_TOKEN`。

## 上线验收

部署完成后可直接访问或用 `curl` 验证：

- `https://keyboard.hotaron.top/health` → 返回 `{"ok":true,"repo":"Tsukumi233/aula-neos75-screen","worker":"neos75-cf-mirror"}`
- `https://keyboard.hotaron.top/` → 打开中文下载页（含 Open Graph / Twitter Card / JSON-LD 结构化数据），点击 Windows / macOS 安装包确认下载走自有域名且不跳回 `githubusercontent.com`
- `https://keyboard.hotaron.top/robots.txt` · `/sitemap.xml` · `/llms.txt` · `/og-image.jpg` → 确认搜索引擎与 AI 检索元数据及社交预览图均返回 `200 OK`
- `curl -I -H "Range: bytes=0-1023" "https://keyboard.hotaron.top/Tsukumi233/aula-neos75-screen/releases/download/<tag>/Neos75Screen-Setup-<ver>.exe"` → 确认返回 `206 Partial Content` 与 `Content-Range`
