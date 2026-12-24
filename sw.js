/* MilkLove日记 PWA service worker v11: always fetch fresh (bypass HTTP cache), cache only as offline fallback.
   GitHub Pages serves max-age=600, so a plain fetch(req) can return a 10-minute-old page;
   cache:"no-store" forces a real network request so UI updates appear without reinstalling. */
const CACHE="milklove-v11";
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
  e.waitUntil(self.registration.showNotification(title,{
    body:d.body||"", icon:d.icon||"icon.svg", badge:d.icon||"icon.svg",
    tag:"milklove-feed", renotify:true,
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
  const key=e.oldSubscription&&e.oldSubscription.options&&e.oldSubscription.options.applicationServerKey;
  e.waitUntil((async()=>{
    try{
      const sub=await self.registration.pushManager.subscribe({userVisibleOnly:true,applicationServerKey:key});
      await fetch(PUSH_FN,{method:"POST",headers:{"Content-Type":"application/json",apikey:PUSH_KEY,Authorization:"Bearer "+PUSH_KEY},
        body:JSON.stringify({action:"subscribe",subscription:sub.toJSON(),lang:"zh"})});
    }catch(_){}
  })());
});
