const assert = require("node:assert/strict");
const path = require("node:path");
const test = require("node:test");
const { pathToFileURL } = require("node:url");

const WORKER_URL = pathToFileURL(path.join(__dirname, "../tools/cf-mirror/worker.mjs")).href;

function createMemoryCache() {
  const store = new Map();
  return {
    store,
    async match(req) {
      const key = typeof req === "string" ? req : req.url;
      const entry = store.get(key);
      return entry ? entry.clone() : undefined;
    },
    async put(req, res) {
      const key = typeof req === "string" ? req : req.url;
      store.set(key, res.clone());
    },
  };
}

test("cf-mirror health endpoint, method guard, and strict repo allow-list", async () => {
  const { handleRequest } = await import(WORKER_URL);
  const fetchCalls = [];
  const fakeFetch = async url => {
    fetchCalls.push(url);
    return new Response("unexpected", { status: 500 });
  };

  // /health works without touching upstream
  const health = await handleRequest(new Request("https://keyboard.hotaron.top/health"), {}, null, {
    fetchFn: fakeFetch,
    cache: createMemoryCache(),
  });
  assert.equal(health.status, 200);
  const healthJson = await health.json();
  assert.equal(healthJson.ok, true);
  assert.equal(healthJson.repo, "Tsukumi233/aula-neos75-screen");

  // POST rejected with 405
  const postRes = await handleRequest(new Request("https://keyboard.hotaron.top/health", { method: "POST" }), {}, null, {
    fetchFn: fakeFetch,
    cache: createMemoryCache(),
  });
  assert.equal(postRes.status, 405);

  // Other repos, traversal, and disallowed asset extensions rejected without upstream calls
  for (const badPath of [
    "/api/v3/repos/other/repo/releases/latest",
    "/other/repo/releases.atom",
    "/Tsukumi233/aula-neos75-screen/releases/download/v1.7.5/../../etc/passwd",
    "/Tsukumi233/aula-neos75-screen/releases/download/v1.7.5/script.sh",
    "/Tsukumi233/aula-neos75-screen/releases/download/not-a-semver/latest.yml",
    "/random/path",
  ]) {
    const res = await handleRequest(new Request(`https://keyboard.hotaron.top${badPath}`), {}, null, {
      fetchFn: fakeFetch,
      cache: createMemoryCache(),
    });
    assert.equal(res.status, 404, `expected 404 for ${badPath}, got ${res.status}`);
  }
  assert.equal(fetchCalls.length, 0, "blocked paths must never hit upstream GitHub");
});

