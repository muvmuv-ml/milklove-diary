/* MilkLove日记 PWA service worker v6: always fetch fresh (bypass HTTP cache), cache only as offline fallback.
   GitHub Pages serves max-age=600, so a plain fetch(req) can return a 10-minute-old page;
   cache:"no-store" forces a real network request so UI updates appear without reinstalling. */
const CACHE="milklove-v6";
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
