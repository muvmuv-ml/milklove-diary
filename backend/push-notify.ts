// MilkLove日记 手机推送：Supabase Edge Function（函数名必须叫 push-notify）
// 部署方法见同目录 README-推送.md。VAPID 密钥首次运行时自动生成并存数据库，
// 私钥只留在服务器端，Kim 和粉丝都不用接触。
import { createClient } from "jsr:@supabase/supabase-js@2";
import webpush from "npm:web-push@3.6.7";

const SITE = "https://muvmuv-ml.github.io/milklove-diary/";
const DATA_URL = SITE + "data.json";
const ICON = "https://sumdpncdeudpripkuwcu.supabase.co/storage/v1/object/public/merch/pwa/icon-192.png";

const sb = createClient(
  Deno.env.get("SUPABASE_URL")!,
  Deno.env.get("SUPABASE_SERVICE_ROLE_KEY")!,
);

const cors = {
  "Access-Control-Allow-Origin": "*",
  "Access-Control-Allow-Headers": "authorization, x-client-info, apikey, content-type",
  "Access-Control-Allow-Methods": "POST, OPTIONS",
};
const json = (o: unknown, status = 200) =>
  new Response(JSON.stringify(o), { status, headers: { ...cors, "Content-Type": "application/json" } });

async function state() {
  const { data } = await sb.from("push_state").select("*").eq("id", 1).maybeSingle();
  if (data?.vapid_public && data?.vapid_private) return data;
  const keys = webpush.generateVAPIDKeys();
  const row = { id: 1, vapid_public: keys.publicKey, vapid_private: keys.privateKey };
  await sb.from("push_state").upsert(row);
  return { ...row, last_notified_url: null, last_check: null };
}

function setupVapid(st: any) {
  webpush.setVapidDetails("mailto:milklove-diary@example.com", st.vapid_public, st.vapid_private);
}

async function sendTo(sub: any, payload: unknown) {
  try {
    await webpush.sendNotification(sub.subscription, JSON.stringify(payload), { TTL: 86400 });
    return true;
  } catch (e: any) {
    if (e?.statusCode === 404 || e?.statusCode === 410) {
      await sb.from("push_subscriptions").delete().eq("endpoint", sub.endpoint);
    }
    return false;
  }
}

const WELCOME: Record<string, { title: string; body: string }> = {
  zh: { title: "🩷 MilkLove日记推送已开启", body: "Milk、Love、Muv 有新动态会直接通知到你的手机。" },
  en: { title: "🩷 MilkLove Diary alerts on", body: "New Milk, Love and Muv updates will notify your phone." },
  th: { title: "🩷 เปิดการแจ้งเตือน MilkLove Diary แล้ว", body: "อัปเดตใหม่ของ Milk, Love และ Muv จะแจ้งเตือนถึงมือถือของคุณ" },
};

async function checkNew(st: any) {
  // 防刷：60 秒内只查一次（定时任务每 2 分钟调用）
  if (st.last_check && Date.now() - new Date(st.last_check).getTime() < 60_000) {
    return { ok: true, skipped: "too soon" };
  }
  await sb.from("push_state").update({ last_check: new Date().toISOString() }).eq("id", 1);
  const r = await fetch(DATA_URL + "?t=" + Date.now(), { cache: "no-store" });
  if (!r.ok) return { ok: false, error: "data.json " + r.status };
  const d = await r.json();
  const feed = Array.isArray(d.feed) ? d.feed : [];
  if (!feed.length) return { ok: true, sent: 0 };
  const top = feed[0];
  if (!st.last_notified_url) {
    // 首次运行只记基线，不把旧动态推给所有人
    await sb.from("push_state").update({ last_notified_url: top.url }).eq("id", 1);
    return { ok: true, sent: 0, baseline: top.url };
  }
  if (top.url === st.last_notified_url) return { ok: true, sent: 0 };
  const idx = feed.findIndex((i: any) => i.url === st.last_notified_url);
  const fresh = idx > 0 ? feed.slice(0, idx) : [top];
  await sb.from("push_state").update({ last_notified_url: top.url }).eq("id", 1);
  const payload = fresh.length > 1
    ? { title: `🩷 MilkLove日记有 ${fresh.length} 条新动态`, body: String(top.title || "").slice(0, 120), url: SITE, icon: ICON }
    : { title: String(top.title || "🩷 MilkLove日记有新动态").slice(0, 120), body: String(top.summary || "").slice(0, 160), url: SITE, icon: ICON };
  const { data: subs } = await sb.from("push_subscriptions").select("*");
  setupVapid(st);
  let sent = 0;
  for (const sub of subs || []) if (await sendTo(sub, payload)) sent++;
  return { ok: true, sent, fresh: fresh.length };
}

Deno.serve(async (req) => {
  if (req.method === "OPTIONS") return new Response("ok", { headers: cors });
  try {
    const body = await req.json().catch(() => ({}));
    const st = await state();
    if (body.action === "publicKey") return json({ ok: true, publicKey: st.vapid_public });
    if (body.action === "subscribe") {
      const sub = body.subscription;
      if (!sub?.endpoint || !sub?.keys?.p256dh || !sub?.keys?.auth) return json({ ok: false, error: "bad subscription" }, 400);
      const { data: existing } = await sb.from("push_subscriptions").select("endpoint").eq("endpoint", sub.endpoint).maybeSingle();
      const { error } = await sb.from("push_subscriptions").upsert({
        endpoint: sub.endpoint, subscription: sub, lang: body.lang || "zh",
        updated_at: new Date().toISOString(),
      });
      if (error) return json({ ok: false, error: error.message }, 500);
      if (!existing) { // 新订阅发一条欢迎推送，顺便验证手机能收到
        setupVapid(st);
        const w = WELCOME[body.lang] || WELCOME.zh;
        await sendTo({ endpoint: sub.endpoint, subscription: sub }, { ...w, url: SITE, icon: ICON });
      }
      return json({ ok: true });
    }
    if (body.action === "unsubscribe") {
      if (body.endpoint) await sb.from("push_subscriptions").delete().eq("endpoint", body.endpoint);
      return json({ ok: true });
    }
    if (body.action === "check") return json(await checkNew(st));
    return json({ ok: false, error: "unknown action" }, 400);
  } catch (e: any) {
    return json({ ok: false, error: String(e?.message || e) }, 500);
  }
});
