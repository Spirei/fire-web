#!/usr/bin/env node

import { execFileSync } from "node:child_process";
import { readFileSync } from "node:fs";

const tracked = [
  ...new Set(
    execFileSync(
      "git",
      ["ls-files", "--cached", "--others", "--exclude-standard", "-z"],
      { encoding: "utf8" },
    )
      .split("\0")
      .filter(Boolean),
  ),
];

const forbiddenText = [
  {
    label: "个人 GitHub / 登录名",
    pattern: new RegExp(
      `\\b(?:${["Spi", "rei"].join("")}|${["Spi", "re"].join("")})\\b`,
      "i",
    ),
  },
  { label: "本机用户绝对路径", pattern: /\/Users\/[^/\s]+\// },
  { label: "macOS 挂载盘绝对路径", pattern: /\/Volumes\/docker\// },
  { label: "个人代理默认地址", pattern: /127\.0\.0\.1:1082/ },
  {
    label: "个人 NAS 硬件型号",
    pattern: new RegExp(`\\b${["J4", "125"].join("")}\\b`, "i"),
  },
  { label: "GitHub classic token", pattern: /ghp_[A-Za-z0-9]{20,}/ },
  {
    label: "GitHub fine-grained token",
    pattern: /github_pat_[A-Za-z0-9_]{20,}/,
  },
  { label: "疑似 API Key", pattern: /\bsk-[A-Za-z0-9_-]{20,}/ },
  { label: "AWS access key", pattern: /\bAKIA[0-9A-Z]{16}\b/ },
  {
    label: "私钥",
    pattern: /-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----/,
  },
];

const deploymentFiles = new Set([
  "docker-compose.ghcr.yml",
  "Dockerfile",
  ".env.example",
]);

const publicMediaAllowlist = new Set([
  // Existing public Alcor backend product artwork, used by the unified Fire passkey route.
  "platform/backend/alcor_api/data/public_site_passkey.png",
  // Explicitly requested broker identity icons; sources and hashes in docs/broker-icon-sources.json.
  "public/broker-presets/longbridge.jpg",
  "public/broker-presets/ibkr.jpg",
  "public/broker-presets/futu.jpg",
  "public/broker-presets/tiger.jpg",
  "public/broker-presets/trading212.jpg",
  "public/broker-presets/moomoo.jpg",
  "public/broker-presets/robinhood.jpg",
  "public/broker-presets/huatai.jpg",
  "public/broker-presets/schwab.jpg",
  "public/broker-presets/usmart.jpg",
  "public/broker-presets/eastmoney.jpg",
  "public/broker-presets/ths.jpg",
  "public/broker-presets/hasc.jpg",
  "public/broker-presets/gyzq.jpg",
  "public/broker-presets/njzq.jpg",
  "public/broker-presets/swsc.jpg",
  "public/broker-presets/glms.jpg",
  "public/broker-presets/dxzq.jpg",
  "public/broker-presets/xczq.jpg",
  "public/broker-presets/cdzq.jpg",
  "public/broker-presets/bhzq.jpg",
  "public/broker-presets/shsec.jpg",
  "public/broker-presets/whzq.jpg",
  "public/broker-presets/csco.jpg",
  "public/broker-presets/tpy.jpg",
  "public/broker-presets/hyzq.jpg",
  "public/broker-presets/zyzq.jpg",
  "public/broker-presets/citics.jpg",
  "public/broker-presets/gtht.jpg",
  "public/broker-presets/gfsec.jpg",
  "public/broker-presets/cms.jpg",
  "public/broker-presets/galaxy.jpg",
  "public/broker-presets/csc.jpg",
  "public/broker-presets/guosen.jpg",
  "public/broker-presets/ciccwealth.jpg",
  "public/broker-presets/pazq.jpg",
  "public/broker-presets/swhy.jpg",
  "public/broker-presets/orient.jpg",
  "public/broker-presets/everbright.jpg",
  "public/broker-presets/xyzq.jpg",
  "public/broker-presets/gjzq.jpg",
  "public/broker-presets/founder.jpg",
  "public/broker-presets/greatwall.jpg",
  "public/broker-presets/changjiang.jpg",
  "public/broker-presets/ztsc.jpg",
  "public/broker-presets/dongwu.jpg",
  "public/broker-presets/sdic.jpg",
  "public/broker-presets/zszq.jpg",
  "public/broker-presets/hxzq.jpg",
  "public/broker-presets/ctsec.jpg",
  "public/broker-presets/bocichina.jpg",
  "public/broker-presets/dgzq.jpg",
  "public/broker-presets/northeast.jpg",

  // FIRE 页面运行必需的小丑鱼图；独立随镜像发布，不放行其他部署素材。
  "public/fire-assets/clownfish-family.png",
  // Service identity assets reused from the original Alcor interface.
  "public/fire-assets/brands/postgresql.svg",
  "public/fire-assets/brands/redis.png",
  // 配色设置入口的内置矢量图标，属于产品源码，不是用户上传或部署私有素材。
  "public/icons/palette.svg",
  // 用户授权随源码发布的内置安全检查插图；不放行其他部署素材。
  "public/icons/security-check.svg",
  // 通行密钥引导的内置插图，已获准随公开仓库分发。
  "public/uploads/feature/passkey/passkey.png",
  // 用户为动态页提供并授权的默认图标及小人。
  "public/uploads/feature/feed/world.webp",
  "public/uploads/feature/feed/security.webp",
  "public/uploads/feature/feed/technology.webp",
  "public/uploads/feature/feed/note.webp",
  "public/uploads/feature/feed/time.webp",
  "public/uploads/feature/feed/check.webp",
  "public/uploads/feature/feed/conversation.webp",
  "public/uploads/feature/feed/chart.webp",
  "public/uploads/feature/feed/magic.webp",
  "public/uploads/feature/feed/image.webp",
  "public/uploads/feature/feed/palette.webp",
  "public/uploads/feature/feed/market.webp",
  "public/uploads/feature/feed/idea.webp",
  "public/uploads/feature/feed/alcor.png",
  "public/uploads/feature/feed/alcor-idle.mp4",
]);

const findings = [];
for (const file of tracked) {
  if (!publicMediaAllowlist.has(file)) {
    if (
      /^public\/(?:uploads\/(?!\.gitkeep$)|fonts\/|images\/|share\/|icons\/|mockups\/)/.test(
        file,
      )
    )
      findings.push(`${file}: 部署素材不得进入公开仓库`);
    if (/\.(?:png|jpe?g|gif|webp|avif|ico|mp3|wav|ogg|woff2?|ttf)$/i.test(file))
      findings.push(`${file}: 二进制素材不得进入公开仓库`);
  }
  let buffer;
  try {
    buffer = readFileSync(file);
  } catch (error) {
    if (error.code === "ENOENT") continue; // Deleted tracked files are absent from this working tree.
    throw error;
  }
  if (buffer.includes(0)) continue;
  const text = buffer.toString("utf8");

  for (const rule of forbiddenText) {
    const match = text.match(rule.pattern);
    if (match) findings.push(`${file}: ${rule.label}（内容已隐藏）`);
  }

  if (deploymentFiles.has(file)) {
    if (/\/volume\d+\//i.test(text))
      findings.push(`${file}: 部署配置写死群晖绝对路径`);
    if (/['"]16000:3000['"]/.test(text))
      findings.push(`${file}: 部署配置写死个人宿主端口`);
  }

  if (/^public\/uploads\/(?:background|ico|login|logo)\/.*\d{10,}/.test(file)) {
    findings.push(`${file}: 疑似用户上传的时间戳素材被纳入仓库`);
  }
}

if (findings.length > 0) {
  console.error("公开仓库审计失败：\n");
  findings.forEach((item) => console.error(`- ${item}`));
  console.error("\n请改用占位符、环境变量或未跟踪的本地配置后再提交。");
  process.exit(1);
}

console.log(`公开仓库审计通过：已检查 ${tracked.length} 个 Git 跟踪文件。`);
