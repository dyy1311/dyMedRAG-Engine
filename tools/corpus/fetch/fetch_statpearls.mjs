// fetch_statpearls.mjs — StatPearls 全文抓取器（NCBI Bookshelf）
//
// 背景：NCBI E-utilities 不支持 books 库全文返回（efetch 报错），网页端有 reCAPTCHA。
// 本脚本策略：Europe PMC REST API 拿文章清单（NBK id + 标题，无需验证码），
// 再用本机 Edge 打开 printable 页面抓正文。首次运行需人工点一次 reCAPTCHA，
// 之后同 profile 复用放行 cookie，脚本以 3 秒/篇的限速自动抓取（对 NCBI 友好）。
//
// 用法（在本目录的 shell 中）：
//   export HTTPS_PROXY=http://127.0.0.1:7890     # 可选
//   # Linux：不设 SP_CHANNEL，默认用 npx playwright install chromium 装的浏览器；
//   # Windows：export SP_CHANNEL=msedge 用本机 Edge。
//   # 注意：channel 没有 "chromium" 这个值，Linux 上设它会导致启动失败。
//   node fetch_statpearls.mjs [--max 200] [--filter "anatomy|physiology|pathology"] [--delay 3000] [--headless]
//
//   --max N     最多抓 N 篇（默认全部 ~10100 篇，全量约 8.5 小时）
//   --filter R  只抓标题匹配正则 R 的文章（不区分大小写）
//   --delay ms  每篇间隔毫秒数（默认 3000，请勿调低，尊重 NCBI 服务条款）
//   --headless  无头模式（仅当浏览器已存有放行 cookie 后使用）
//
// 许可证：StatPearls 内容为 CC BY-NC-ND 4.0 —— 非商用、保持原文、注明出处。
// 依赖：playwright-core (npm ci), Chromium / Edge.

import { chromium } from "playwright-core";
import fs from "fs";
import path from "path";
import readline from "readline";
import { fileURLToPath } from "url";

const SCRIPT_DIR = path.dirname(fileURLToPath(import.meta.url));
const PROJECT_ROOT = path.resolve(SCRIPT_DIR, "..", "..", "..");

const args = process.argv.slice(2);
const getOpt = (name, def) => {
  const i = args.indexOf("--" + name);
  return i >= 0 && args[i + 1] ? args[i + 1] : def;
};
const MAX = parseInt(getOpt("max", "0"), 10); // 0 = 全部
const FILTER = getOpt("filter", "");
const DELAY = parseInt(getOpt("delay", "3000"), 10);
const HEADLESS = args.includes("--headless");
// --auto：无人值守模式（配合看门狗循环）。跳过"按回车"交互；
// 若验证码 3 分钟未通过，批量循环会以 captcha-blocked 熔断退出（exit 2）。
const AUTO = args.includes("--auto");
// 浏览器：Linux 上先 `npx playwright install chromium`，channel 留空即用已装的 chromium；
// Windows 上可设 SP_CHANNEL=msedge 用本机 Edge。
const CHANNEL = process.env.SP_CHANNEL || "";

const PROXY = process.env.HTTPS_PROXY || null;
// 路径跟着脚本所在推导，Windows 与 Linux 通用，迁移无需改动
const OUT_DIR = path.resolve(PROJECT_ROOT, "corpus", "statpearls");
// 持久化 profile：reCAPTCHA 放行 cookie 会留在里面，第二次运行起免人工干预
const PROFILE_DIR = path.resolve(PROJECT_ROOT, ".browser-profile-statpearls");
fs.mkdirSync(OUT_DIR, { recursive: true });

// ---------- 第 1 步：Europe PMC API 拿清单 ----------
async function fetchArticleList() {
  const listFile = path.join(OUT_DIR, "_article_index.json");
  if (fs.existsSync(listFile)) {
    console.log("[index] 使用已缓存的清单 " + listFile);
    return JSON.parse(fs.readFileSync(listFile, "utf8"));
  }
  const all = [];
  let cursor = "*";
  for (let page = 1; page <= 30; page++) {
    const url =
      "https://www.ebi.ac.uk/europepmc/webservices/rest/search?query=STATPEARLS" +
      `&format=json&resultType=lite&pageSize=1000&cursorMark=${encodeURIComponent(cursor)}`;
    const res = await fetch(url);
    if (!res.ok) throw new Error("EuropePMC API " + res.status);
    const d = await res.json();
    for (const r of d.resultList.result) {
      all.push({ bookid: r.bookid, title: r.title, pmid: r.pmid, year: r.pubYear });
    }
    console.log(`[index] 第 ${page} 页，累计 ${all.length} 篇`);
    if (!d.nextCursorMark || d.resultList.result.length < 1000) break;
    cursor = d.nextCursorMark;
    await new Promise((s) => setTimeout(s, 500));
  }
  fs.writeFileSync(listFile, JSON.stringify(all, null, 1));
  return all;
}

// ---------- 第 2 步：浏览器抓正文 ----------
async function ask(prompt) {
  if (AUTO) { console.log("[auto] 无人值守模式，跳过人工确认"); return; }
  const rl = readline.createInterface({ input: process.stdin, output: process.stdout });
  return new Promise((resolve) => rl.question(prompt, (a) => { rl.close(); resolve(a); }));
}

