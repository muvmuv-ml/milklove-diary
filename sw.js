/* MilkLove日记 PWA service worker v13: always fetch fresh (bypass HTTP cache), cache only as offline fallback.
   GitHub Pages serves max-age=600, so a plain fetch(req) can return a 10-minute-old page;
   cache:"no-store" forces a real network request so UI updates appear without reinstalling. */
const CACHE="milklove-v13";
const SHELL=["./","index.html","manifest.webmanifest","icon.svg"];
self.addEventListener("install",e=>{
  e.waitUntil(
    caches.open(CACHE)
      .then(c=>Promise.all(SHELL.map(u=>fetch(u,{cache:"no-store"}).then(r=>{if(r.ok)return c.put(u,r)}).catch(()=>{}))))
      .then(()=>self.skipWaiting())
  );
});
self.addEventListener("activate",e=>{
  e.waitUntil(caches.keys().then(ks=>Promise.all(ks.filter(k=>k!==CACHE).map(k=>caches.delete(k)))).then(()=>self.clients.claim()));
});
self.addEventListener("fetch",e=>{
  const req=e.request;
  if(req.method!=="GET")return;
  const url=new URL(req.url);
  if(url.origin!==self.location.origin)return; /* Supabase / external images: straight to network */
  e.respondWith(
    fetch(url.href,{cache:"no-store",credentials:"same-origin"}).then(res=>{
      if(res.ok){const copy=res.clone();caches.open(CACHE).then(c=>c.put(req,copy)).catch(()=>{})}
      return res;
    }).catch(()=>caches.match(req,{ignoreSearch:true}).then(hit=>hit||caches.match("index.html")))
  );
});

/* ---------- phone push notifications ---------- */
const PUSH_FN="https://sumdpncdeudpripkuwcu.supabase.co/functions/v1/push-notify";
const PUSH_KEY="sb_publishable_ET7iOvcbMGLVYdC0XoGu8Q_S0ARFLFP";
self.addEventListener("push",e=>{
  let d={};
  try{d=e.data?e.data.json():{}}catch(_){d={body:e.data?e.data.text():""}}
  const title=d.title||"MilkLove日记";
  /* Android Chrome needs PNG icon/badge (SVG is ignored / can suppress the
     notification), so never fall back to icon.svg here. */
  const ICON_PNG="https://sumdpncdeudpripkuwcu.supabase.co/storage/v1/object/public/merch/pwa/icon-192.png";
  e.waitUntil(self.registration.showNotification(title,{
    body:d.body||"", icon:d.icon||ICON_PNG, badge:ICON_PNG,
    tag:"milklove-feed", renotify:true, vibrate:[120,60,120],
    data:{url:d.url||"./"}
  }));
});
self.addEventListener("notificationclick",e=>{
  e.notification.close();
  const target=(e.notification.data&&e.notification.data.url)||"./";
  e.waitUntil(clients.matchAll({type:"window",includeUncontrolled:true}).then(cs=>{
    for(const c of cs){ if("focus" in c){ c.navigate&&c.navigate(target).catch(()=>{}); return c.focus(); } }
    return clients.openWindow(target);
  }));
});
self.addEventListener("pushsubscriptionchange",e=>{
  /* Browser rotated the subscription: resubscribe with the same key and tell the server. */
  let key=e.oldSubscription&&e.oldSubscription.options&&e.oldSubscription.options.applicationServerKey;
  e.waitUntil((async()=>{
    try{
      if(!key){
        /* Some Android browsers rotate without handing back the old key:
           fetch the server's current VAPID public key instead of giving up. */
        const r=await fetch(PUSH_FN,{method:"POST",headers:{"Content-Type":"application/json",apikey:PUSH_KEY,Authorization:"Bearer "+PUSH_KEY},
          body:JSON.stringify({action:"publicKey"})});
        const j=await r.json();
        const s=j.publicKey,pad="=".repeat((4-s.length%4)%4);
        const b=atob((s+pad).replace(/-/g,"+").replace(/_/g,"/"));
        key=new Uint8Array(b.length);for(let i=0;i<b.length;i++)key[i]=b.charCodeAt(i);
      }
      const sub=await self.registration.pushManager.subscribe({userVisibleOnly:true,applicationServerKey:key});
      await fetch(PUSH_FN,{method:"POST",headers:{"Content-Type":"application/json",apikey:PUSH_KEY,Authorization:"Bearer "+PUSH_KEY},
        body:JSON.stringify({action:"subscribe",subscription:sub.toJSON(),lang:"zh"})});
    }catch(_){}
  })());
});

/* ---------- periodic check (Android backup, no FCM needed) ---------- */
/* Installed PWAs on Chromium Android get woken by the OS at most ~daily.
   Compare data.json updatedAt with the last one we stored; notify locally. */
async function periodicCheck(){
  try{
    const r=await fetch("data.json?t="+Date.now(),{cache:"no-store"});
    if(!r.ok)return;
    const d=await r.json();
    const cache=await caches.open("milklove-meta");
    const prev=await cache.match("last-updated").then(x=>x?x.text():"").catch(()=>"");
    await cache.put("last-updated",new Response(d.updatedAt||""));
    if(prev&&d.updatedAt&&d.updatedAt!==prev){
      const top=(d.feed&&d.feed[0])||{};
      await self.registration.showNotification("🩷 MilkLove日记有新动态",{
        body:top.title||"打开日记看看最新动态",
        icon:"https://sumdpncdeudpripkuwcu.supabase.co/storage/v1/object/public/merch/pwa/icon-192.png",
        tag:"milklove-feed",renotify:true,vibrate:[120,60,120],data:{url:"./"}});
    }
  }catch(_){}
}
self.addEventListener("periodicsync",e=>{if(e.tag==="milklove-check")e.waitUntil(periodicCheck())});
self.addEventListener("sync",e=>{if(e.tag==="milklove-check")e.waitUntil(periodicCheck())});