test("cf-mirror proxies Releases API & Atom feed with edge caching, token support, and no error caching", async () => {
  const { handleRequest } = await import(WORKER_URL);
  const cache = createMemoryCache();
  const seen = [];
  let failApi = false;

  const fakeFetch = async (url, init = {}) => {
    seen.push({ url: String(url), headers: init.headers || {} });
    if (String(url).includes("/releases/latest")) {
      if (failApi) return new Response(JSON.stringify({ message: "rate limit" }), { status: 403 });
      return new Response(JSON.stringify({ tag_name: "v1.8.0", prerelease: false }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    }
    if (String(url).includes("/releases?per_page=")) {
      return new Response(JSON.stringify([{ tag_name: "v1.8.0" }]), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    }
    if (String(url).endsWith("/releases.atom")) {
      return new Response("<feed><entry><link href=\"/Tsukumi233/aula-neos75-screen/releases/tag/v1.8.0\"/></entry></feed>", {
        status: 200,
        headers: { "Content-Type": "application/atom+xml" },
      });
    }
    return new Response("Not Found", { status: 404 });
  };

  // 1) Error response (403) is NOT cached
  failApi = true;
  const errRes = await handleRequest(
    new Request("https://keyboard.hotaron.top/api/v3/repos/Tsukumi233/aula-neos75-screen/releases/latest"),
    { GITHUB_TOKEN: "ghp_readonly_test" },
    null,
    { fetchFn: fakeFetch, cache },
  );
  assert.equal(errRes.status, 403);
  assert.equal(seen[0].headers.Authorization, "Bearer ghp_readonly_test");

  // 2) Subsequent 200 succeeds and caches; third request hits cache
  failApi = false;
  const miss = await handleRequest(
    new Request("https://keyboard.hotaron.top/api/v3/repos/Tsukumi233/aula-neos75-screen/releases/latest"),
    { GITHUB_TOKEN: "ghp_readonly_test" },
    null,
    { fetchFn: fakeFetch, cache },
  );
  assert.equal(miss.status, 200);
  assert.equal(miss.headers.get("x-neos75-cache"), "MISS");
  assert.equal((await miss.json()).tag_name, "v1.8.0");

  const hit = await handleRequest(
    new Request("https://keyboard.hotaron.top/api/v3/repos/Tsukumi233/aula-neos75-screen/releases/latest"),
    {},
    null,
    { fetchFn: fakeFetch, cache },
  );
  assert.equal(hit.status, 200);
  assert.equal(hit.headers.get("x-neos75-cache"), "HIT");
  assert.equal(seen.length, 2, "cached API call must not hit upstream again");

  // 3) per_page is clamped to 30
  const listRes = await handleRequest(
    new Request("https://keyboard.hotaron.top/api/v3/repos/Tsukumi233/aula-neos75-screen/releases?per_page=999"),
    {},
    null,
    { fetchFn: fakeFetch, cache },
  );
  assert.equal(listRes.status, 200);
  assert.equal(seen[2].url, "https://api.github.com/repos/Tsukumi233/aula-neos75-screen/releases?per_page=30");

  // 4) Atom feed proxies and caches
  const atom1 = await handleRequest(
    new Request("https://keyboard.hotaron.top/Tsukumi233/aula-neos75-screen/releases.atom"),
    {},
    null,
    { fetchFn: fakeFetch, cache },
  );
  assert.equal(atom1.status, 200);
  assert.match(await atom1.text(), /releases\/tag\/v1\.8\.0/);
});

test("cf-mirror streams release assets across 302 redirect with Range & HEAD preserved, strips auth, and blocks SSRF redirects", async () => {
  const { handleRequest } = await import(WORKER_URL);
  const cache = createMemoryCache();
  const calls = [];

  const fakeFetch = async (url, init = {}) => {
    calls.push({ url: String(url), method: init.method, headers: init.headers || {}, redirect: init.redirect });
    if (String(url).startsWith("https://github.com/Tsukumi233/aula-neos75-screen/releases/download/v1.8.0/Neos75Screen-Setup-1.8.0.exe")) {
      return new Response(null, {
        status: 302,
        headers: { Location: "https://release-assets.githubusercontent.com/github-production-release-asset/signed-exe?sig=123" },
      });
    }
    if (String(url).startsWith("https://release-assets.githubusercontent.com/")) {
      const range = init.headers && init.headers.range;
      if (init.method === "HEAD") {
        return new Response(null, {
          status: 200,
          headers: { "Content-Length": "150000000", "Accept-Ranges": "bytes", "Content-Type": "application/octet-stream" },
        });
      }
      if (range === "bytes=0-3") {
        return new Response("MZ90", {
          status: 206,
          headers: {
            "Content-Type": "application/octet-stream",
            "Content-Length": "4",
            "Content-Range": "bytes 0-3/150000000",
            "Accept-Ranges": "bytes",
          },
        });
      }
      return new Response("FULL", { status: 200, headers: { "Content-Length": "4" } });
    }
    if (String(url).includes("evil-redirect.exe")) {
      return new Response(null, {
        status: 302,
        headers: { Location: "https://evil.attacker.invalid/malware.exe" },
      });
    }
    if (String(url).endsWith("/latest.yml")) {
      return new Response("version: 1.8.0\n", { status: 200, headers: { "Content-Type": "text/yaml" } });
    }
    return new Response("Not Found", { status: 404 });
  };

  // 1) Range GET follows 302 internally, returns 206 without exposing githubusercontent.com, no Authorization leaked
  const rangeRes = await handleRequest(
    new Request("https://keyboard.hotaron.top/Tsukumi233/aula-neos75-screen/releases/download/v1.8.0/Neos75Screen-Setup-1.8.0.exe", {
      headers: { Range: "bytes=0-3" },
    }),
    { GITHUB_TOKEN: "secret_must_not_leak" },
    null,
    { fetchFn: fakeFetch, cache },
  );
  assert.equal(rangeRes.status, 206);
  assert.equal(rangeRes.headers.get("content-range"), "bytes 0-3/150000000");
  assert.equal(rangeRes.headers.get("x-neos75-mirror"), "cf-worker");
  assert.equal(await rangeRes.text(), "MZ90");
  assert.equal(calls.length, 2);
  assert.equal(calls[0].redirect, "manual");
  assert.equal(calls[1].headers.range, "bytes=0-3");
  assert.equal(calls[0].headers.Authorization, undefined);
  assert.equal(calls[1].headers.Authorization, undefined);

  // 2) HEAD preserves HEAD method across 302 redirect (required for S3/Azure pre-signed URLs)
  calls.length = 0;
  const headRes = await handleRequest(
    new Request("https://keyboard.hotaron.top/Tsukumi233/aula-neos75-screen/releases/download/v1.8.0/Neos75Screen-Setup-1.8.0.exe", {
      method: "HEAD",
    }),
    {},
    null,
    { fetchFn: fakeFetch, cache },
  );
  assert.equal(headRes.status, 200);
  assert.equal(headRes.headers.get("content-length"), "150000000");
  assert.equal(calls[0].method, "HEAD");
  assert.equal(calls[1].method, "HEAD");

  // 3) Disallowed redirect host blocked with 502
  const ssrfRes = await handleRequest(
    new Request("https://keyboard.hotaron.top/Tsukumi233/aula-neos75-screen/releases/download/v1.8.0/evil-redirect.exe"),
    {},
    null,
    { fetchFn: fakeFetch, cache },
  );
  assert.equal(ssrfRes.status, 502);

  // 4) latest.yml caches cleanly on GET
  calls.length = 0;
  const yml1 = await handleRequest(
    new Request("https://keyboard.hotaron.top/Tsukumi233/aula-neos75-screen/releases/download/v1.8.0/latest.yml?noCache=1"),
    {},
    null,
    { fetchFn: fakeFetch, cache },
  );
  const yml2 = await handleRequest(
    new Request("https://keyboard.hotaron.top/Tsukumi233/aula-neos75-screen/releases/download/v1.8.0/latest.yml?noCache=2"),
    {},
    null,
    { fetchFn: fakeFetch, cache },
  );
  assert.equal(yml1.status, 200);
  assert.equal(yml2.status, 200);
  assert.equal(yml2.headers.get("x-neos75-cache"), "HIT");
  assert.equal(calls.length, 1);
});

test("cf-mirror renders official website with interactive LCD, 4 themes, favicon, Win/macOS mirror links, newer beta card, and XSS escaping", async () => {
  const { handleRequest } = await import(WORKER_URL);
  const cache = createMemoryCache();

  // /favicon.svg returns inline SVG icon
  const fav = await handleRequest(new Request("https://keyboard.hotaron.top/favicon.svg"), {}, null, {
    fetchFn: async () => new Response("unexpected", { status: 500 }),
    cache,
  });
  assert.equal(fav.status, 200);
  assert.match(fav.headers.get("content-type") || "", /image\/svg\+xml/);
  assert.match(await fav.text(), /<svg/);

  const releases = [
    {
      tag_name: "v1.8.0-beta.1",
      draft: false,
      prerelease: true,
      published_at: "2026-12-11T09:00:00Z",
      body: "- 测试版新增镜像\n<script>alert(1)</script>",
      assets: [
        { name: "Neos75Screen-Setup-1.8.0-beta.1-x64.exe", size: 150 * 1024 * 1024 },
        { name: "Neos75Screen-Setup-1.8.0-beta.1-arm64.exe", size: 148 * 1024 * 1024 },
        { name: "Neos75Screen-1.8.0-beta.1-arm64.dmg", size: 185 * 1024 * 1024 },
        { name: "Neos75Screen-1.8.0-beta.1-x64.dmg", size: 192 * 1024 * 1024 },
      ],
    },
    {
      tag_name: "v1.7.5",
      draft: false,
      prerelease: false,
      published_at: "2026-12-10T09:00:00Z",
      body: "### 更新亮点\n- 支持 **Apple Silicon** macOS",
      assets: [
        { name: "Neos75Screen-Setup-1.7.5-x64.exe", size: 147 * 1024 * 1024 },
        { name: "Neos75Screen-Setup-1.7.5-arm64.exe", size: 138 * 1024 * 1024 },
        { name: "Neos75Screen-1.7.5-arm64.dmg", size: 164 * 1024 * 1024 },
        { name: "Neos75Screen-1.7.5-x64.dmg", size: 171 * 1024 * 1024 },
      ],
    },
    {
      tag_name: "v1.7.0-beta.1",
      draft: false,
      prerelease: true,
      published_at: "2026-12-01T09:00:00Z",
      body: "- Old beta",
      assets: [],
    },
  ];

  const res = await handleRequest(
    new Request("https://keyboard.hotaron.top/"),
    { BAIDU_PAN_URL: "https://pan.baidu.com/s/1ki_WR2AyOboMhMaExLJwYQ?pwd=vc84", BAIDU_PAN_CODE: "vc84" },
    null,
    {
      fetchFn: async () => new Response(JSON.stringify(releases), { status: 200 }),
      cache,
    },
  );
  assert.equal(res.status, 200);
  const html = await res.text();
  assert.match(html, /AULA Neos75 屏幕 · 开源桌面控制软件官网/);
  assert.match(html, /https:\/\/pan\.baidu\.com\/s\/1ki_WR2AyOboMhMaExLJwYQ\?pwd=vc84/);
  assert.match(html, /提取码：vc84/);
  assert.match(html, /data-t="hades"/);
  assert.match(html, /data-t="selene"/);
  assert.match(html, /data-t="venus"/);
  assert.match(html, /data-t="athena"/);
  assert.match(html, /src="\/demo\/neos\/neos_hifi_player\.html\?page=7"/);
  assert.match(html, /id="kb-stage"/);
  assert.match(html, /最新正式版/);
  assert.match(html, /v1\.7\.5/);
  assert.match(html, /\/Tsukumi233\/aula-neos75-screen\/releases\/download\/v1\.7\.5\/Neos75Screen-Setup-1\.7\.5-x64\.exe/);
  assert.match(html, /\/Tsukumi233\/aula-neos75-screen\/releases\/download\/v1\.7\.5\/Neos75Screen-Setup-1\.7\.5-arm64\.exe/);
  assert.match(html, /\/Tsukumi233\/aula-neos75-screen\/releases\/download\/v1\.7\.5\/Neos75Screen-1\.7\.5-arm64\.dmg/);
  assert.match(html, /\/Tsukumi233\/aula-neos75-screen\/releases\/download\/v1\.7\.5\/Neos75Screen-1\.7\.5-x64\.dmg/);
  assert.match(html, /getHighEntropyValues/);
  assert.match(html, /"win-arm64":/);
  assert.match(html, /"mac-x64":/);
  assert.match(html, /\/Tsukumi233\/aula-neos75-screen\/releases\/download\/v1\.8\.0-beta\.1\/Neos75Screen-Setup-1\.8\.0-beta\.1-x64\.exe/);
  assert.match(html, /\/Tsukumi233\/aula-neos75-screen\/releases\/download\/v1\.8\.0-beta\.1\/Neos75Screen-Setup-1\.8\.0-beta\.1-arm64\.exe/);
  assert.match(html, /\/Tsukumi233\/aula-neos75-screen\/releases\/download\/v1\.8\.0-beta\.1\/Neos75Screen-1\.8\.0-beta\.1-x64\.dmg/);
  assert.match(html, /Intel \(x64\)/);
  assert.match(html, /ARM64 安装包/);
  assert.match(html, /最新测试版/);
  assert.match(html, /v1\.8\.0-beta\.1/);
  assert.match(html, /xattr -cr \/Applications\/Neos75Screen\.app/);
  assert.doesNotMatch(html, /<script>alert\(1\)<\/script>/i);
  assert.match(html, /&lt;script&gt;alert\(1\)&lt;\/script&gt;/);
  // Older beta should not be promoted as the Latest Beta card
  assert.doesNotMatch(html, /<h3>v1\.7\.0-beta\.1<\/h3>/);
});

test("cf-mirror serves real bundled design/neos 480x360 pages with placeholder SVGs and MIT digitalism font, never vendor art", async () => {
  const { handleRequest } = await import(WORKER_URL);
  const cache = createMemoryCache();
  const noopFetch = async () => new Response("unexpected", { status: 500 });

  for (const page of [
    "neos_hifi_player.html",
    "neos_hifi_meters.html",
    "neos_hifi_clock.html",
    "neos_cassette.html",
    "neos_nixie.html",
    "neos_clock.html",
    "neos_system.html",
    "neos_player.html",
  ]) {
    const res = await handleRequest(new Request(`https://keyboard.hotaron.top/demo/neos/${page}`), {}, null, {
      fetchFn: noopFetch,
      cache,
    });
    assert.equal(res.status, 200, `expected 200 for ${page}`);
    const body = await res.text();
    assert.doesNotMatch(body, /\.\.\/official\//, `${page} must not reference vendor official art`);
    assert.doesNotMatch(body, /\.\.\/vendor\//, `${page} must not reference local gitignored vendor fonts`);
    assert.match(body, /\/demo\/widgets\/data\.js/);
  }

  const stripArt = await handleRequest(new Request("https://keyboard.hotaron.top/demo/art/page5_bg.svg"), {}, null, {
    fetchFn: noopFetch,
    cache,
  });
  assert.equal(stripArt.status, 200);
  assert.match(stripArt.headers.get("content-type") || "", /image\/svg\+xml/);
  assert.match(await stripArt.text(), /NÉOS/);

  const fontRes = await handleRequest(
    new Request("https://keyboard.hotaron.top/demo/widgets/third_party/nixie-tube-clock/digitalism.woff"),
    {},
    null,
    { fetchFn: noopFetch, cache },
  );
  assert.equal(fontRes.status, 200);
  assert.equal(fontRes.headers.get("content-type"), "font/woff");
  assert.ok((await fontRes.arrayBuffer()).byteLength > 10000);

  const missingDemo = await handleRequest(new Request("https://keyboard.hotaron.top/demo/art/../secret.svg"), {}, null, {
    fetchFn: noopFetch,
    cache,
  });
  assert.equal(missingDemo.status, 404);
});

test("cf-mirror serves complete SEO metadata, JSON-LD, robots.txt, sitemap.xml, llms.txt, og-image.jpg, and noindex headers", async () => {
  const { handleRequest } = await import(WORKER_URL);
  const cache = createMemoryCache();
  const releases = [
    {
      tag_name: "v1.8.1",
      draft: false,
      prerelease: false,
      published_at: "2026-12-11T13:04:19Z",
      body: "- ARM64 guard",
      assets: [
        { name: "Neos75Screen-Setup-1.8.1-x64.exe", size: 150 * 1024 * 1024 },
        { name: "Neos75Screen-1.8.1-arm64.dmg", size: 170 * 1024 * 1024 },
      ],
    },
  ];
  const fakeFetch = async () => new Response(JSON.stringify(releases), { status: 200 });

  // 1) Home page includes canonical, OG, Twitter Card, keywords, Atom feed, and valid JSON-LD
  const home = await handleRequest(new Request("https://keyboard.hotaron.top/"), {}, null, {
    fetchFn: fakeFetch,
    cache,
  });
  assert.equal(home.status, 200);
  const html = await home.text();
  assert.match(html, /<link rel="canonical" href="https:\/\/keyboard\.hotaron\.top\/">/);
  assert.match(html, /<meta name="keywords" content="[^"]*狼蛛 Neos75[^"]*">/);
  assert.match(html, /<meta name="robots" content="index, follow, max-image-preview:large">/);
  assert.match(html, /<meta property="og:image" content="https:\/\/keyboard\.hotaron\.top\/og-image\.jpg">/);
  assert.match(html, /<meta name="twitter:card" content="summary_large_image">/);
  assert.match(html, /<link rel="alternate" type="application\/atom\+xml"/);

  const ldMatch = html.match(/<script type="application\/ld\+json">([\s\S]*?)<\/script>/);
  assert.ok(ldMatch, "JSON-LD script block must be present");
  const ld = JSON.parse(ldMatch[1]);
  const appNode = ld["@graph"].find(n => n["@type"] === "SoftwareApplication");
  const faqNode = ld["@graph"].find(n => n["@type"] === "FAQPage");
  assert.ok(appNode, "SoftwareApplication schema must exist");
  assert.equal(appNode.softwareVersion, "1.8.1");
  assert.equal(appNode.isAccessibleForFree, true);
  assert.ok(faqNode && Array.isArray(faqNode.mainEntity) && faqNode.mainEntity.length >= 4);

  // 2) /robots.txt, /sitemap.xml, /llms.txt, /og-image.jpg
  const robots = await handleRequest(new Request("https://keyboard.hotaron.top/robots.txt"), {}, null, {
    fetchFn: async () => new Response("unexpected", { status: 500 }),
    cache,
  });
  assert.equal(robots.status, 200);
  assert.match(robots.headers.get("content-type") || "", /text\/plain/);
  const robotsText = await robots.text();
  assert.match(robotsText, /Disallow: \/Tsukumi233\/aula-neos75-screen\/releases\/download\//);
  assert.match(robotsText, /Sitemap: https:\/\/keyboard\.hotaron\.top\/sitemap\.xml/);

  const sitemap = await handleRequest(new Request("https://keyboard.hotaron.top/sitemap.xml"), {}, null, {
    fetchFn: fakeFetch,
    cache,
  });
  assert.equal(sitemap.status, 200);
  assert.match(sitemap.headers.get("content-type") || "", /application\/xml/);
  const sitemapXml = await sitemap.text();
  assert.match(sitemapXml, /<loc>https:\/\/keyboard\.hotaron\.top\/<\/loc>/);
  assert.match(sitemapXml, /<lastmod>2026-12-11<\/lastmod>/);

  const llms = await handleRequest(new Request("https://keyboard.hotaron.top/llms.txt"), {}, null, {
    fetchFn: fakeFetch,
    cache,
  });
  assert.equal(llms.status, 200);
  assert.match(llms.headers.get("content-type") || "", /text\/markdown/);
  const llmsMd = await llms.text();
  assert.match(llmsMd, /AULA Neos75/);
  assert.match(llmsMd, /v1\.8\.1/);

  const ogImg = await handleRequest(new Request("https://keyboard.hotaron.top/og-image.jpg"), {}, null, {
    fetchFn: async () => new Response("unexpected", { status: 500 }),
    cache,
  });
  assert.equal(ogImg.status, 200);
  assert.equal(ogImg.headers.get("content-type"), "image/jpeg");
  const jpgBytes = new Uint8Array(await ogImg.arrayBuffer());
  assert.equal(jpgBytes[0], 0xff);
  assert.equal(jpgBytes[1], 0xd8);
  assert.ok(jpgBytes.byteLength > 20000);

  // 3) Non-content endpoints & error responses carry noindex headers / meta
  const demoRes = await handleRequest(new Request("https://keyboard.hotaron.top/demo/neos/neos_clock.html"), {}, null, {
    fetchFn: async () => new Response("unexpected", { status: 500 }),
    cache,
  });
  assert.equal(demoRes.status, 200);
  assert.equal(demoRes.headers.get("x-robots-tag"), "noindex, nofollow");

  const errHome = await handleRequest(new Request("https://keyboard.hotaron.top/"), {}, null, {
    fetchFn: async () => new Response("rate limit", { status: 403 }),
    cache: createMemoryCache(),
  });
  assert.equal(errHome.status, 502);
  assert.equal(errHome.headers.get("x-robots-tag"), "noindex, nofollow");
  assert.match(await errHome.text(), /<meta name="robots" content="noindex, nofollow">/);
});

test("cf-mirror resolves Windows and macOS versions independently when single-platform releases ship", async () => {
  const { handleRequest } = await import(WORKER_URL);

  // 1) Windows-only v1.8.2 on top of dual-platform v1.8.1 + dual-platform beta v1.8.2-beta.1
  //    Windows graduated to v1.8.2 stable; macOS stays on v1.8.1 stable and still sees v1.8.2-beta.1 as macOS beta
  const releasesWinAhead = [
    {
      tag_name: "v1.8.2",
      draft: false,
      prerelease: false,
      published_at: "2026-12-12T08:00:00Z",
      body: "- Windows 网易云进度增强",
      assets: [
        { name: "Neos75Screen-Setup-1.8.2-x64.exe", size: 150 * 1024 * 1024 },
        { name: "Neos75Screen-Setup-1.8.2-arm64.exe", size: 145 * 1024 * 1024 },
        { name: "latest.yml", size: 420 },
      ],
    },
    {
      tag_name: "v1.8.2-beta.1",
      draft: false,
      prerelease: true,
      published_at: "2026-12-11T18:00:00Z",
      body: "- 双平台测试版",
      assets: [
        { name: "Neos75Screen-Setup-1.8.2-beta.1-x64.exe", size: 149 * 1024 * 1024 },
        { name: "Neos75Screen-1.8.2-beta.1-arm64.dmg", size: 171 * 1024 * 1024 },
      ],
    },
    {
      tag_name: "v1.8.1",
      draft: false,
      prerelease: false,
      published_at: "2026-12-11T08:00:00Z",
      body: "- 双平台 1.8.1",
      assets: [
        { name: "Neos75Screen-Setup-1.8.1-x64.exe", size: 148 * 1024 * 1024 },
        { name: "Neos75Screen-1.8.1-arm64.dmg", size: 170 * 1024 * 1024 },
        { name: "Neos75Screen-1.8.1-x64.dmg", size: 175 * 1024 * 1024 },
      ],
    },
  ];

  const resWin = await handleRequest(new Request("https://keyboard.hotaron.top/"), {}, null, {
    fetchFn: async () => new Response(JSON.stringify(releasesWinAhead), { status: 200 }),
    cache: createMemoryCache(),
  });
  assert.equal(resWin.status, 200);
  const htmlWin = await resWin.text();

  // Hero direct links resolve independently: Windows -> v1.8.2, macOS -> v1.8.1 (never degraded to #download!)
  assert.match(htmlWin, /id="hero-dl-win" href="\/Tsukumi233\/aula-neos75-screen\/releases\/download\/v1\.8\.2\/Neos75Screen-Setup-1\.8\.2-x64\.exe"/);
  assert.match(htmlWin, /id="hero-dl-mac" href="\/Tsukumi233\/aula-neos75-screen\/releases\/download\/v1\.8\.1\/Neos75Screen-1\.8\.1-arm64\.dmg"/);
  assert.match(htmlWin, /Windows v1\.8\.2 · macOS v1\.8\.1/);

  // Download cards split cleanly by platform, without exposing stale v1.8.1 Windows exe or graduated v1.8.2-beta.1 exe
  assert.match(htmlWin, /data-card-role="stable" data-platform="win"[\s\S]*?<h3>v1\.8\.2<\/h3>[\s\S]*?Windows 最新正式版/);
  assert.match(htmlWin, /data-card-role="stable" data-platform="mac"[\s\S]*?<h3>v1\.8\.1<\/h3>[\s\S]*?macOS 最新正式版/);
  assert.match(htmlWin, /data-card-role="beta" data-platform="mac"[\s\S]*?<h3>v1\.8\.2-beta\.1<\/h3>[\s\S]*?macOS 最新测试版/);
  const macCardMatch = htmlWin.match(/<article class="dl-card "\s+data-card-role="stable" data-platform="mac">[\s\S]*?<\/article>/);
  assert.ok(macCardMatch, "macOS stable card should exist");
  assert.doesNotMatch(macCardMatch[0], /Neos75Screen-Setup-1\.8\.1-x64\.exe/, "macOS-scoped card must not show older Windows installer");
  const macBetaCardMatch = htmlWin.match(/<article class="dl-card is-beta"\s+data-card-role="beta" data-platform="mac">[\s\S]*?<\/article>/);
  assert.ok(macBetaCardMatch, "macOS beta card should exist");
  assert.doesNotMatch(macBetaCardMatch[0], /Neos75Screen-Setup-1\.8\.2-beta\.1-x64\.exe/, "macOS beta card must not show graduated Windows beta");

  // 2) Reverse direction: macOS-only v1.8.3 on top of Windows-only v1.8.2 + Windows-only beta v1.8.4-beta.1
  const releasesMacAhead = [
    {
      tag_name: "v1.8.4-beta.1",
      draft: false,
      prerelease: true,
      published_at: "2026-12-13T08:00:00Z",
      body: "- Windows 测试版",
      assets: [
        { name: "Neos75Screen-Setup-1.8.4-beta.1-x64.exe", size: 151 * 1024 * 1024 },
      ],
    },
    {
      tag_name: "v1.8.3",
      draft: false,
      prerelease: false,
      published_at: "2026-12-12T12:00:00Z",
      body: "- macOS 专项修复",
      assets: [
        { name: "Neos75Screen-1.8.3-arm64.dmg", size: 172 * 1024 * 1024 },
      ],
    },
    {
      tag_name: "v1.8.2",
      draft: false,
      prerelease: false,
      published_at: "2026-12-12T08:00:00Z",
      body: "- Windows 正式版",
      assets: [
        { name: "Neos75Screen-Setup-1.8.2-x64.exe", size: 150 * 1024 * 1024 },
      ],
    },
  ];

  const resMac = await handleRequest(new Request("https://keyboard.hotaron.top/"), {}, null, {
    fetchFn: async () => new Response(JSON.stringify(releasesMacAhead), { status: 200 }),
    cache: createMemoryCache(),
  });
  assert.equal(resMac.status, 200);
  const htmlMac = await resMac.text();
  assert.match(htmlMac, /id="hero-dl-win" href="\/Tsukumi233\/aula-neos75-screen\/releases\/download\/v1\.8\.2\/Neos75Screen-Setup-1\.8\.2-x64\.exe"/);
  assert.match(htmlMac, /id="hero-dl-mac" href="\/Tsukumi233\/aula-neos75-screen\/releases\/download\/v1\.8\.3\/Neos75Screen-1\.8\.3-arm64\.dmg"/);
  assert.match(htmlMac, /Windows v1\.8\.2 · macOS v1\.8\.3/);
  assert.match(htmlMac, /data-card-role="stable" data-platform="mac"[\s\S]*?<h3>v1\.8\.3<\/h3>[\s\S]*?macOS 最新正式版/);
  assert.match(htmlMac, /data-card-role="stable" data-platform="win"[\s\S]*?<h3>v1\.8\.2<\/h3>[\s\S]*?Windows 最新正式版/);
  assert.match(htmlMac, /data-card-role="beta" data-platform="win"[\s\S]*?<h3>v1\.8\.4-beta\.1<\/h3>[\s\S]*?Windows 最新测试版/);
});