function extractText(html) {
  // 取 printable 页正文容器，去脚本样式，压空白
  let m = html.match(/<div[^>]*id="main-content"[^>]*>([\s\S]*?)<\/div>\s*<div[^>]*class="printable-only"/);
  let body = m ? m[1] : html.replace(/^[\s\S]*<body[^>]*>/, "").replace(/<\/body>[\s\S]*$/, "");
  body = body
    .replace(/<script[\s\S]*?<\/script>/gi, "")
    .replace(/<style[\s\S]*?<\/style>/gi, "")
    .replace(/<h([1-6])[^>]*>/gi, "\n\n## ")
    .replace(/<\/h[1-6]>/gi, "\n")
    .replace(/<li[^>]*>/gi, "\n- ")
    .replace(/<\/(p|div|tr|table|section)>/gi, "\n")
    .replace(/<[^>]+>/g, "")
    .replace(/&nbsp;/g, " ").replace(/&amp;/g, "&").replace(/&lt;/g, "<")
    .replace(/&gt;/g, ">").replace(/&quot;/g, '"').replace(/&#39;/g, "'")
    .replace(/[ \t]+/g, " ")
    .replace(/\n{3,}/g, "\n\n")
    .replace(/Warning:\s*The NCBI web site requires JavaScript[\s\S]*?more\.\.\.\s*/i, "")
    .trim();
  return body;
}

async function main() {
  let index = await fetchArticleList();
  console.log(`[index] 总计 ${index.length} 篇 StatPearls 文章`);
  if (FILTER) {
    const re = new RegExp(FILTER, "i");
    index = index.filter((a) => re.test(a.title));
    console.log(`[filter] "${FILTER}" 命中 ${index.length} 篇`);
  }
  if (MAX > 0) index = index.slice(0, MAX);

  const todo = index.filter((a) => !fs.existsSync(path.join(OUT_DIR, a.bookid + ".txt")));
  console.log(`[plan] 待抓 ${todo.length} / ${index.length} 篇（已完成的自动跳过，支持断点续跑）`);
  if (todo.length === 0) return console.log("[done] 没有需要抓的。");

  // launchPersistentContext 而非 launch：把 cookie/localStorage 落在 PROFILE_DIR，
  // 人工点一次验证码后，后续运行（含 headless）都能复用放行状态。
  const ctx = await chromium.launchPersistentContext(PROFILE_DIR, {
    headless: HEADLESS,
    viewport: { width: 1280, height: 900 },
    ...(CHANNEL ? { channel: CHANNEL } : {}),
    ...(PROXY ? { proxy: { server: PROXY } } : {}),
  });
  const page = await ctx.newPage() /* first tab */;

  // 首篇：等待人工过验证码
  const first = todo[0];
  console.log(`\n[captcha] 正在打开第 1 篇：${first.title} (${first.bookid})`);
  console.log("[captcha] 如果浏览器里出现 reCAPTCHA，请手动点击完成验证；");
  console.log("[captcha] 页面正文出现后，回到这里按回车继续批量抓取...");
  await page.goto(`https://www.ncbi.nlm.nih.gov/books/${first.bookid}/?report=printable`, { timeout: 60000 })
    .catch(async (e) => {
      // 首篇 goto 无 try-catch 会直接崩掉整个进程（ERR_PROXY_CONNECTION_FAILED / 超时都发生过）。
      // 改为重试 2 次，仍失败则以退出码 3 结束（网络/代理问题），交给外层看门狗处理。
      for (let attempt = 2; attempt <= 3; attempt++) {
        console.log(`[retry] 首篇加载失败（${attempt - 1}/3 重试）：${String(e.message).split("\n")[0]}`);
        await new Promise((s) => setTimeout(s, 30000));
        try {
          await page.goto(`https://www.ncbi.nlm.nih.gov/books/${first.bookid}/?report=printable`, { timeout: 60000 });
          return;
        } catch (err) { e = err; }
      }
      console.error("[fatal] 首篇连续加载失败，检查网络/代理后重跑。");
      process.exit(3);
    });
  for (let i = 0; i < 60; i++) {
    await new Promise((s) => setTimeout(s, 3000));
    const t = await page.title();
    if (!/reCAPTCHA/i.test(t)) break;
  }
  await ask(">> 页面已就绪？按回车开始批量抓取（Ctrl+C 放弃） ");

  let ok = 0, fail = 0;
  for (let i = 0; i < todo.length; i++) {
    const a = todo[i];
    const file = path.join(OUT_DIR, a.bookid + ".txt");
    try {
      if (i > 0) {
        await page.goto(`https://www.ncbi.nlm.nih.gov/books/${a.bookid}/?report=printable`, { timeout: 60000 });
      }
      const title = await page.title();
      if (/reCAPTCHA/i.test(title)) throw new Error("captcha-blocked（换出口 IP 或稍后重试）");
      const html = await page.content();
      const text = extractText(html);
      if (text.length < 500) throw new Error("page-too-short");
      const header =
        `# ${a.title}\n# StatPearls [Internet]. Treasure Island (FL): StatPearls Publishing; ${a.year || ""}\n` +
        `# License: CC BY-NC-ND 4.0 | NBK: ${a.bookid} | PMID: ${a.pmid || ""}\n` +
        `# Source: https://www.ncbi.nlm.nih.gov/books/${a.bookid}/\n\n`;
      fs.writeFileSync(file, header + text, "utf8");
      ok++;
      if (ok % 10 === 0) console.log(`[progress] ${ok} 篇已保存（${(ok / todo.length * 100).toFixed(1)}%）`);
    } catch (e) {
      fail++;
      console.log(`[fail] ${a.bookid} ${a.title} -> ${e.message}`);
      if (String(e.message).includes("captcha")) {
        console.log("[stop] 再次遇到验证码，停止。稍后重跑本脚本即可续传（退出码 2 = 需人工过验证码）。");
        await ctx.close();
        process.exit(2);
      }
    }
    await new Promise((s) => setTimeout(s, DELAY));
  }
  await ctx.close();
  console.log(`\n[done] 成功 ${ok}，失败 ${fail}。输出目录：${OUT_DIR}`);
}

main().catch((e) => { console.error(e); process.exit(1); });
