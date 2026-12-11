// Export the official AULA Neos75 website + all 8 live 480x360 demo pages as a zero-dependency
// static bundle (tools/cf-mirror/dist/) for mainland-China-friendly static hosts (e.g. Maoziyun).
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { PLACEHOLDER_ART } from "./demo-art.mjs";
import { DEMO_BINARY_ASSETS, DEMO_TEXT_ASSETS } from "./demo-bundle.mjs";
import { OG_IMAGE_BASE64 } from "./og-image.mjs";
import {
  FAVICON_SVG,
  compareSemver,
  parseSemver,
  renderLlmsTxt,
  renderOfficialSite,
  renderRobotsTxt,
  renderSitemapXml,
} from "./site.mjs";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const OUT_DIR = path.join(HERE, "dist");
const REPO_SLUG = process.env.GITHUB_REPO || "Tsukumi233/aula-neos75-screen";
const MIRROR_ORIGIN = (process.env.MIRROR_ORIGIN || "https://keyboard.hotaron.top").replace(/\/+$/, "");
const BAIDU_PAN_URL = process.env.BAIDU_PAN_URL || "https://pan.baidu.com/s/1ki_WR2AyOboMhMaExLJwYQ?pwd=vc84";
const BAIDU_PAN_CODE = process.env.BAIDU_PAN_CODE || "vc84";

async function loadReleases() {
  try {
    const ctrl = new AbortController();
    const timer = setTimeout(() => ctrl.abort(), 5000);
    const headers = {
      "User-Agent": "Neos75Screen-StaticBuild/1.0",
      Accept: "application/vnd.github+json",
    };
    if (process.env.GITHUB_TOKEN) headers.Authorization = `Bearer ${process.env.GITHUB_TOKEN}`;
    const res = await fetch(`https://api.github.com/repos/${REPO_SLUG}/releases?per_page=20`, {
      headers,
      signal: ctrl.signal,
    });
    clearTimeout(timer);
    if (res.ok) {
      const data = await res.json();
      if (Array.isArray(data) && data.length) return data;
    }
  } catch {
    // Fall back to committed snapshot when build environment cannot reach api.github.com.
  }
  const snap = path.join(HERE, "releases-snapshot.json");
  return JSON.parse(fs.readFileSync(snap, "utf8"));
}

function writeOut(relPath, content) {
  const full = path.join(OUT_DIR, relPath.replace(/^\/+/, ""));
  fs.mkdirSync(path.dirname(full), { recursive: true });
  fs.writeFileSync(full, content);
}

const releases = await loadReleases();
fs.rmSync(OUT_DIR, { recursive: true, force: true });
fs.mkdirSync(OUT_DIR, { recursive: true });

const validReleases = (Array.isArray(releases) ? releases : [])
  .filter(r => r && typeof r === "object" && !r.draft && typeof r.tag_name === "string" && parseSemver(r.tag_name))
  .sort((a, b) => (compareSemver(b.tag_name, a.tag_name) || 0));
const latestStable = validReleases.find(r => !r.prerelease && !(parseSemver(r.tag_name)?.pre.length)) || validReleases[0] || null;
const latestVersion = latestStable ? String(latestStable.tag_name).replace(/^v/i, "") : null;
const latestPublishedAt = latestStable && typeof latestStable.published_at === "string" ? latestStable.published_at : null;
const latestDate = latestPublishedAt ? (latestPublishedAt.match(/^(\d{4}-\d{2}-\d{2})/)?.[1] || null) : null;

const html = renderOfficialSite({
  repoSlug: REPO_SLUG,
  origin: MIRROR_ORIGIN,
  canonicalOrigin: MIRROR_ORIGIN,
  releases,
  panUrl: BAIDU_PAN_URL,
  panCode: BAIDU_PAN_CODE,
  downloadOrigin: MIRROR_ORIGIN,
  preferPan: true,
});

writeOut("index.html", html);
writeOut("download/index.html", html);
writeOut("favicon.svg", FAVICON_SVG);
writeOut("og-image.jpg", Buffer.from(OG_IMAGE_BASE64, "base64"));
writeOut("robots.txt", renderRobotsTxt({ siteOrigin: MIRROR_ORIGIN, repoSlug: REPO_SLUG }));
writeOut("sitemap.xml", renderSitemapXml({ siteOrigin: MIRROR_ORIGIN, lastmod: latestPublishedAt }));
writeOut("llms.txt", renderLlmsTxt({
  siteOrigin: MIRROR_ORIGIN,
  repoSlug: REPO_SLUG,
  latestVersion,
  publishedDate: latestDate,
}));

for (const [urlPath, asset] of Object.entries(DEMO_TEXT_ASSETS)) {
  writeOut(urlPath, asset.body);
  if (urlPath.startsWith("/demo/neos/") && urlPath.endsWith(".html")) {
    writeOut(`${urlPath.slice(0, -".html".length)}/index.html`, asset.body);
  }
}
for (const [urlPath, asset] of Object.entries(DEMO_BINARY_ASSETS)) {
  writeOut(urlPath, Buffer.from(asset.base64, "base64"));
}
for (const [name, svg] of Object.entries(PLACEHOLDER_ART)) {
  writeOut(`demo/art/${name}`, svg);
}

console.log(`Exported static site to ${OUT_DIR} (${releases[0]?.tag_name || "unknown"})`);
